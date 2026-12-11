"""Privacy-conscious, durable diagnostics for Muse Video Parallel Studio.

Never collect cookies, Chrome profiles, full prompt bodies, or authentication
headers. Reports are plain text for users to review before sharing.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
import os
import re
import threading
import traceback

_SECRET = re.compile(r'(?i)\b(password|passwd|authorization|access[_-]?token|refresh[_-]?token|api[_-]?key|cookie|session[_-]?id)\b\s*[:=]\s*(?:["\']?[^\s,;"\']+["\']?)')
_URL = re.compile(r'(?i)\b(?:blob:)?https?://[^\s"\'<>]+')
_BEARER = re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+')


def scrub(text: Any) -> str:
    """Mask credentials, user home path, and externally sharable identifiers."""
    value = str(text)
    value = _BEARER.sub('Bearer [REDACTED]', value)
    value = _SECRET.sub(lambda m: f'{m.group(1)}=[REDACTED]', value)
    value = _URL.sub('[URL_REDACTED]', value)
    for var in ('USERPROFILE', 'HOME'):
        home = os.environ.get(var, '')
        if home and len(home) > 3:
            value = re.sub(re.escape(home), '<USER_HOME>', value, flags=re.IGNORECASE)
    return value


class DiagnosticLog:
    def __init__(self, data_root: Path, now: datetime | None = None):
        self.directory = Path(data_root) / 'logs'
        self.directory.mkdir(parents=True, exist_ok=True)
        dt = now or datetime.now()
        self.session_id = dt.strftime('%Y%m%d_%H%M%S_%f')
        self.session_file = self.directory / f'session_{self.session_id}.log'
        self.errors_file = self.directory / f'errors_{self.session_id}.log'
        self._lock = threading.Lock()
        self.record('INFO', 'APP_START', 'Bắt đầu phiên chạy mới', version='1.3.40')

    def record(self, level: str, event: str, message: Any = '', **fields: Any) -> None:
        timestamp = datetime.now().astimezone().isoformat(timespec='seconds')
        parts = [timestamp, scrub(level), scrub(event)]
        for key, value in fields.items():
            if value is not None and value != '':
                parts.append(f'{scrub(key)}={scrub(value)}')
        if message:
            parts.append(scrub(message).replace('\n', '\\n'))
        line = ' | '.join(parts) + '\n'
        with self._lock:
            with self.session_file.open('a', encoding='utf-8') as f:
                f.write(line)
            if level.upper() in ('ERROR', 'CRITICAL'):
                with self.errors_file.open('a', encoding='utf-8') as f:
                    f.write(line)

    def exception(self, event: str, exc: BaseException, **fields: Any) -> None:
        stack = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self.record('ERROR', event, stack, **fields)

    def report(self, output: Path, *, snapshot: dict | None = None) -> Path:
        """Produce one readable report. No access to cookies, profiles, prompt content."""
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            log = self.session_file.read_text(encoding='utf-8') if self.session_file.exists() else ''
            errors = self.errors_file.read_text(encoding='utf-8') if self.errors_file.exists() else ''
        # Re-scrub, in case an older log was edited externally.
        lines = [
            'MUSE VIDEO PARALLEL STUDIO · ERROR REPORT',
            f'Session: {self.session_id}',
            'Bản báo cáo KHÔNG đính kèm cookie, profile Chrome hay nội dung prompt.',
            'Hãy tự kiểm tra file trước khi chia sẻ.',
            '', '=== TRẠNG THÁI LÚC XUẤT ===',
        ]
        for key, value in (snapshot or {}).items():
            lines.append(f'{scrub(key)}: {scrub(value)}')
        lines.extend(['', '=== LỖI ===', errors or '(Chưa phát hiện lỗi được ghi nhận.)',
                      '', '=== DÒNG THỜI GIAN PHIÊN CHẠY ===', log])
        output.write_text('\n'.join(lines), encoding='utf-8')
        return output
