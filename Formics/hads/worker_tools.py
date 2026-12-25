"""Bounded built-in fake capabilities for the scoped worker-request path. Additive; local only.

The operator may enroll two independent synthetic fixtures for a project:

1. `enroll_fake` — the `fake-checker` tool with the single allowlisted operation `checker_png`. It
   paints a small checkerboard PNG deterministically from validated integer arguments in this
   process. It never starts a program, opens a socket, reads another project file, installs
   anything or sends data out.
2. `enroll_verifier` — the `fake-verifier` tool with the single allowlisted operation
   `verify_report`. It returns a deterministic, bounded, canonical JSON *synthetic verification
   report* built purely from validated declared inputs (`subject` and 1–16 declared checks). It
   runs no tests, compiler, engine or tool, inspects no project file, and explicitly says it is a
   synthetic placeholder — not evidence of real verification or execution. It is stored as a
   distinct additive result kind (`fake-verification` capability, `.vjson` target extension,
   `verification-report` type, canonical validator `verification_facts`). Media inspection never
   accepts verification reports and this fixture never produces media.

Workers reach either only through the existing typed request channel:
  worker reply -> HADS-NEED {"kind":"asset-tool","name":"fake-verifier","why":...,
                            "media":{"operation":"verify_report","path":"reports/check.vjson"}}
  assets.finish / assets.validate_need  -> allowlist, operation, content folder, extension and path checks
  lead or department manager proposal   -> one call approved by the operator (Media requests or consent)
  assets.reserve                        -> enrollment, pin, terms, role, department, budget, spend cap, concurrency
  assets.execute -> worker_tools.produce() -> bounded arguments validated again; deterministic bytes
  assets.finish                         -> strict result-kind/type validator, stages for operator review
  operator approval in Monitor > Reviews installs the file; nothing is written before that.

Arbitrary shell access, direct worker tool access, third-party installation and outbound data are
not part of this capability or path. Enrollment grants no execution by itself.
"""
import json
import struct
import time
import zlib

from .context import safe
from .workspace import manifest, require

FAKE_ID = 'fake-checker'
FAKE_NAME = 'Fake checker painter'
OPERATION = 'checker_png'
VERSION = '1'
MAX_BYTES = 32 * 1024
DEFAULT_SCHEMA = dict(type='object', additionalProperties=False, required=['width', 'height'],
                      properties=dict(width=dict(type='integer', minimum=4, maximum=64),
                                      height=dict(type='integer', minimum=4, maximum=64),
                                      shade=dict(type='integer', minimum=0, maximum=255),
                                      note=dict(type='string', maxLength=80)))
ALLOWED = ('width', 'height', 'shade', 'note')

# ---------------------------------------------------------------- synthetic verification report fixture
VERIFY_ID = 'fake-verifier'
VERIFY_NAME = 'Fake verifier (synthetic report)'
VERIFY_KIND = 'fake-verification'
VERIFY_OPERATION = 'verify_report'
VERIFY_TYPE = 'verification-report'
VERIFY_EXT = 'vjson'
VERIFY_RESULT = 'verification'
VERIFY_SCHEMA_ID = 'formics.synthetic-verification.v1'
VERIFY_NOTE = ('SYNTHETIC FIXTURE ONLY. No code, test, build, engine or tool was executed, compiled or verified. '
               'This deterministic placeholder is not evidence of real verification or execution; '
               'it is not a claim that anything passed.')
MAX_VERIFY_BYTES = 8 * 1024
MAX_VERIFY_CHECKS = 16
VERIFY_RESULTS = ('pass', 'fail', 'skipped')
VERIFY_REPORT_KEYS = ('schema', 'synthetic', 'fixture', 'operation', 'subject', 'checks',
                      'declared_counts', 'synthetic_verdict', 'note')
