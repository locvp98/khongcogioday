"""Per-TXT Muse account reservations (GUI-independent).

A selection reserves an account even BEFORE its Chrome launches. Available
choices are enabled accounts that have neither been opened nor reserved for
another TXT. Selecting/clearing happens only after the active run has become
idle; the UI must not release a reservation while a worker still owns it.
"""
from __future__ import annotations
import time
import re


def additional_tokens_exhausted(usage):
    return bool(re.search(r'Token bổ sung: [\d.]+% đã dùng \(0(?:[.,]0+)? token còn lại\)',
                          usage or '', re.I))


def account_limit_active(account):
    return daily_limit_active(account) or additional_tokens_exhausted(account.get('usage_snapshot'))


def daily_limit_active(account):
    return float(account.get('daily_limit_until') or 0) > time.time()


class AccountPicker:
    def __init__(self):
        self.selected: dict[str, str] = {}  # txt key -> account id
        self.opened: set[str] = set()  # browsers opened in this application session
        self.backups: dict[str, str] = {}
        self.held_primary: dict[str, str] = {}
        self.parallel: dict[str, tuple[str, ...]] = {}

    def available(self, accounts: list[dict], key: str,
                  *, running_accounts=(), hazardous_accounts=(), include_opened=False) -> list[dict]:
        reserved_by_others = {aid for owner, aid in self.selected.items() if owner != key}
        reserved_by_others.update(self.backups.values())
        reserved_by_others.update(self.held_primary.values())
        reserved_by_others.update(aid for owner, group in self.parallel.items() if owner != key for aid in group)
        excluded = (reserved_by_others | (set() if include_opened else self.opened) | set(running_accounts) |
                    set(hazardous_accounts))
        return [a for a in accounts if a.get('enabled', True)
                and a['id'] not in excluded and not account_limit_active(a)]

    def choose(self, key: str, account_id: str | None, accounts: list[dict],
               *, running_keys=(), running_accounts=(), hazardous_accounts=()):
        if key in running_keys:
            raise ValueError('Tab đang chạy hoặc đang chờ PAUSE; chỉ đổi tài khoản sau khi đã dừng an toàn.')
        if not account_id:
            self.selected.pop(key, None)
            return
        if account_id == self.selected.get(key):
            # The account can remain selected when its own Chrome is already open.
            return
        allowed = {a['id'] for a in self.available(
            accounts, key, running_accounts=running_accounts,
            hazardous_accounts=hazardous_accounts)}
        if account_id not in allowed:
            raise ValueError('Tài khoản này đã mở, đang chạy, bị khóa hoặc đã được tab khác chọn.')
        self.selected[key] = account_id

    def remove_account(self, account_id: str):
        for key, aid in list(self.selected.items()):
            if aid == account_id:
                self.selected.pop(key)
        self.opened.discard(account_id)

    def clear_tabs(self):
        self.selected.clear()
        self.backups.clear()
        self.held_primary.clear()
        self.parallel.clear()
