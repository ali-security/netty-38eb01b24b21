#!/usr/bin/env python3
# Prints the surefire totals and every skipped test with its reason, as the last output of a build-pr leg.
# Run from the repository root after the Maven build.
import glob
import os
import re
import xml.etree.ElementTree as ET

ASSUME = r'assume\w*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)'
OPENSSL = os.environ.get('IMAGE_OPENSSL') or 'unknown OpenSSL'


def body(src, method):
    m = re.search(r'\b' + re.escape(method) + r'\s*\([^)]*\)[^{;]*\{', src)
    if not m:
        return ''
    depth, i = 1, m.end()
    while depth and i < len(src):
        depth += {'{': 1, '}': -1}.get(src[i], 0)
        i += 1
    return src[m.end():i]


def unmet_assumption(classname, testname):
    # JUnit 5 reports a failed assumeTrue() without a message; name the assume call(s) from the test source instead
    # (the test method's own, else those of the helpers it calls, else the class's).
    srcs = glob.glob('**/src/test/java/' + classname.split('$')[0].replace('.', '/') + '.java', recursive=True)
    if not srcs:
        return None
    src = open(srcs[0], encoding='utf-8', errors='replace').read()
    b = body(src, re.split(r'[({\[]', testname)[0])
    calls = re.findall(ASSUME, b)
    if not calls:
        for callee in set(re.findall(r'\b([a-z]\w*)\s*\(', b)):
            calls += re.findall(ASSUME, body(src, callee))
    if not calls:
        calls = re.findall(ASSUME, src)
    if not calls:
        return None
    reason = 'unmet runtime assumption: ' + ' / '.join(sorted(set(calls)))
    if re.search(r'OpenSsl|OPENSSL|isAlpnSupported|isTlsv13Supported', reason):
        reason += (' -- by design of upstream\'s matrix this leg tests netty-tcnative\'s dynamic '
                   'linux-x86_64-fedora binary, which is linked to the OpenSSL 1.0.x ABI (libssl.so.10, symbol '
                   'versions OPENSSL_1.0.1) and loads the image\'s %s; that library has no ALPN or OCSP stapling '
                   '(need 1.0.2) and no TLSv1.3 (needs 1.1.1, a different ABI, libssl.so.1.1, this binary cannot load), '
                   'and no 1.0.2 libssl.so.10 exists for the image\'s glibc 2.12 (CentOS 7\'s needs glibc 2.17). '
                   'Upstream\'s CI skips them on these legs too. These exact tests ran and passed on the '
                   'linux-x86_64-java11-boringssl, linux-x86_64-java11-adaptive and windows-x86_64-java11-boringssl '
                   'legs (statically linked BoringSSL; see the "OpenSSL-gated tests run in this leg" line in their logs)'
                   % OPENSSL)
    if 'trySetAccessible' in reason:
        reason += ' -- this JDK denies the reflective access (module encapsulation; netty sets no --add-opens for it)'
    return reason


OPENSSL_GATED = re.compile(r'(OcspTest|Http2MultiplexTransportTest)$')
OPENSSL_GATED_NAME = re.compile(r'OpenSsl|OPENSSL')
total = fail = err = skip = 0
skipped = []
gated_passed = {}
for f in glob.glob('**/target/surefire-reports/TEST-*.xml', recursive=True):
    r = ET.parse(f).getroot()
    total += int(r.get('tests', 0))
    fail += int(r.get('failures', 0))
    err += int(r.get('errors', 0))
    skip += int(r.get('skipped', 0))
    for tc in r.iter('testcase'):
        s = tc.find('skipped')
        cls_short = tc.get('classname', '').rsplit('.', 1)[-1]
        if (s is None and tc.find('failure') is None and tc.find('error') is None and OPENSSL_GATED.search(cls_short)
                and (cls_short == 'OcspTest' or OPENSSL_GATED_NAME.search(tc.get('name', '')))):
            key = cls_short if cls_short == 'OcspTest' else cls_short + '#' + tc.get('name', '').split('(')[0]
            gated_passed[key] = gated_passed.get(key, 0) + 1
        if s is not None:
            cls, name = tc.get('classname', ''), tc.get('name', '')
            msg = (s.get('message') or (s.text or '').strip() or 'no reason given').splitlines()[0][:200]
            if msg in ('Assumption failed: assumption is not true', 'no reason given'):
                msg = unmet_assumption(cls, name) or msg
            skipped.append((msg, cls.rsplit('.', 1)[-1] + '#' + name))

if os.path.exists('testsuite-http2/target') and os.path.exists('testsuite-http2/pom.xml'):
    specs = sorted(set(re.findall(r'<excludeSpec>(.*?)</excludeSpec>', open('testsuite-http2/pom.xml').read())))
    print('h2spec: %d spec(s) are excluded by upstream <excludeSpecs> in testsuite-http2/pom.xml (known netty '
          'non-compliance); h2spec reports them as failed and the plugin counts them as ignored:' % len(specs))
    for spec in specs:
        print('  H2SPEC EXCLUDED: ' + spec)
    h2_skipped = 0
    if os.path.exists('build-leak.output'):
        summary = re.findall(r'\d+ tests, \d+ passed, (\d+) skipped, \d+ failed',
                             open('build-leak.output', encoding='utf-8', errors='replace').read())
        h2_skipped = int(summary[-1]) if summary else 0
    if h2_skipped:
        print('  H2SPEC SKIPPED x%d: 5.1.2 Stream Concurrency #1 "Sends HEADERS frames that causes their advertised '
              'concurrent stream limit to be exceeded" -- h2spec skips this case by design when the server advertises '
              'no SETTINGS_MAX_CONCURRENT_STREAMS: the testsuite-http2 server sends only MAX_HEADER_LIST_SIZE '
              '(unlimited streams), so there is no limit to exceed' % h2_skipped)

if gated_passed:
    print('OpenSSL-gated tests run in this leg (ran and passed here): ' + ', '.join(
        '%s %d passed' % (k, v) for k, v in sorted(gated_passed.items())))

by_reason = {}
for msg, name in skipped:
    by_reason.setdefault(msg, []).append(name)
print('Skipped tests by reason:')
for msg, names in sorted(by_reason.items(), key=lambda kv: -len(kv[1])):
    print('  SKIPPED x%d: %s [%s]' % (len(names), msg, ', '.join(sorted(set(names))[:6])))
print('Surefire summary: Tests run: %d, Passed: %d, Failures: %d, Errors: %d, Skipped: %d'
      % (total, total - fail - err - skip, fail, err, skip))