DEFAULT_VERIFY_SCHEMA = dict(
    type='object', additionalProperties=False, required=['subject', 'checks'],
    properties=dict(
        subject=dict(type='string', minLength=1, maxLength=120),
        checks=dict(type='array', maxItems=MAX_VERIFY_CHECKS, items=dict(
            type='object', additionalProperties=False, required=['name', 'result'],
            properties=dict(name=dict(type='string', minLength=1, maxLength=80),
                            result=dict(type='string', enum=list(VERIFY_RESULTS)),
                            detail=dict(type='string', maxLength=200))))))


def produce(operation, arguments):
    """Return bounded fixture bytes for one allowlisted operation. Pure; no I/O, process, network, randomness or time."""
    if operation == VERIFY_OPERATION:
        return verification_report(arguments)
    from . import tool_schema
    require(operation == OPERATION, 'Only ' + OPERATION + ' is offered by this fixture capability')
    require(isinstance(arguments, dict) and set(arguments) <= set(ALLOWED),
            'checker_png accepts width, height and optional shade or note')
    problems, partial = tool_schema.check(DEFAULT_SCHEMA, arguments)
    require(not problems and not partial, 'Invalid checker_png arguments: ' + ('; '.join(problems) or 'schema not fully checked'))
    width, height = arguments['width'], arguments['height']
    shade = arguments.get('shade', 96)
    for value, low, high, name in ((width, 4, 64, 'width'), (height, 4, 64, 'height'), (shade, 0, 255, 'shade')):
        require(type(value) is int and low <= value <= high, name + ' must be an integer from ' + str(low) + ' to ' + str(high))
    return _checker_png(width, height, shade)


def _clean_text(value, where, low, high):
    """Strict declared-input text: stripped printable text within bounds, no credentials/secrets."""
    require(isinstance(value, str), where + ' must be text')
    require(value == value.strip(), where + ' must not start or end with whitespace')
    require(low <= len(value) <= high, where + ' must be ' + str(low) + '-' + str(high) + ' characters')
    require(not any(ord(ch) < 32 or ord(ch) == 127 for ch in value), where + ' must not contain control characters')
    safe(value)
    return value


def _verification_arguments(arguments):
    """Validate declared synthetic report inputs strictly (schema, bounds, unique names, safe text)."""
    require(isinstance(arguments, dict), 'verify_report arguments must be an object')
    require(set(arguments) <= {'subject', 'checks'},
            'verify_report accepts subject and checks only; unexpected arguments are not accepted')
    from . import tool_schema
    problems, partial = tool_schema.check(DEFAULT_VERIFY_SCHEMA, arguments)
    require(not problems and not partial,
            'Invalid verify_report arguments: ' + ('; '.join(problems) or 'schema not fully checked'))
    subject = _clean_text(arguments['subject'], 'subject', 1, 120)
    checks = arguments['checks']
    require(isinstance(checks, list) and 1 <= len(checks) <= MAX_VERIFY_CHECKS,
            'checks must contain 1-' + str(MAX_VERIFY_CHECKS) + ' declared check objects')
    seen, out = set(), []
    for i, check in enumerate(checks):
        where = 'checks[' + str(i) + ']'
        require(isinstance(check, dict) and {'name', 'result'} <= set(check) <= {'name', 'result', 'detail'},
                where + ' accepts name, result and optional detail; unexpected fields are not accepted')
        name = _clean_text(check['name'], where + '.name', 1, 80)
        require(name.casefold() not in seen, where + '.name must be unique (case-insensitive)')
        seen.add(name.casefold())
        result = check['result']
        require(isinstance(result, str) and result in VERIFY_RESULTS, where + '.result must be pass, fail or skipped')
        detail = _clean_text(check.get('detail', ''), where + '.detail', 0, 200)
        out.append(dict(name=name, result=result, detail=detail))
    return subject, out


def validate_verification(arguments):
    """Public strict declared-input validation for verify_report (raises ValueError before consent)."""
    return _verification_arguments(arguments)


