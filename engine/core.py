"""Deterministic media ledger for Muse Batch Studio v2.4.

Order is ALWAYS assigned from the TXT file, not the completion order.
One asyncio event loop is the only writer to this ledger during a run.
"""
from __future__ import annotations

import csv
import time
from contextlib import suppress
import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def parse_prompts(raw: str) -> list[str]:
    raw = raw.lstrip('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    return [part.strip() for part in re.split(r'\n[ \t]*\n(?:[ \t]*\n)*', raw.strip()) if part.strip()]


def load_prompts(path: Path) -> list[str]:
    prompts = parse_prompts(path.read_text(encoding='utf-8-sig'))
    if not prompts:
        raise ValueError('File TXT không có prompt; tách các prompt bằng một dòng trống.')
    return prompts


def hash_prompts(prompts: list[str]) -> str:
    return hashlib.sha256(json.dumps(prompts, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()[:12]


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 256), b''):
            h.update(chunk)
    return h.hexdigest()


def _replace_with_retry(temp_path: Path, destination: Path) -> None:
    """Handle transient Windows sharing violations without corrupting existing files.

    WinError 5/32/33 can happen if the destination is held by antivirus,
    an indexer, a text editor or an external file viewer. The temporary file
    remains on the SAME volume, so os.replace remains atomic on success.
    """
    delays = (0.10, 0.20, 0.35, 0.55, 0.80)
    for delay in (*delays, None):
        try:
            os.replace(temp_path, destination)
            return
        except OSError as exc:
            if (not isinstance(exc, PermissionError)
                    and getattr(exc, 'winerror', None) not in (5, 32, 33)):
                raise
            if delay is None:
                raise
            time.sleep(delay)


def atomic_json_write(path: Path, data: dict[str, Any]) -> None:
    """Write a complete JSON file, then atomically replace with Windows retries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='._muse_', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(Path(tmp), path)
    finally:
        with suppress(OSError):
            Path(tmp).unlink(missing_ok=True)


def read_jobs_snapshot(folder: Path) -> dict[str, Any] | None:
    """Select the newest VALID committed journal, including crash-safe fallback.

    Never reconstruct a fresh empty queue merely because a locked jobs.json
    could not be read. If either file exists but both fail to load, raise.
    """
    candidates = (folder / 'jobs.json', folder / 'jobs.recovery.json')
    seen = False
    valid: list[tuple[int, int, dict[str, Any]]] = []
    errors: list[str] = []
    for path in candidates:
        if not path.exists():
            continue
        seen = True
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or not isinstance(data.get('jobs'), list):
                raise ValueError('File journal không có danh sách jobs')
            valid.append((int(data.get('revision') or 0), path.stat().st_mtime_ns, data))
        except (OSError, ValueError, TypeError) as exc:
            errors.append(f'{path.name}: {exc}')
    if valid:
        return max(valid, key=lambda entry: (entry[0], entry[1]))[2]
    if seen:
        raise OSError('Không đọc được trạng thái chạy; giữ nguyên ảnh và dữ liệu: ' + '; '.join(errors))
    return None


def atomic_csv_write(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='._csv_', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(Path(tmp), path)
    finally:
        with suppress(OSError):
            Path(tmp).unlink(missing_ok=True)


@dataclass
class RunOptions:
    file_path: Path
    output_root: Path
    max_retries: int = 2
    timeout_seconds: int = 900
    pause_seconds: float = 15
    crop_16_9: bool = False
    parallelism: int = 0  # 0 = AUTO: exactly one Chrome/worker per ready account
    direct_folder: bool = False  # folder batch: output_root is image/<prompt-stem>
    media_type: str = "image"  # image (PNG) or video (MP4)
    reference_image: str = ""  # optional starting image / global reference
    chain_last_frame: bool = False  # forces ONE Chrome and serial ordered clips
    reference_root: str = ""  # SOURCE/reference_video/<TXT>/<001.png>
    allow_previous_nonchain: bool = False  # ONLY explicit PAUSE transfer to new account
    allow_independent_after_chain: bool = False
    open_batch_size: int = 4


class JobJournal:
    """Hash-separated output; immutable source index + tracked actual PNG hashes."""

    def __init__(self, opts: RunOptions):
        self.media_type = opts.media_type
        if self.media_type not in ("image", "video"):
            raise ValueError("Loại media không hợp lệ")
        self.extension = ".mp4" if self.media_type == "video" else ".png"
        self.prompts = load_prompts(opts.file_path)
        self.digest = hash_prompts(self.prompts)
        self.folder = (opts.output_root if opts.direct_folder
                       else opts.output_root / (f'{opts.file_path.stem}_{self.digest}' + ('_video' if self.media_type == 'video' else '')))
        self.image_dir = self.folder if opts.direct_folder else self.folder / ("videos" if self.media_type == "video" else "images")
        self.image_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.folder / 'jobs.json'
        self.csv_path = self.folder / 'jobs.csv'
        self.recovery_path = self.folder / 'jobs.recovery.json'
        self.revision = 0
        self.width = max(3, len(str(len(self.prompts))))
        self.status: list[dict[str, Any]] = [self._blank() for _ in self.prompts]
        data = read_jobs_snapshot(self.folder)
        if data is not None:
            self.revision = int(data.get('revision') or 0)
            if (data.get('digest') != self.digest or len(data.get('jobs', [])) != len(self.prompts)
                    or data.get("media_type", "image") != self.media_type):
                raise ValueError('Dữ liệu khôi phục không khớp file TXT; không thể ghép ảnh an toàn.')
            for index, loaded in enumerate(data['jobs']):
                if loaded.get('job_id') != index + 1 or loaded.get('prompt_sha256') != self.prompt_sha(index):
                    raise ValueError(f'Prompt {index+1} khác trạng thái đã lưu, không được tiếp tục.')
                allowed = self._blank()
                self.status[index] = {key: loaded.get(key, default) for key, default in allowed.items()}
        # v1.5 changes minimum filename width from 4 digits to 3 digits.
        # Migrate *confirmed* legacy files using their stored checksum only.
        # Never import an unconfirmed/ambiguous download as a completed job.
        for index, st in enumerate(self.status):
            new_path = self.image_path(index)
            old_path = self.image_dir / f'{index+1:0{max(4,len(str(len(self.prompts))))}d}{self.extension}'
            if (st['state'] == 'done' and old_path != new_path and old_path.is_file()
                    and not new_path.exists() and self._valid_image(old_path)
                    and st.get('image_sha256')
                    and digest_file(old_path) == st['image_sha256']):
                os.replace(old_path, new_path)
        for index, st in enumerate(self.status):
            path = self.image_path(index)
            exists = self._valid_image(path)
            if st['state'] == 'done':
                if not exists or (st.get('image_sha256') and digest_file(path) != st['image_sha256']):
                    st['state'] = 'pending'
                    st['error'] = 'Ảnh thiếu, hỏng hoặc checksum thay đổi; cần tạo lại'
                    st['image_sha256'] = ''
            elif exists:
                # Never silently trust an existing uncommitted image: quarantine it.
                # This can happen if a run crashed between output write and ledger commit.
                quarantine = self.folder / 'can_kiem_tra'
                quarantine.mkdir(exist_ok=True)
                target = quarantine / f'{path.stem}_chua_xac_nhan{self.extension}'
                if target.exists():
                    target = quarantine / f'{path.stem}_{digest_file(path)[:8]}{self.extension}'
                path.replace(target)
                st['state'] = 'pending'
                st['error'] = 'Ảnh cũ chưa được ghi nhận; đã chuyển vào can_kiem_tra'
            elif st['state'] == 'running':
                st['state'] = 'pending'
                st['error'] = 'Tác vụ bị gián đoạn, sẽ tạo lại'
        for old_tmp in self.image_dir.glob(f'*.incomplete{self.extension}'):
            quarantine = self.folder / 'can_kiem_tra'
            quarantine.mkdir(exist_ok=True)
            old_tmp.replace(quarantine / old_tmp.name)
        self.save()

    @staticmethod
    def _blank() -> dict[str, Any]:
        return {'state': 'pending', 'attempts': 0, 'account': '', 'error': '',
                'started_at': '', 'finished_at': '', 'image_sha256': '', 'folder_round': 0,
                'rearmed_for_resume': False, 'chain_mode': False, 'reference_sha256': ''}

    def prompt_sha(self, index: int) -> str:
        return hashlib.sha256(self.prompts[index].encode('utf-8')).hexdigest()

    def image_path(self, index: int) -> Path:
        return self.image_dir / f'{index+1:0{self.width}d}{self.extension}'

    @staticmethod
    def _valid_image(path: Path) -> bool:
        if not path.is_file() or path.stat().st_size < 100:
            return False
        if path.suffix.lower() == '.mp4':
            # ISO Base Media File Format starts with an ftyp box; the size field
            # comes before that marker. This rejects HTML/error pages saved as MP4.
            try:
                if path.stat().st_size < 1024:
                    return False
                with path.open('rb') as f:
                    head = f.read(32)
                return len(head) >= 16 and head[4:8] == b'ftyp' and 8 <= int.from_bytes(head[:4], 'big') <= 1024
            except OSError:
                return False
        try:
            from PIL import Image
            with Image.open(path) as img:
                img.verify()
            return True
        except Exception:
            return False

    def mark(self, index: int, state: str, *, account: str = '', error: str = '', increment: bool = False, folder_round: int | None = None) -> None:
        if state not in {'pending', 'running', 'done', 'failed'}:
            raise ValueError('Trạng thái không hỗ trợ: ' + state)
        record = self.status[index]
        record.update(state=state, error=str(error)[:1500])
        if folder_round is not None:
            if folder_round not in (1, 2):
                raise ValueError('Vòng Folder Batch phải là 1 hoặc 2.')
            record['folder_round'] = max(int(record.get('folder_round') or 0), folder_round)
        if account:
            record['account'] = account
        if increment:
            record['attempts'] += 1
            record['started_at'] = datetime.now(timezone.utc).isoformat()
        if state == 'done':
            img = self.image_path(index)
            if not self._valid_image(img):
                raise ValueError(f'Ảnh {index+1} không hợp lệ; từ chối đánh dấu done.')
            record['image_sha256'] = digest_file(img)
            record['finished_at'] = datetime.now(timezone.utc).isoformat()
        self.save()

    def approve_image(self, index: int, candidate: Path, *, crop_16_9: bool = False) -> Path:
        """Attach an image to the exact prompt ONLY after explicit user review.

        Never automatically assign an ambiguous browser result. The candidate can
        come from can_kiem_tra or a manually downloaded Muse image.
        """
        if self.media_type != 'image':
            raise ValueError('Duyệt thủ công ảnh PNG không áp dụng cho video MP4.')
        from PIL import Image, ImageOps
        if not 0 <= index < len(self.prompts):
            raise IndexError('Mã prompt không hợp lệ.')
        if self.status[index]['state'] == 'done':
            raise ValueError('Prompt này đã có ảnh hoàn thành. Không ghi đè.')
        candidate = Path(candidate)
        if not self._valid_image(candidate):
            raise ValueError('Ảnh chọn không hợp lệ hoặc hỏng.')
        path = self.image_path(index)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.stem + '.manual_incomplete.png')
        try:
            with Image.open(candidate) as src:
                src.load()
                im = ImageOps.exif_transpose(src)
                if crop_16_9:
                    w,h=im.size
                    if w/h > 16/9:
                        x=int(round(h*16/9)); start=(w-x)//2
                        im=im.crop((start,0,start+x,h))
                    elif w/h < 16/9:
                        y=int(round(w*9/16)); start=(h-y)//2
                        im=im.crop((0,start,w,start+y))
                if im.mode not in ('RGBA','RGB'):
                    im = im.convert('RGBA' if 'A' in im.getbands() else 'RGB')
                im.save(temporary, 'PNG')
            new_hash = digest_file(temporary)
            for j, job in enumerate(self.status):
                if j != index and job['state'] == 'done' and job.get('image_sha256') == new_hash:
                    raise ValueError(f'Ảnh này đã được dùng cho prompt #{j+1:03d}; tránh gán trùng.')
            os.replace(temporary, path)
            self.mark(index,'done',account=self.status[index].get('account') or 'manual_review')
            return path
        finally:
            if temporary.exists():
                temporary.unlink()

    def approve_video(self, index: int, candidate: Path, *, chain_enabled: bool = False,
                      chain_reference: Path | None = None) -> Path:
        """Attach an MP4 *after explicit user confirmation* for this job.

        Never overwrite an existing completed file. The original user-downloaded
        MP4 is left intact, and a verified copy is stored under the job ID.
        """
        if self.media_type != 'video':
            raise ValueError('Gán MP4 chỉ áp dụng cho lượt VIDEO.')
        if not 0 <= index < len(self.prompts):
            raise IndexError('Mã prompt không hợp lệ.')
        if self.status[index]['state'] == 'done':
            raise ValueError('Video prompt này đã hoàn thành; không tự ghi đè.')
        candidate = Path(candidate)
        if not self._valid_image(candidate) or candidate.suffix.lower() != '.mp4':
            raise ValueError('File chọn không phải MP4 hợp lệ.')
        from .mp4_integrity import verify_downloaded_mp4, assert_fresh_output, commit_verified_mp4
        verify_downloaded_mp4(candidate)
        src_digest = digest_file(candidate)
        for j, job in enumerate(self.status):
            if j != index and job['state'] == 'done' and job.get('image_sha256') == src_digest:
                raise ValueError(f'Video đã được gán cho prompt #{j+1:03d}; không gán trùng.')
        output = self.image_path(index)
        output.parent.mkdir(parents=True, exist_ok=True)
        assert_fresh_output(output)
        temp = output.with_name(output.stem + '.manual_incomplete.mp4')
        import shutil
        try:
            shutil.copyfile(candidate, temp)
            if digest_file(temp) != src_digest:
                raise ValueError('Bản sao MP4 bị thay đổi trong lúc sao chép.')
            commit_verified_mp4(temp, output)
            # A manually confirmed video must meet the SAME duration rules as
            # an automatically downloaded clip before it can be a chain source.
            # Never alter the original file selected by the user.
            try:
                from .video_duration import ensure_video_duration
                ensure_video_duration(output, self.prompts[index])
            except Exception:
                if output.exists():
                    review = self.folder / 'can_kiem_tra'
                    review.mkdir(parents=True, exist_ok=True)
                    target = review / f'{output.stem}_manual_duration_unverified_{src_digest[:10]}.mp4'
                    os.replace(output, target)
                raise
            if chain_enabled:
                self.status[index]['chain_mode'] = True
                self.status[index]['reference_sha256'] = (digest_file(Path(chain_reference)) if chain_reference else '')
            self.mark(index, 'done', account=self.status[index].get('account') or 'manual_review')
            return output
        finally:
            temp.unlink(missing_ok=True)

    def save(self) -> None:
        rows = []
        for i, (prompt, st) in enumerate(zip(self.prompts, self.status)):
            rows.append({'job_id': i+1, 'prompt_sha256': self.prompt_sha(i),
                         'prompt': prompt, 'output_file': str(self.image_path(i)), **st})
        new_revision = self.revision + 1
        snapshot = {'version': 2, 'revision': new_revision,
                    'digest': self.digest, 'media_type': self.media_type, 'jobs': rows}

        # Durable recovery FIRST. Windows may deny replacement of jobs.json
        # while it is open in another process. A verified alternative snapshot
        # means the run can proceed WITHOUT losing job-to-PNG associations.
        atomic_json_write(self.recovery_path, snapshot)
        self.revision = new_revision
        try:
            atomic_json_write(self.state_path, snapshot)
        except OSError as exc:
            if not isinstance(exc, PermissionError) and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            # Recovery JSON is authoritative until the lock goes away.
        else:
            with suppress(OSError):
                self.recovery_path.unlink(missing_ok=True)

        # CSV is a human-readable export. Its failure must not interrupt the
        # safely committed JSON journal. Keep a fallback CSV if it is locked.
        try:
            atomic_csv_write(self.csv_path, rows)
        except OSError as exc:
            if not isinstance(exc, PermissionError) and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            atomic_csv_write(self.folder / 'jobs.recovery.csv', rows)
        else:
            with suppress(OSError):
                (self.folder / 'jobs.recovery.csv').unlink(missing_ok=True)

    def progress(self) -> tuple[int, int]:
        return sum(s['state'] == 'done' for s in self.status), len(self.status)

    def pending_indices(self) -> list[int]:
        return [i for i, st in enumerate(self.status) if st['state'] != 'done']
