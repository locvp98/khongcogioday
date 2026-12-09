"""Image-to-video references and last-decoded-frame extraction.

All derived frames belong to an explicitly verified MP4 job; never use a
thumbnail from a browser or a partially downloaded clip as continuity input.
"""
from __future__ import annotations

import os
import json
import time
import shutil
import subprocess
from pathlib import Path

from PIL import Image
from .core import JobJournal, digest_file


SUPPORTED_IMAGES = {'.jpg', '.jpeg', '.png', '.webp'}


def validate_reference_image(value: str | Path) -> Path:
    image = Path(value).expanduser().resolve()
    if not image.is_file() or image.suffix.lower() not in SUPPORTED_IMAGES:
        raise ValueError(f'Ảnh tham chiếu không tồn tại hoặc không hỗ trợ: {image}')
    if image.stat().st_size > 18 * 1024 * 1024:
        raise ValueError('Ảnh tham chiếu lớn hơn 18MB; hãy giảm kích thước trước khi gửi Muse.')
    with Image.open(image) as im:
        im.verify()
    return image


def reference_for_job(source_root: Path, name: str, index: int, global_image: str = '', width: int = 3) -> Path | None:
    """Per-job frame has priority over global image, no guessing by file order."""
    folder = source_root / 'reference_video' / name
    for suffix in ('.png', '.jpg', '.jpeg', '.webp'):
        candidate = folder / f'{index + 1:0{width}d}{suffix}'
        if candidate.is_file():
            return validate_reference_image(candidate)
    return validate_reference_image(global_image) if global_image else None


def ffmpeg_executable() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError, OSError):
        exe = shutil.which('ffmpeg')
        if not exe:
            raise RuntimeError('Chế độ nối cảnh cần FFmpeg. Chạy cai_dat (.bat/.command) để cài imageio-ffmpeg.')
        return exe


