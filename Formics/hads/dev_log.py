"""Bounded local developer log prototype for failures BEFORE ledger writes.

Some startup/exception failures happen before a project ledger transaction can record anything
(missing config, ledger open failure, startup crash). This module is a small manual, local-only
prototype for those cases: the caller explicitly logs a sanitized failure entry to a bounded
local file under a caller-chosen user-data/log directory or the default per-user log folder.
It is never a telemetry/upload channel: no network, provider, worker, model, subprocess or ledger
access occurs here. Nothing in the application calls it automatically; it is a manual/lead hook.

Privacy and bounds:
  * Only whitelisted context keys with safe token/integer values are kept (run/task/attempt/phase/
    stage/action/call/job/request/generation/mode/version/source/code/retry_state/state/step/operation).
    Prompt, output, brief, goal, content, note, token, password, secret, API-key and arbitrary
    text fields are dropped, never read or stored.
  * Free-text message/error strings are control-character stripped, bounded and redacted for
    credential-like and prompt/raw-output/brief-like patterns (``[redacted]``).
  * Each entry is a single ASCII JSON line; a file is capped at ``max_bytes`` and rotated up to
    ``max_rotations`` files (oldest rotation dropped), so total disk use is bounded by
    ``max_bytes * (max_rotations + 1)``. Oversize entries are shortened to fit, never written
    unbounded. Default log filename ``formics-dev.log``; max 32 KiB per file, 2 rotations.
  * The log path must be a local user-data path, never a project/git worktree or the current
    project workspace checkout: paths inside a git worktree (an ancestor ``.git``) or the current
    working directory are refused. Default is ``%LOCALAPPDATA%/Formics/logs`` on Windows or
    ``~/.local/state/formics/logs`` elsewhere; tests use disposable temp directories outside the
    checkout. Nothing here deletes ledger, project, backup or evidence records.
"""
import json
import os
import re
import time
from pathlib import Path

from .workspace import require

DEFAULT_NAME = 'formics-dev.log'
DEFAULT_MAX_BYTES = 32 * 1024
DEFAULT_MAX_ROTATIONS = 2
MIN_BYTES = 256
MAX_BYTES = 256 * 1024
MAX_ROTATIONS = 8
MAX_MESSAGE = 300
MAX_ERROR = 300
MAX_CONTEXT_FIELDS = 12

_LEVELS = ('error', 'warning', 'info')
_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
_TOKEN = re.compile(r'[A-Za-z0-9_.:+/@#-]{1,60}')
_CONTEXT_KEYS = ('run_id', 'task', 'attempt', 'phase', 'stage', 'action', 'call', 'job', 'request',
                 'generation', 'mode', 'version', 'source', 'code', 'retry_state', 'state', 'step', 'operation')
_SECRET = re.compile(r'(?i)(?:private key-----|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{16,}'
                     r'|ghp_[A-Za-z0-9]{20,}|(?:password|token|secret|api[_-]?key|authorization)\s*[:=]\s*\S+'
                     r'|Bearer\s+\S+)')
_PROMPT_LIKE = re.compile(r'(?i)\b(?:prompt|raw[ _-]?output|raw[ _-]?worker[ _-]?output|private[ _-]?content'
                          r'|brief|goal|worker[ _-]?output)\s*[:=]\s*\S+')


def default_dir():
    """Per-user local log directory; never derived from a project or ledger binding."""
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('XDG_STATE_HOME')
    if base:
        return Path(base) / 'Formics' / 'logs'
    return Path.home() / '.local' / 'state' / 'formics' / 'logs'


def _text(value, limit):
    if value is None:
        return ''
    text = value if isinstance(value, str) else str(value)
    text = ''.join(ch if ch == '\t' or ord(ch) >= 32 else ' ' for ch in text)
    text = re.sub(r'\s+', ' ', text).strip()
    text = _SECRET.sub('[redacted]', text)
    text = _PROMPT_LIKE.sub('[redacted]', text)
    if len(text) > limit:
        text = text[:max(0, limit - 3)] + '...'
    return text


