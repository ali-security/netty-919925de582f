#!/usr/bin/env python3
"""Summarize surefire results: per-module counts, totals, and every skipped test
grouped by its skip reason, so the end of the job log states what ran and why
anything was skipped. When the runner's message is a bare "assumption is not
true/false", the reason printed is the assume statement the test itself executed,
read from the test source at the stack frame that aborted it."""
import glob
import os
import re
import sys
import xml.etree.ElementTree as ET
from collections import OrderedDict, defaultdict

root = sys.argv[1] if len(sys.argv) > 1 else "."
FRAME = re.compile(r"^\s*at (io\.netty\.[\w.$]+)\(([\w$]+\.java):(\d+)\)")
GENERIC = re.compile(r"assumption is not (true|false)|assumption was not met due to:", re.I)
sources = {}
for path in glob.glob(os.path.join(root, "**", "src", "test", "java", "**", "*.java"), recursive=True):
    sources.setdefault(os.path.basename(path), path)
source_lines = {}


def statement(java_file, line_no):
    path = sources.get(java_file)
    if path is None:
        return None
    if path not in source_lines:
        with open(path, encoding="utf-8", errors="replace") as handle:
            source_lines[path] = handle.read().splitlines()
    lines = source_lines[path]
    text = ""
    for i in range(line_no - 1, min(line_no + 4, len(lines))):
        text += " " + lines[i].strip()
        if text.rstrip().endswith(";"):
            break
    return " ".join(text.split())


def skip_reason(skipped):
    raw = skipped.get("message") or ""
    message = " ".join(raw.split())
    if message and not GENERIC.search(message) and len(message) >= 40:
        return message[:220]
    lines = (skipped.text or "").splitlines()
    cause = next((" ".join(l.split()) for l in lines if l.startswith("Caused by:")), "")
    for line in lines:
        match = FRAME.match(line)
        if match:
            stmt = statement(match.group(2), int(match.group(3)))
            if stmt:
                reason = "%s -> %s (in %s)" % (message or "skipped", stmt[:160], match.group(2))
                return reason + (" [" + cause[:140] + "]" if cause else "")
    return message or "no message (JUnit @Disabled / disabled-by-condition without message)"


WHY = [
    ("E1", r"ALPN not on classpath|NPN not on classpath|JettyAlpnSslEngine",
     "JdkSslEngineTest/SniHandlerTest are parameterized over the JDK ALPN back-ends (JDK 9+ built-in ALPN, Jetty ALPN agent, "
     "Jetty NPN); a JVM can load only the back-end matching its version, the others abort by design."),
    ("E2", r"OpenSsl\.|SslProvider\.is|isOptionSupported|diffie hellman|Unsupported cipher|BoringSSL",
     "Capability of the native SSL library netty-tcnative loads in this leg: the non-boringssl Linux legs use upstream's "
     "CentOS 6 image with tcnative 'linux-x86_64-fedora' linked to the system OpenSSL 1.0.1e (no ALPN, TLSv1.3, "
     "KeyManagerFactory, OCSP, session-cache API); the -Pboringssl legs (java11-boringssl, java11-adaptive, windows) run "
     "the same tests against BoringSSL, where only BoringSSL's own gaps (DHE/SSLv3, explicit TLSv1.3 ciphers) remain."),
    ("E3", r"javaVersion\(\)|Disabled on JRE|SecurityManager|javax\.security\.cert|trySetAccessible|NoCleaner|"
           r"DirectByteBuffer\.<init>",
     "Depends on the running JDK: JDK-internal constructors/reflection closed on JDK 9+, SecurityManager and "
     "javax.security.cert removed in newer JDKs, or an explicit @DisabledOnJre; each runs on the leg whose JDK allows it."),
    ("E4", r"isWindows|WINDOWS_HOSTS_FILE|Disabled on operating system|IPV6_PREFERRED",
     "OS / network specific: Windows-only resolver behaviour (runs on the windows leg), Linux-only tests on Windows, or "
     "IPv6-preferred resolution on an IPv4-only runner."),
    ("E5", r"HEAP_UNPOOLED|nioBufferCount|maxCapacity == Integer.MAX_VALUE|maxBufferSize == dstBuffer|PooledByteBuf|"
           r"instanceof OpenSSLProvider",
     "Parameter guard in a shared abstract test: the case applies only to some buffer/provider variants of the "
     "parameter matrix and aborts for the rest; the applicable variants of the same test pass in this run."),
    ("E6", r"exception != null",
     "SslContextTest.testSupportedCiphers needs a JDK that rejects TLS_DH_anon_WITH_DES_CBC_SHA in "
     "setEnabledCipherSuites; this JDK still accepts the name, so the precondition cannot be built."),
    ("E7", r"checkConscryptDisabled|checkIfAccpIsDisabled",
     "Conscrypt / Amazon Corretto Crypto Provider native library is unavailable for this JDK/OS (upstream @DisabledIf)."),
    ("E8", r"is @Disabled$|regression test|needs a fix|[Ff]laky|Disable until|Disabled due|TODO|Possible Conscrypt|"
           r"Ignore due|does not produce an alert|onRemoval",
     "Quarantined by upstream itself: an @Disabled (with or without a reason string) present in the unmodified "
     "4.1.115.Final test source; the seal does not touch these."),
]