def verification_report(arguments):
    """Pure deterministic canonical JSON bytes for a labelled synthetic verification report.

    The report lists only worker-declared checks; nothing is executed or verified. Every output is
    self-labelled synthetic with an explicit non-claim note and bounded to MAX_VERIFY_BYTES."""
    subject, checks = _verification_arguments(arguments)
    counts = {'total': len(checks), 'pass': sum(c['result'] == 'pass' for c in checks),
              'fail': sum(c['result'] == 'fail' for c in checks),
              'skipped': sum(c['result'] == 'skipped' for c in checks)}
    if counts['fail'] == 0 and counts['skipped'] == 0:
        verdict = 'simulated-pass'
    elif counts['fail'] == 0:
        verdict = 'simulated-incomplete'
    else:
        verdict = 'simulated-fail'
    report = dict(schema=VERIFY_SCHEMA_ID, synthetic=True, fixture=VERIFY_ID, operation=VERIFY_OPERATION,
                  subject=subject,
                  checks=[dict(name=c['name'], declared_result=c['result'], detail=c['detail']) for c in checks],
                  declared_counts=counts, synthetic_verdict=verdict, note=VERIFY_NOTE)
    raw = json.dumps(report, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')
    require(len(raw) <= MAX_VERIFY_BYTES, 'Synthetic verification report exceeds the bounded size')
    return raw


def _reject_constant(value):
    raise ValueError('Non-finite number in synthetic verification report')


def verification_facts(raw):
    """Strict validator for stored synthetic verification report bytes. Type/verdict facts only.

    Only the exact canonical bytes of the built-in fixture are accepted (labels, structure, counts,
    verdict, declared inputs and byte-for-byte canonical serialisation all checked). This is not a
    media inspector: existing media types remain validated by assets.inspect and are never relaxed."""
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_VERIFY_BYTES,
            'Synthetic verification report is empty or exceeds the bounded size')
    try:
        text = raw.decode('ascii')
    except UnicodeDecodeError:
        raise ValueError('Synthetic verification report must be canonical ASCII JSON') from None
    try:
        report = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, TypeError):
        raise ValueError('Synthetic verification report is not valid JSON') from None
    require(isinstance(report, dict) and set(report) == set(VERIFY_REPORT_KEYS),
            'Synthetic verification report has unexpected fields')
    require(report.get('schema') == VERIFY_SCHEMA_ID and report.get('synthetic') is True
            and report.get('fixture') == VERIFY_ID and report.get('operation') == VERIFY_OPERATION
            and report.get('note') == VERIFY_NOTE,
            'Not a labelled synthetic verification fixture report')
    checks = report.get('checks')
    require(isinstance(checks, list) and 1 <= len(checks) <= MAX_VERIFY_CHECKS,
            'Invalid synthetic verification checks')
    declared = []
    for check in checks:
        require(isinstance(check, dict) and set(check) == {'name', 'declared_result', 'detail'},
                'Invalid synthetic verification check fields')
        declared.append(dict(name=check['name'], result=check['declared_result'], detail=check['detail']))
    try:
        canonical = verification_report(dict(subject=report.get('subject'), checks=declared))
    except ValueError:
        raise ValueError('Synthetic verification report failed strict validation') from None
    require(raw == canonical, 'Synthetic verification report is not the canonical fixture output')
    return dict(type=VERIFY_TYPE, bytes=len(raw), width=None, height=None, synthetic=True,
                verdict=report['synthetic_verdict'], checks=len(declared))