def _token(value, limit=60):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if abs(value) <= 10 ** 9 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit or not _TOKEN.fullmatch(text):
        return None
    if _SECRET.search(text):
        return '[redacted]'
    return text


def _context(context):
    if context is None:
        return {}
    require(isinstance(context, dict), 'dev_log context must be an object of safe scalar fields')
    out = {}
    for key in _CONTEXT_KEYS:
        if key not in context or len(out) >= MAX_CONTEXT_FIELDS:
            continue
        value = context[key]
        if isinstance(value, bool):
            out[key] = value
        elif isinstance(value, int):
            if abs(value) <= 10 ** 9:
                out[key] = value
        elif isinstance(value, float):
            if value == value and abs(value) <= 10 ** 9:
                out[key] = round(value, 3)
        elif isinstance(value, str):
            token = _token(value, 60)
            if token is None:
                text = _text(value, 60)
                token = text or None
            if token is not None:
                out[key] = token
    return out


def _guard_path(path):
    """Refuse log paths inside a git/project worktree or the current workspace checkout."""
    resolved = Path(path).resolve()
    if resolved.exists() and (resolved.is_symlink() or not resolved.is_file()):
        raise ValueError('Developer log path must be a regular local file')
    cwd = Path.cwd().resolve()
    if resolved == cwd or resolved.is_relative_to(cwd):
        raise ValueError('Choose a local user-data log path outside the project workspace')
    current = resolved.parent
    while True:
        if (current / '.git').exists():
            raise ValueError('Choose a local user-data log path outside a project/git tree')
        if current.parent == current:
            break
        current = current.parent
    return resolved


def _entry_record(*, level, event, message, error, error_type, context, now):
    require(isinstance(level, str) and level in _LEVELS, 'level must be error, warning or info')
    require(isinstance(event, str) and event.strip(), 'event: a short developer event name')
    event_token = _token(event, 32)
    require(event_token is not None, 'event: 1-32 safe token characters')
    return dict(v=1, at=now, level=level, event=event_token,
                message=_text(message, MAX_MESSAGE),
                error_type=_token(error_type, 60) if error_type else None,
                error=_text(error, MAX_ERROR), context=_context(context))


