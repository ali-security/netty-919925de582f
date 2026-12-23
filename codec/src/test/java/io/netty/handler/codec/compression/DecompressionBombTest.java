/*
 * Copyright 2025 The Netty Project
 *
 * The Netty Project licenses this file to you under the Apache License,
 * version 2.0 (the "License"); you may not use this file except in compliance
 * with the License. You may obtain a copy of the License at:
 *
 *   https://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
 * WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
 * License for the specific language governing permissions and limitations
 * under the License.
 */
package io.netty.handler.codec.compression;

import com.aayushatharva.brotli4j.encoder.BrotliOutputStream;
import com.aayushatharva.brotli4j.encoder.Encoder;
import io.netty.buffer.ByteBuf;
import io.netty.buffer.PooledByteBufAllocator;
import io.netty.buffer.Unpooled;
import io.netty.channel.ChannelHandler;
import io.netty.channel.ChannelHandlerContext;
import io.netty.channel.ChannelInboundHandlerAdapter;
import io.netty.channel.embedded.EmbeddedChannel;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.util.zip.Deflater;
import java.util.zip.DeflaterOutputStream;
import java.util.zip.GZIPOutputStream;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * A small, highly compressed input that inflates to a lot of data must not make a decoder hold all of the
 * decompressed data at once: it has to be handed to the next handler while decompressing, so that memory use
 * stays bounded no matter how much the input expands (CVE-2025-58057).
 *
 * <p>The payloads are compressed with the reference libraries directly, so these tests stay fast when the
 * leak detector is in paranoid mode.
 */
public class DecompressionBombTest {

    // Compresses to at most a few tens of KiB with each of the formats below.
    private static final int UNCOMPRESSED_SIZE = 64 * 1024 * 1024;
    // Before the fix the whole output of one decode(...) call was kept before any of it was passed on.
    private static final long MEMORY_LIMIT = UNCOMPRESSED_SIZE / 2;

    @Test
    public void testJdkZlibDecoderWithoutMaxAllocation() throws Exception {
        assertBoundedMemory(new JdkZlibDecoder(ZlibWrapper.ZLIB, 0), deflate(ZlibWrapper.ZLIB));
    }

    @Test
    public void testJdkZlibDecoderWithoutMaxAllocationRawDeflate() throws Exception {
        assertBoundedMemory(new JdkZlibDecoder(ZlibWrapper.NONE, 0), deflate(ZlibWrapper.NONE));
    }

    @Test
    public void testJdkZlibDecoderWithoutMaxAllocationGzip() throws Exception {
        assertBoundedMemory(new JdkZlibDecoder(ZlibWrapper.GZIP, 0), gzip());
    }

    @Test
    public void testJZlibDecoderWithoutMaxAllocation() throws Exception {
        assertBoundedMemory(new JZlibDecoder(ZlibWrapper.ZLIB, 0), deflate(ZlibWrapper.ZLIB));
    }

    @Test
    public void testJZlibDecoderWithoutMaxAllocationGzip() throws Exception {
        assertBoundedMemory(new JZlibDecoder(ZlibWrapper.GZIP, 0), gzip());
    }

    @Test
    public void testBrotliDecoder() throws Exception {
        assumeTrue(Brotli.isAvailable());
        assertBoundedMemory(new BrotliDecoder(), brotli());
    }

    @Test
    public void testZstdDecoder() {
        assumeTrue(Zstd.isAvailable());
        assertBoundedMemory(new ZstdDecoder(), com.github.luben.zstd.Zstd.compress(new byte[UNCOMPRESSED_SIZE]));
    }

    @Test
    public void testZstdDecoderWithoutMaxAllocation() {
        assumeTrue(Zstd.isAvailable());
        assertBoundedMemory(new ZstdDecoder(0), com.github.luben.zstd.Zstd.compress(new byte[UNCOMPRESSED_SIZE]));
    }

    private static void assertBoundedMemory(ChannelHandler decoder, byte[] compressed) {
        assertTrue(compressed.length < UNCOMPRESSED_SIZE / 256, "compressed size: " + compressed.length);

        MemoryTrackingHandler endHandler = new MemoryTrackingHandler();
        EmbeddedChannel channel = new EmbeddedChannel(decoder, endHandler);
        channel.config().setAllocator(new PooledByteBufAllocator(false));
        try {
            channel.writeInbound(Unpooled.wrappedBuffer(compressed));
        } finally {
            channel.finishAndReleaseAll();
        }

        assertEquals(UNCOMPRESSED_SIZE, endHandler.total);
        assertTrue(endHandler.maxUsedMemory < MEMORY_LIMIT,
                "memory in use while decompressing: " + endHandler.maxUsedMemory);
    }

    private static byte[] deflate(ZlibWrapper wrapper) throws IOException {
        ByteArrayOutputStream bytesOut = new ByteArrayOutputStream();
        DeflaterOutputStream deflaterOut = new DeflaterOutputStream(bytesOut,
                new Deflater(Deflater.BEST_COMPRESSION, wrapper == ZlibWrapper.NONE));
        deflaterOut.write(new byte[UNCOMPRESSED_SIZE]);
        deflaterOut.close();
        return bytesOut.toByteArray();
    }

    private static byte[] gzip() throws IOException {
        ByteArrayOutputStream bytesOut = new ByteArrayOutputStream();
        GZIPOutputStream gzipOut = new GZIPOutputStream(bytesOut);
        gzipOut.write(new byte[UNCOMPRESSED_SIZE]);
        gzipOut.close();
        return bytesOut.toByteArray();
    }

    private static byte[] brotli() throws IOException {
        ByteArrayOutputStream bytesOut = new ByteArrayOutputStream();
        BrotliOutputStream brotliOut = new BrotliOutputStream(bytesOut, new Encoder.Parameters().setQuality(4));
        byte[] chunk = new byte[1024 * 1024];
        for (int i = 0; i < UNCOMPRESSED_SIZE / chunk.length; i++) {
            brotliOut.write(chunk);
            // Flush after every write, as BrotliEncoder does.
            brotliOut.flush();
        }
        brotliOut.close();
        return bytesOut.toByteArray();
    }

    private static final class MemoryTrackingHandler extends ChannelInboundHandlerAdapter {
        long total;
        long maxUsedMemory;

        @Override
        public void channelRead(ChannelHandlerContext ctx, Object msg) {
            ByteBuf buf = (ByteBuf) msg;
            try {
                total += buf.readableBytes();
                PooledByteBufAllocator allocator = (PooledByteBufAllocator) ctx.alloc();
                long used = allocator.metric().usedHeapMemory() + allocator.metric().usedDirectMemory();
                maxUsedMemory = Math.max(maxUsedMemory, used);
            } finally {
                buf.release();
            }
        }
    }
}