def extract_last_frame(video: Path, destination: Path, *, force: bool = False) -> Path:
    """Quickly and safely extract the actual final decodable video frame.

    Start with a short tail decode + reverse filter: FFmpeg only *encodes one*
    image instead of re-encoding every frame. If the MP4 has unusual seeking,
    try wider windows and finally a bounded streaming fallback. A failed
    extraction NEVER touches the verified MP4 or writes a fake reference.
    """
    video = Path(video).resolve()
    if not JobJournal._valid_image(video):
        raise ValueError(f'MP4 chưa hợp lệ hoặc chưa tải xong: {video.name}')
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not force and destination.is_file() and destination.stat().st_mtime_ns >= video.stat().st_mtime_ns:
        try:
            validate_reference_image(destination)
            return destination
        except Exception:
            pass
    ffmpeg = ffmpeg_executable()
    temp = destination.with_name(destination.stem + '.extracting.png')
    diagnostics = destination.with_name(destination.stem + '_frame_error.json')
    tries = (
        ('cuối 2 giây (nhanh)', ['-sseof', '-2'], ['-vf', 'reverse', '-frames:v', '1'], 12),
        ('cuối 5 giây', ['-sseof', '-5'], ['-vf', 'reverse', '-frames:v', '1'], 20),
        ('video rất ngắn', ['-sseof', '-0.3'], ['-vf', 'reverse', '-frames:v', '1'], 12),
        ('đọc toàn bộ, dự phòng', [], ['-fps_mode', 'passthrough', '-update', '1'], 45),
    )
    failures = []
    for label, seek_args, filter_args, timeout in tries:
        temp.unlink(missing_ok=True)
        cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y'] + seek_args + [
            '-i', str(video), '-map', '0:v:0', '-an', '-sn', '-dn'] + filter_args + [
            '-f', 'image2', '-update', '1', str(temp)]
        started = time.monotonic()
        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            failures.append({'method': label, 'error': f'Quá thời hạn {timeout}s'})
            continue
        except (OSError, ValueError) as exc:
            failures.append({'method': label, 'error': f'{type(exc).__name__}: {exc}'[:300]})
            continue
        error = proc.stderr.decode('utf-8', 'replace')[-330:]
        if proc.returncode != 0 or not temp.is_file() or temp.stat().st_size < 100:
            failures.append({'method': label, 'error': (error or
                             f'Không có frame đầu ra (mã FFmpeg {proc.returncode})')})
            continue
        try:
            with Image.open(temp) as im:
                im.verify()
            os.replace(temp, destination)
            # Diagnostic file from a previous failure can be discarded now.
            diagnostics.unlink(missing_ok=True)
            return destination
        except (OSError, ValueError, SyntaxError) as exc:
            failures.append({'method': label, 'error': f'PNG không hợp lệ: {exc}'[:300]})
    temp.unlink(missing_ok=True)
    try:
        diagnostics.write_text(json.dumps({
            'video_name': video.name, 'frame_name': destination.name,
            'video_size_bytes': video.stat().st_size, 'failure_count': len(failures),
            'methods': failures,
            'help': 'MP4 giữ nguyên. Kiểm tra file bằng trình phát; nếu vẫn lỗi, gửi _frame_error.json (không chứa cookie).'
        }, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError:
        pass
    brief = '; '.join(f"{f['method']}: {f['error']}" for f in failures)
    raise RuntimeError('FFmpeg không trích được frame cuối từ ' + video.name +
                       '. Chi tiết tại _frames/' + diagnostics.name + '. ' + brief[-360:])


def frame_provenance_path(frame: Path) -> Path:
    return frame.with_name(frame.stem + '.provenance.json')


def persist_frame_provenance(frame: Path, mp4: Path, video_sha256: str | None = None) -> None:
    """Tie an extracted frame to the exact verified MP4 bytes.

    A frame without matching provenance is never silently trusted on RESET.
    """
    validate_reference_image(frame)
    mp4 = Path(mp4)
    if not JobJournal._valid_image(mp4):
        raise ValueError('MP4 nguồn không hợp lệ')
    meta = {
        'video_name': mp4.name,
        'video_sha256': video_sha256 or digest_file(mp4),
        'frame_name': frame.name,
        'frame_sha256': digest_file(frame),
    }
    target = frame_provenance_path(frame)
    temp = target.with_name(target.name + '.tmp')
    temp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, target)


def confirmed_frame_for_video(frame: Path, mp4: Path, expected_video_sha256: str) -> bool:
    """A same-name PNG alone is NOT evidence that it belongs to this MP4."""
    sidecar = frame_provenance_path(frame)
    if not frame.is_file() or not sidecar.is_file():
        return False
    try:
        meta = json.loads(sidecar.read_text(encoding='utf-8'))
        return (meta.get('video_name') == mp4.name and
                meta.get('video_sha256') == expected_video_sha256 and
                meta.get('frame_name') == frame.name and
                meta.get('frame_sha256') == digest_file(frame) and
                validate_reference_image(frame) == frame.resolve())
    except (OSError, ValueError, TypeError):
        return False


def ensure_previous_frame(journal: JobJournal, next_index: int, *,
                          allow_previous_nonchain: bool = False) -> tuple[Path, bool]:
    """Prepare the reference for an unfinished scene WITHOUT recreating saved clips.

    Returns (reference_image_path, regenerated). For the first prompt there is no
    preceding video, so callers must handle their optional initial image instead.
    A stale/corrupt frame is reconstructed from the exact previous, verified MP4.
    """
    if not 0 < next_index < len(journal.prompts):
        raise ValueError('Không có video trước phù hợp để lấy frame nối cảnh.')
    previous = next_index - 1
    record = journal.status[previous]
    if record['state'] != 'done' or (not record.get('chain_mode') and not allow_previous_nonchain):
        raise ValueError(f'Video #{previous+1:03d} chưa được xác nhận ở chế độ NỐI CẢNH.')
    mp4 = journal.image_path(previous)
    if not JobJournal._valid_image(mp4):
        raise RuntimeError(f'Video trước đó bị thiếu/hỏng: {mp4.name}. Không thể nối cảnh.')
    # JobJournal validates the stored SHA256 on load, and the check here also
    # prevents reusing an MP4 replaced after the journal was opened.
    expected_hash = record.get('image_sha256')
    if expected_hash and digest_file(mp4) != expected_hash:
        raise RuntimeError(f'Video {mp4.name} thay đổi sau khi lưu; dừng để tránh ghép sai cảnh.')
    frame = journal.folder / '_frames' / f'{previous+1:0{journal.width}d}_last.png'
    video_hash = expected_hash or digest_file(mp4)
    if confirmed_frame_for_video(frame, mp4, video_hash):
        return frame, False
    # Unverified legacy/corrupt sidecar: force a fresh extraction from the
    # correct MP4.  extract_last_frame writes to a temp PNG before replacing
    # the destination; failed extraction leaves the saved MP4 untouched.
    result = extract_last_frame(mp4, frame, force=True)
    persist_frame_provenance(result, mp4, video_hash)
    return result, True


def mark_chain_provenance(journal: JobJournal, idx: int, source_image: Path | None) -> None:
    """Persist provenance only after the referenced MP4 has been saved."""
    journal.status[idx]['chain_mode'] = True
    journal.status[idx]['reference_sha256'] = digest_file(source_image) if source_image else ''
    journal.save()


def assert_chain_compatible(journal: JobJournal, *, allow_previous_nonchain: bool = False) -> None:
    """Preserve normal chain validation; explicit PAUSE transfer may start from
    a verified MP4 saved before chain mode was enabled. Do not cross gaps."""
    seen_gap = False
    for idx, st in enumerate(journal.status):
        if st['state'] == 'done':
            if not st.get('chain_mode') and not allow_previous_nonchain:
                raise ValueError(f'Video #{idx+1:03d} đã tạo ở chế độ thường. '
                                 'Không thể tự coi đó là chuỗi nối cảnh; hãy dùng một thư mục TXT mới.')
            if seen_gap:
                raise ValueError('Có video đã hoàn thành phía sau một prompt còn thiếu. '
                                 'Không thể nối chuỗi an toàn nếu không sắp xếp lại thủ công.')
        else:
            seen_gap = True