def _fit(entry, max_bytes):
    """Shorten an entry until its JSON line fits max_bytes (never write an unbounded line)."""
    def blob(value):
        return (json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True) + '\n').encode('ascii')
    if len(blob(entry)) <= max_bytes:
        return entry, blob(entry)
    entry = dict(entry)
    entry['context'] = {}
    if len(blob(entry)) > max_bytes:
        entry['error'] = _text(entry.get('error'), 120)
    if len(blob(entry)) > max_bytes:
        entry['message'] = _text(entry.get('message'), max(20, (max_bytes - 180) // 2))
    while len(blob(entry)) > max_bytes and len(entry.get('message') or '') > 12:
        entry['message'] = entry['message'][:max(12, len(entry['message']) // 2 - 2)] + '...'
    if len(blob(entry)) > max_bytes:
        entry = dict(v=1, at=entry.get('at'), level=entry.get('level'), event=entry.get('event') or 'failure',
                     message='[truncated]', error_type=None, error='', context={})
    return entry, blob(entry)


def _write_entry(path, entry, *, max_bytes, max_rotations):
    line = (json.dumps(entry, sort_keys=True, separators=(',', ':'), ensure_ascii=True) + '\n').encode('ascii')
    path.parent.mkdir(parents=True, exist_ok=True)
    rotated = False
    size = path.stat().st_size if path.exists() else 0
    if path.exists() and size > 0 and size + len(line) > max_bytes:
        if max_rotations > 0:
            for i in range(max_rotations, 0, -1):
                src = path if i == 1 else path.with_name(path.name + '.' + str(i - 1))
                dst = path.with_name(path.name + '.' + str(i))
                if src.exists():
                    os.replace(src, dst)          # oldest rotation is overwritten (bounded)
            rotated = True
            mode = 'ab'
        else:
            mode = 'wb'                            # single-file cap: replace with the newest entry
            rotated = True
    else:
        mode = 'ab'
    with open(path, mode) as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())
    return dict(kind='dev_log_entry', path=str(path), bytes=len(line), file_bytes=path.stat().st_size,
                max_bytes=max_bytes, max_rotations=max_rotations, rotated=rotated, entry=entry)


def _bounds(max_bytes, max_rotations):
    require(isinstance(max_bytes, int) and not isinstance(max_bytes, bool) and MIN_BYTES <= max_bytes <= MAX_BYTES,
            'max_bytes: ' + str(MIN_BYTES) + '-' + str(MAX_BYTES) + ' bytes')
    require(isinstance(max_rotations, int) and not isinstance(max_rotations, bool)
            and 0 <= max_rotations <= MAX_ROTATIONS, 'max_rotations: 0-' + str(MAX_ROTATIONS))
    return max_bytes, max_rotations


def _resolve_path(path, directory, name):
    require(isinstance(name, str) and bool(_NAME.fullmatch(name)), 'log name: 1-64 safe filename characters')
    if path is not None:
        require(isinstance(path, (str, Path)) and str(path).strip(), 'path must be a local log file path')
        target = Path(path)
        require(target.name and target.suffix, 'path must name a log file (with an extension)')
    else:
        base = Path(directory) if directory is not None else default_dir()
        target = base / name
    return _guard_path(target)


def append(entry, *, path=None, directory=None, name=DEFAULT_NAME, max_bytes=DEFAULT_MAX_BYTES,
           max_rotations=DEFAULT_MAX_ROTATIONS):
    """Sanitize and append one entry to the bounded local log file (explicit manual call only).

    ``entry`` may carry level, event, message, error_type, error and context; only whitelisted
    safe fields are written (all others are dropped, never stored). Oversize entries are
    shortened to fit the per-file cap. Returns bounded write facts only.
    """
    require(isinstance(entry, dict), 'dev_log entry must be an object')
    max_bytes, max_rotations = _bounds(max_bytes, max_rotations)
    target = _resolve_path(path, directory, name)
    now = time.time()
    record = _entry_record(level=entry.get('level', 'error'), event=entry.get('event', 'failure'),
                           message=entry.get('message', ''), error=entry.get('error', ''),
                           error_type=entry.get('error_type'), context=entry.get('context'), now=now)
    record, _ = _fit(record, max_bytes)
    return _write_entry(target, record, max_bytes=max_bytes, max_rotations=max_rotations)


def log_failure(error=None, *, message='', context=None, event='failure', level='error', path=None,
                directory=None, name=DEFAULT_NAME, max_bytes=DEFAULT_MAX_BYTES,
                max_rotations=DEFAULT_MAX_ROTATIONS, now=None):
    """Manually log one sanitized failure entry for a pre-ledger/startup error.

    Accepts an exception or text plus a short developer message and whitelisted safe context.
    Never called automatically, never uploads, never touches the ledger or project files.
    """
    max_bytes, max_rotations = _bounds(max_bytes, max_rotations)
    target = _resolve_path(path, directory, name)
    error_type = type(error).__name__ if isinstance(error, BaseException) else None
    error_text = str(error) if error is not None else ''
    at = time.time() if now is None else float(now)
    require(at == at and at > 0, 'now: a positive epoch timestamp')
    record = _entry_record(level=level, event=event, message=message, error=error_text,
                           error_type=error_type, context=context, now=at)
    record, _ = _fit(record, max_bytes)
    return _write_entry(target, record, max_bytes=max_bytes, max_rotations=max_rotations)


def read(path, *, max_bytes=4000):
    """Read only the bounded tail of a developer log file (never raises for a missing file)."""
    require(isinstance(max_bytes, int) and not isinstance(max_bytes, bool) and 0 <= max_bytes <= 65536,
            'max_bytes: 0-65536')
    target = Path(path)
    if not target.is_file():
        return ''
    with open(target, 'rb') as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - max_bytes))
        return handle.read(max_bytes).decode('utf8', 'replace')
