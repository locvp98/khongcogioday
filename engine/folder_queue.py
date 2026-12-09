"""Deterministic, non-destructive folder queue.

SOURCE/promt/*.txt -> SOURCE/image/<stem>/001.png ...
Only complete files are advanced; discovery is repeated at each file boundary.
"""
from __future__ import annotations

import csv
import json
import re
from functools import lru_cache
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

from .core import JobJournal, RunOptions, hash_prompts, load_prompts, atomic_json_write, read_jobs_snapshot


@dataclass(frozen=True)
class BatchItem:
    name: str
    source: Path
    output: Path
    total: int
    digest: str
    media_type: str = "image"


def prepare_source_folders(root: Path, media_type: str = "image") -> tuple[Path, Path]:
    """Create SOURCE/promt and SOURCE/image on selection, without erasing user data.

    The selected SOURCE must exist.  Do not create an empty TXT file because the
    user has not provided any prompt contents yet.
    """
    value = str(root).strip()
    if not value:
        raise ValueError('Hãy chọn thư mục nguồn trước.')
    source = Path(value).expanduser().resolve()
    if not source.is_dir():
        raise ValueError(f'Thư mục nguồn không tồn tại: {source}')
    if media_type not in ('image', 'video'):
        raise ValueError('Chế độ không hợp lệ.')
    prompt_dir = source / ('promt_video' if media_type == 'video' else 'promt')
    image_dir = source / ('video' if media_type == 'video' else 'image')
    for folder in (prompt_dir, image_dir):
        if folder.exists() and not folder.is_dir():
            raise ValueError(f'Đường dẫn đã là một tệp, không thể tạo thư mục: {folder}')
    prompt_dir.mkdir(exist_ok=True)
    image_dir.mkdir(exist_ok=True)
    if media_type == 'video':
        (source / 'reference_video').mkdir(exist_ok=True)
    return prompt_dir, image_dir


def discover(root: Path, media_type: str = "image") -> list[BatchItem]:
    prompt_dir, image_dir = prepare_source_folders(root, media_type)
    root = prompt_dir.parent
    files = [f for f in prompt_dir.iterdir() if f.is_file() and f.suffix.lower() == '.txt'
             and not f.name.startswith(('~', '.'))]
    seen: set[str] = set()
    for p in files:
        if p.stem.casefold() in seen:
            raise ValueError('Trùng tên file TXT khác chữ hoa/thường; không thể tạo thư mục ảnh an toàn: '+p.name)
        seen.add(p.stem.casefold())
    files.sort(key=lambda p: (p.name.casefold(), p.name))
    result = []
    for p in files:
        prompts = load_prompts(p)
        result.append(BatchItem(p.stem, p, image_dir / p.stem,
                                len(prompts), hash_prompts(prompts), media_type))
    return result


def journal_for(item: BatchItem, **settings) -> JobJournal:
    return JobJournal(RunOptions(file_path=item.source, output_root=item.output,
                                 direct_folder=True, media_type=item.media_type, **settings))


def _metadata_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


@lru_cache(maxsize=512)
def _status_for_cached(item: BatchItem, signatures: tuple) -> dict:
    """Parse a queue journal only when its small metadata signature changes."""
    state_file = item.output / 'jobs.json'
    recovery_file = item.output / 'jobs.recovery.json'
    result = {'media_type': item.media_type, 'name': item.name, 'total': item.total, 'done': 0, 'running': 0,
              'pending': item.total, 'failed': 0, 'source': str(item.source),
              'output': str(item.output), 'digest': item.digest}
    if not state_file.exists() and not recovery_file.exists():
        return result
    try:
        content = read_jobs_snapshot(item.output)
        if (content.get('digest') != item.digest or len(content.get('jobs', [])) != item.total
                or content.get('media_type', 'image') != item.media_type):
            result['conflict'] = 'File TXT đã thay đổi so với jobs.json. Cần xử lý riêng, không ghi đè ảnh cũ.'
            return result
        jobs = content['jobs']
        for state in ('done', 'running', 'pending', 'failed'):
            result[state] = sum(j.get('state') == state for j in jobs)
        result['retried'] = sum(int(j.get('folder_round') or 0) >= 2 for j in jobs)
        summary_file = item.output / 'batch_result.json'
        if summary_file.is_file():
            summary = json.loads(summary_file.read_text(encoding='utf-8'))
            if summary.get('digest') == item.digest and summary.get('status') in ('completed', 'completed_with_errors'):
                result['batch_status'] = summary['status']
                result['retry_total'] = summary.get('retry_total', 0)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result['conflict'] = f'Không đọc được jobs.json: {exc}'
    return result