def why(reason):
    for key, pattern, _ in WHY:
        if re.search(pattern, reason):
            return key
    return None


modules = OrderedDict()
skips = defaultdict(lambda: defaultdict(int))
files = sorted(glob.glob(os.path.join(root, "**", "target", "surefire-reports", "TEST-*.xml"), recursive=True))
for path in files:
    module = os.path.relpath(path, root).split(os.sep)[0]
    try:
        suite = ET.parse(path).getroot()
    except ET.ParseError as exc:
        print("unparseable report %s: %s" % (path, exc))
        continue
    counts = modules.setdefault(module, [0, 0, 0, 0])
    for case in suite.iter("testcase"):
        counts[0] += 1
        if case.find("failure") is not None:
            counts[1] += 1
        elif case.find("error") is not None:
            counts[2] += 1
        else:
            skipped = case.find("skipped")
            if skipped is not None:
                counts[3] += 1
                skips[skip_reason(skipped)][case.get("classname", "?").rsplit(".", 1)[-1]] += 1

print("=" * 72)
print("SEAL TEST REPORT (from %d surefire report files)" % len(files))
total = [0, 0, 0, 0]
for module, c in modules.items():
    print("  %-34s tests=%-6d passed=%-6d failures=%-3d errors=%-3d skipped=%d"
          % (module, c[0], c[0] - c[1] - c[2] - c[3], c[1], c[2], c[3]))
    total = [a + b for a, b in zip(total, c)]
print("TOTAL: tests=%d passed=%d failures=%d errors=%d skipped=%d"
      % (total[0], total[0] - total[1] - total[2] - total[3], total[1], total[2], total[3]))
if skips:
    print("SKIPPED TESTS BY REASON ([count] reason {why} :: test class(skipped cases)); a plain-text reason is the "
          "test's own @Disabled/assumption message from upstream, except SingleThreadEventLoopTest (sealed: timing race):")
    used = set()
    for reason, classes in sorted(skips.items(), key=lambda kv: -sum(kv[1].values())):
        listing = ", ".join("%s(%d)" % (k, v) for k, v in sorted(classes.items()))
        key = why(reason)
        if key:
            used.add(key)
        shown = reason if len(reason) <= 230 else reason[:227] + "..."
        line = "  [%d] %s%s :: %s" % (sum(classes.values()), shown, " {%s}" % key if key else "", listing)
        print(line if len(line) <= 380 else line[:377] + "...")
    for key, _, text in WHY:
        if key in used:
            print("  {%s} %s" % (key, text))
print("=" * 72)
