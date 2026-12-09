"""Video-only parallel file scheduler.

Guarantee: exactly one TXT job per Chrome account, one Chrome per account,
never two accounts claiming one TXT, and never one account claiming two TXT.
An optional last-frame chain is strictly serial *inside* each TXT tab.
"""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from engine.folder_queue import discover, prepare_source_folders, status_for

BACKUP_WAIT_SECONDS = 20 * 60


@dataclass(frozen=True)
class Assignment:
    file_key: str
    account_id: str


@dataclass
class BackupRun:
    primary: str
    backup: str
    account: str
    scene: int
    deadline: float
    switches: int = 0
    phase: str = 'running'

    def observe_scene(self, scene: int, now: float):
        if self.phase == 'running' and scene > self.scene:
            self.scene = scene
            self.deadline = now + BACKUP_WAIT_SECONDS
            self.switches = 0

    def next_account(self):
        if self.switches >= 2:
            return None
        return self.backup if self.account == self.primary else self.primary


class FileScheduler:
    def __init__(self, root: Path):
        self.root = Path(root).expanduser().resolve()
        prepare_source_folders(self.root, 'video')
        self.items = {}
        self.current_keys: set[str] = set()
        self.claimed: dict[str, str] = {}  # file_name -> account_id
        self.blocked: set[str] = set()
        self.finished: set[str] = set()
        self.refresh()

    def refresh(self) -> list[str]:
        current = {item.name.casefold(): item for item in discover(self.root, 'video')}
        previous_keys = self.current_keys
        added = sorted(set(current) - previous_keys)
        self.current_keys = set(current)
        # Keep cached item state for active workers; the UI removes idle tabs
        # whose TXT is no longer present after the scan.
        self.items.update(current)
        return added

    def pending(self) -> list[str]:
        return [k for k in sorted(self.current_keys) if
                k not in self.finished and k not in self.blocked and
                k not in self.claimed and not self._is_terminal(k)]

    def _is_terminal(self, key: str) -> bool:
        st = status_for(self.items[key])
        if self.items[key].media_type == 'video':
            return not st.get('conflict') and st['done'] == st['total']
        return st.get('batch_status') in ('completed', 'completed_with_errors') or st['done'] == st['total']

    def claim(self, enabled_accounts: Iterable[str]) -> list[Assignment]:
        used = set(self.claimed.values())
        free = [aid for aid in enabled_accounts if aid not in used]
        picked = self.pending()[:len(free)]
        assigned = [Assignment(key, account_id) for key, account_id in zip(picked, free)]
        for assign in assigned:
            self.claimed[assign.file_key] = assign.account_id
        return assigned

    def release(self, key: str, *, completed: bool, blocked: bool = False):
        self.claimed.pop(key, None)
        if completed:
            self.finished.add(key)
            self.blocked.discard(key)
        elif blocked:
            self.blocked.add(key)

    def resume(self, key: str):
        if key in self.claimed:
            raise ValueError('TXT còn đang chạy, không thể khôi phục giữa chừng')
        self.blocked.discard(key)
        self.finished.discard(key)

    def account_for(self, key: str) -> str | None:
        return self.claimed.get(key)
