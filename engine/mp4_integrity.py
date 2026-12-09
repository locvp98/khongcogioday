"""MP4 download integrity and non-overwriting atomic commit.

Validation is independent of the requested duration: even a video prompt with no
specified duration MUST have a complete ISO-BMFF container and a decodable frame.
Do not mistake an HTML error page or a truncated ftyp-only file for an MP4.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

MAX_VIDEO_BYTES = 800 * 1024 * 1024


def inspect_mp4_boxes(path: Path) -> None:
    """Walk every *top-level* ISO-BMFF box without loading media into memory.

    A truncated file is rejected when an advertised atom extends past EOF. A
    moov atom and an mdat atom are mandatory for the downloadable MP4 output.
    FFmpeg verifies actual decodability separately.
    """
    path = Path(path)
    size = path.stat().st_size
    if size < 1024 or size > MAX_VIDEO_BYTES:
        raise ValueError('MP4 rỗng, quá nhỏ hoặc quá giới hạn 800 MB.')
    found = set()
    with path.open('rb') as source:
        position = 0
        box_count = 0
        while position < size:
            if size - position < 8:
                raise ValueError('MP4 có dữ liệu cuối không đủ một atom (file có thể tải thiếu).')
            source.seek(position)
            head = source.read(8)
            box_size = int.from_bytes(head[:4], 'big')
            name = head[4:8]
            header_size = 8
            if box_size == 1:
                if size - position < 16:
                    raise ValueError('MP4 thiếu thông tin độ dài atom mở rộng.')
                box_size = int.from_bytes(source.read(8), 'big')
                header_size = 16
            elif box_size == 0:
                # Size=0 is defined as extending to end of file. If it is an
                # mdat, a short download may be indistinguishable via sizes;
                # the FFmpeg tail-decode below is mandatory as a second check.
                box_size = size - position
            if box_size < header_size or position + box_size > size:
                raise ValueError('MP4 bị cắt giữa atom hoặc kích thước atom sai.')
            if position == 0 and name != b'ftyp':
                raise ValueError('File không mở đầu bằng MP4 ftyp.')
            found.add(name)
            position += box_size
            box_count += 1
            if box_count > 100000:
                raise ValueError('MP4 có quá nhiều atom, cấu trúc bất thường.')
    if b'ftyp' not in found or b'moov' not in found or b'mdat' not in found:
        raise ValueError('MP4 thiếu ftyp/moov/mdat: có thể video vẫn đang tải hoặc bị lỗi.')


def verify_downloaded_mp4(path: Path, *, timeout: int = 30) -> None:
    """Reject incomplete videos *before* exposing an output as completed.

    Decode a frame from the final second via FFmpeg; this tests the tail that
    cannot be proven valid by simply finding an ftyp header. Files that cannot
    be verified are kept out of the completed video directory.
    """
    path = Path(path)
    inspect_mp4_boxes(path)
    from .video_reference import ffmpeg_executable
    ffmpeg = ffmpeg_executable()
    # framehash generates one output line per decoded frame without an image file.
    # A successful process with no decoded frames is not success.
    cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin',
           '-xerror', '-sseof', '-1', '-i', str(path), '-map', '0:v:0',
           '-an', '-sn', '-dn', '-frames:v', '1', '-f', 'framehash', '-']
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('FFmpeg kiểm tra cuối video bị quá hạn; không đánh dấu xong.') from exc
    except OSError as exc:
        raise ValueError('Không chạy được FFmpeg để kiểm tra video.') from exc
    decoded = [line for line in result.stdout.splitlines()
               if line.strip() and not line.lstrip().startswith(b'#')]
    if result.returncode or not decoded:
        reason = result.stderr.decode('utf-8', 'replace')[-220:]
        raise ValueError('Không giải mã được frame cuối MP4; có thể file tải thiếu/hỏng. '
                         + reason)


def assert_fresh_output(output: Path) -> None:
    """Fail closed rather than overwriting even an unverified prior file."""
    if Path(output).exists():
        raise FileExistsError(f'{Path(output).name} đã có trên đĩa. '
                              'Không ghi đè; hãy kiểm tra/gán MP4 đúng cảnh.')


def commit_verified_mp4(temp: Path, output: Path, should_abort=None) -> None:
    """Link a fully verified temporary MP4 into place without replacing a file.

    On normal NTFS/ext4 the hardlink operation is atomic: the final filename
    is invisible until all bytes have passed verification. Windows rename is
    a fallback for drives that disallow hardlinks (rename never overwrites on
    Windows). Existing destination files are always preserved.
    """
    temp, output = Path(temp), Path(output)
    if should_abort:
        should_abort()
    verify_downloaded_mp4(temp)
    # The main asyncio task can be cancelled immediately on Pause even while
    # FFmpeg is running in a thread. Recheck the thread-safe flag *after* FFmpeg
    # exits so the abandoned background task cannot commit an untracked clip.
    if should_abort:
        should_abort()
    assert_fresh_output(output)
    try:
        if should_abort:
            should_abort()
        os.link(temp, output)
    except FileExistsError:
        raise FileExistsError(f'{output.name} đã tồn tại; không tự ghi đè MP4.')
    except OSError:
        if os.name != 'nt':
            raise
        # os.rename on Windows has no REPLACE_EXISTING flag: safe against
        # destination races, unlike os.replace. Use only on same volume.
        assert_fresh_output(output)
        if should_abort:
            should_abort()
        os.rename(temp, output)