def _checker_png(width, height, shade):
    """Small valid RGBA PNG checkerboard: 4x4 cells alternating shade and its complement."""
    rows = bytearray()
    for y in range(height):
        rows.append(0)                       # filter type 0 (None)
        for x in range(width):
            dark = ((x // 4) + (y // 4)) % 2 == 0
            r = shade if dark else 255 - shade
            g = shade // 2 if dark else 255 - shade // 2
            b = 255 - shade if dark else shade
            rows += bytes((r, g, b, 255))
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    header = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    raw = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(bytes(rows), 9)) + chunk(b'IEND', b'')
    require(len(raw) <= MAX_BYTES, 'Fixture PNG exceeds the bounded output size')
    return raw


def enroll_fake(store, note=''):
    """Operator-only, explicit enrollment of the built-in fake capability for this project.

    Reuses trusted-input checks (setup files and exact manifest match). It grants no external tool,
    process, network or installation authority: calls still need per-call approval and review.
    """
    from . import capabilities, notices
    from .claude_project import check_project
    from pathlib import Path
    note = safe((note or '').strip())[:400]
    before = store.read()
    check_project(store, before['id'], Path(before['binding']['repo']))
    require(manifest(before['binding']['repo']) == before['snapshot'],
            'Project changed outside Formics. Refresh before enrolling.')
    with store.edit({'enroll_fake': FAKE_ID}, 'operator', acquire=True) as s:
        require(s['cursor'] == before['cursor'], 'Project changed. Refresh before enrolling.')
        c = capabilities.state(s)
        entry = dict(id=FAKE_ID, name=FAKE_NAME, kind='fake-media', family='fake', builtin=True, version=VERSION,
                     path=None, size=0, mtime=0, sha256=None, operations=[OPERATION],
                     roles=['lead', 'manager', 'worker', 'planner'], approval='per-call', cost=0.0,
                     data_policy='local', timeout=30,
                     notes=note or 'Built-in synthetic checkerboard PNG; in-process only; no external process, network or install.',
                     schemas={OPERATION: dict(description='Deterministic checkerboard PNG (no external tool).',
                                              input=DEFAULT_SCHEMA, truncated=False)},
                     enrolled=time.time(), approved_by='operator')
        c['enrolled'][FAKE_ID] = entry
        notices.add(s, 'capability', f"Enrolled {FAKE_NAME} ({FAKE_ID}) · built-in local fixture capability")
    return entry


def remove_fake(store):
    """Operator-only removal of the built-in fake capability. Existing staged items stay as recorded."""
    from . import capabilities
    capabilities.remove(store, FAKE_ID)


def enroll_verifier(store, note=''):
    """Operator-only, explicit enrollment of the built-in synthetic verification-report fixture.

    Separate from enroll_fake: an operator chooses this fixture independently. Reuses trusted-input
    checks (setup files and exact manifest match). It grants no test/compile/engine/tool authority:
    the fixture only packages declared inputs into a labelled synthetic JSON placeholder, and calls
    still need per-call approval plus per-output operator review/install."""
    from . import capabilities, notices
    from .claude_project import check_project
    from pathlib import Path
    note = safe((note or '').strip())[:400]
    before = store.read()
    check_project(store, before['id'], Path(before['binding']['repo']))
    require(manifest(before['binding']['repo']) == before['snapshot'],
            'Project changed outside Formics. Refresh before enrolling.')
    with store.edit({'enroll_verifier': VERIFY_ID}, 'operator', acquire=True) as s:
        require(s['cursor'] == before['cursor'], 'Project changed. Refresh before enrolling.')
        c = capabilities.state(s)
        entry = dict(id=VERIFY_ID, name=VERIFY_NAME, kind=VERIFY_KIND, family='fake', builtin=True, version=VERSION,
                     path=None, size=0, mtime=0, sha256=None, operations=[VERIFY_OPERATION],
                     roles=['lead', 'manager', 'worker', 'planner'], approval='per-call', cost=0.0,
                     data_policy='local', timeout=30,
                     notes=note or ('Built-in synthetic verification-report JSON; deterministic in-process only; '
                                    'no test, compile, engine, process, network or install. Not real verification.'),
                     schemas={VERIFY_OPERATION: dict(
                         description='Deterministic synthetic verification report JSON (declared checks only; '
                                     'no test, compile, engine, process, network or install; not real verification).',
                         input=DEFAULT_VERIFY_SCHEMA, truncated=False)},
                     enrolled=time.time(), approved_by='operator')
        c['enrolled'][VERIFY_ID] = entry
        notices.add(s, 'capability', f"Enrolled {VERIFY_NAME} ({VERIFY_ID}) · built-in synthetic verification report fixture")
    return entry


def remove_verifier(store):
    """Operator-only removal of the built-in synthetic verification fixture. Existing staged items stay."""
    from . import capabilities
    capabilities.remove(store, VERIFY_ID)