def status_for(item: BatchItem) -> dict:
    """Read cached queue stats without reparsing unchanged JSON on every UI poll."""
    paths = (item.output / 'jobs.json', item.output / 'jobs.recovery.json',
             item.output / 'batch_result.json')
    signatures = tuple(_metadata_signature(path) for path in paths)
    # Callers may annotate the status, so return a copy rather than exposing
    # the shared cached dictionary.
    return dict(_status_for_cached(item, signatures))


def is_complete(item: BatchItem) -> bool:
    st = status_for(item)
    return st.get('done') == item.total and not st.get('conflict')


def round_indices(journal: JobJournal, round_number: int) -> list[int]:
    """Stable IDs: first pass only untouched jobs; second pass only first-pass failures.

    The durable folder_round flag prevents additional attempts after an app restart.
    Older journals without this field use attempts as a conservative legacy budget.
    """
    if round_number not in (1, 2):
        raise ValueError('Folder Batch chỉ có hai vòng.')
    result = []
    for i, job in enumerate(journal.status):
        if job['state'] == 'done':
            continue
        recorded = int(job.get('folder_round') or 0)
        if not recorded and not job.get('rearmed_for_resume', False) and int(job.get('attempts') or 0):
            recorded = min(2, int(job['attempts']))
        if recorded == round_number - 1:
            result.append(i)
    return result



def rearm_unfinished_for_manual_resume(journal: JobJournal) -> int:
    """Explicit user action only: open unfinished jobs for one fresh two-pass batch.

    Completed, checksummed PNG/MP4 files are NEVER touched. The historical
    attempts counter is preserved. A resume flag distinguishes an intentional
    fresh pass (folder_round=0) from a legacy journal with missing round data.
    """
    unfinished = [j for j in journal.status if j['state'] != 'done']
    if not unfinished:
        return 0
    for job in unfinished:
        job['state'] = 'pending'
        job['folder_round'] = 0
        job['rearmed_for_resume'] = True
        job['error'] = 'Đã yêu cầu TIẾP TỤC; chờ tạo lại ảnh/video còn thiếu'
        job['account'] = ''
    # Mark previous terminal summary as resuming, so scan/UI do not report
    # a stale terminal state while the user-requested continuation is running.
    summary = journal.folder / 'batch_result.json'
    if summary.is_file():
        try:
            old = json.loads(summary.read_text(encoding='utf-8'))
            if old.get('digest') == journal.digest:
                old['status'] = 'resuming'
                old['resumed_at'] = datetime.now(timezone.utc).isoformat()
                atomic_json_write(summary, old)
        except (OSError, ValueError, TypeError):
            # jobs.json remains authoritative; do not discard existing images.
            pass
    journal.save()
    return len(unfinished)

def write_batch_result(journal: JobJournal, retry_total: int) -> dict:
    """Durable completion-with-errors and exact original job numbering."""
    failures = []
    for i, job in enumerate(journal.status):
        if job['state'] != 'done':
            failures.append({'job_id': i+1, 'prompt': journal.prompts[i],
                             'account': job['account'], 'attempts': job['attempts'],
                             'error': job['error'] or 'Chưa có ảnh đã được xác nhận',
                             'folder_round': job.get('folder_round', 0),
                             'output_file': str(journal.image_path(i))})
    result = {'version': 1, 'digest': journal.digest, 'total': len(journal.prompts),
              'done': len(journal.prompts)-len(failures), 'failed': len(failures),
              'retry_total': retry_total,
              'status': 'completed_with_errors' if failures else 'completed',
              'finished_at': datetime.now(timezone.utc).isoformat()}
    atomic_json_write(journal.folder / 'batch_result.json', result)
    # Fixed error list can be loaded without opening all PNG thumbnails.
    atomic_json_write(journal.folder / '_failed.json',
                      {'digest': journal.digest, 'failures': failures})
    csv_path = journal.folder / '_failed.csv'
    with csv_path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=('job_id', 'prompt', 'account',
                 'attempts', 'error', 'folder_round', 'output_file'))
        writer.writeheader()
        writer.writerows(failures)
    return result
