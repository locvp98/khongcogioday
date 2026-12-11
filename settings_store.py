"""One shared setting store for all video tabs, fully isolated from old app."""
from __future__ import annotations
import json
import os
import re
import sys
from pathlib import Path


def _local_base() -> Path | None:
    base = os.environ.get('LOCALAPPDATA')
    if base:
        return Path(base).expanduser()
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support'
    return None

APP_NAME = 'MuseVideoParallelStudio'
RUNTIME_NAME = 'MuseMediaSharedRuntime'


def app_data_root() -> Path:
    base = _local_base()
    if base:
        return base / APP_NAME
    return Path.home() / '.local' / 'share' / APP_NAME


def runtime_root() -> Path:
    base = _local_base()
    if base:
        return base / RUNTIME_NAME
    return Path.home() / '.local' / 'share' / RUNTIME_NAME


DEFAULTS = {
    'url': 'https://muse.ai/',
    'source_root': str(Path.home() / 'MuseVideoParallelProjects' / 'Batch_01'),
    # Legacy compatibility field. Chaining is now controlled per tab and
    # each newly discovered tab defaults to enabled.
    'chain_last_frame': True,
    'first_reference': '',
    'video_timeout': 600,
    'pause_seconds': 15,
    'default_max_accounts': 10,
    'default_open_batch_size': 20,
    'selectors': {
        'prompt': 'textarea[aria-label="Message"]',
        'generate': 'button[aria-label="Send"]',
        'new_chat': '',  # Optional: picked once from your actual Muse UI for RESET
        'image': 'button > img',
    },
    'accounts': [{'id': 'acc_01', 'label': 'Muse 1', 'enabled': True}],
}


def get_settings(root: Path | None = None) -> dict:
    location = (root or app_data_root()) / 'settings.json'
    data = {}
    if location.exists():
        data = json.loads(location.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('settings.json phải là object')
    result = {**DEFAULTS, **data}
    result['selectors'] = {**DEFAULTS['selectors'], **(data.get('selectors') or {})}
    if not isinstance(result['accounts'], list):
        raise ValueError('Danh sách tài khoản không hợp lệ')
    return result


def save_settings(config: dict, root: Path | None = None):
    location = (root or app_data_root()) / 'settings.json'
    location.parent.mkdir(parents=True, exist_ok=True)
    temp = location.with_suffix('.tmp')
    temp.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding='utf-8')
    os.replace(temp, location)


def batch_profile(account_id: str) -> Path:
    if not isinstance(account_id, str) or not re.fullmatch(r'acc_[0-9]{2,6}', account_id):
        raise ValueError('ID tài khoản MuseBatchStudio không hợp lệ.')
    return (_local_base() or Path.home()) / 'MuseBatchStudio' / 'profiles' / account_id


def import_batch_accounts(config: dict, root: Path) -> list[dict]:
    source = batch_profile('acc_01').parent.parent / 'settings.json'
    if not source.is_file():
        raise ValueError('Không tìm thấy settings.json của MuseBatchStudio.')
    data = json.loads(source.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or not isinstance(data.get('accounts'), list):
        raise ValueError('Danh sách tài khoản MuseBatchStudio không hợp lệ.')
    current = config['accounts']
    imported = {a.get('batch_account_id') for a in current}
    reserved = [a['id'] for a in current]
    profile_root = root / 'profiles'
    if profile_root.is_dir():
        reserved.extend(p.name for p in profile_root.iterdir())
    number = 1 + max((int(a[4:]) for a in reserved
                      if re.fullmatch(r'acc_[0-9]{2,}', a)), default=0)
    added = []
    for account in data['accounts']:
        if not isinstance(account, dict) or account.get('enabled', True) is not True:
            continue
        source_id = account.get('id')
        if source_id in imported or not batch_profile(source_id).is_dir():
            continue
        added.append({'id': f'acc_{number:02d}',
                      'label': f'Muse {number} · {account.get("label") or source_id}',
                      'enabled': True, 'batch_account_id': source_id})
        imported.add(source_id)
        number += 1
    if added:
        updated = [*current, *added]
        save_settings({**config, 'accounts': updated}, root)
        config['accounts'] = updated
    return added


def next_account(accounts: list[dict]) -> dict:
    used = {a['id'] for a in accounts}
    i = 1
    while True:
        aid = f'acc_{i:02d}'
        if aid not in used:
            return {'id': aid, 'label': f'Muse {i}', 'enabled': True}
        i += 1


def validate_account(a: dict):
    if not re.fullmatch(r'acc_\d{2,}', a.get('id', '')):
        raise ValueError('ID tài khoản không hợp lệ')
