"""Verify the generated MP4 duration before using its last frame for chaining.

This is a local safety net when Muse renders a first draft and subsequently
claims to trim it. A too-long clip may be trimmed locally without altering the
already saved source until the new MP4 is complete and validated. A too-short
clip is rejected: we cannot invent missing footage.
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import subprocess
from pathlib import Path

from .core import JobJournal
from .video_reference import ffmpeg_executable


_DURATION_PATTERNS = (
    r'\b(?:clip|video|scene)\s+duration\s*(?:of|is|:|=)?\s*(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s)\b',
    r'\bduration\s*(?:of|is|:|=)?\s*(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s)\b',
    r'\b(?:trim|trimmed|cut|shortened)\s*(?:the (?:video|clip) )?(?:to|down to)\s*(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s)\b',
    r'(?:thời lượng|độ dài)\s*(?:video|clip)?\s*(?:là|:|=)?\s*(\d+(?:\.\d+)?)\s*giây',
    r'(?:長さ|動画の長さ|再生時間)\s*(?:は|:|：)?\s*(\d+(?:\.\d+)?)\s*秒',
)


def requested_duration(prompt: str) -> float | None:
    """An *exact* requested duration, not merely the maximum allowed."""
    for pattern in _DURATION_PATTERNS:
        match = re.search(pattern, prompt, flags=re.IGNORECASE)
        if match:
            seconds = float(match.group(1))
            if .2 <= seconds <= 1200:
                return seconds
    return None


def mp4_duration(path: Path, timeout: int = 15) -> float:
    """Use the bundled FFmpeg to probe duration without optional ffprobe."""
    path = Path(path)
    if not JobJournal._valid_image(path):
        raise ValueError(f'File video chưa hoàn chỉnh: {path.name}')
    args = [ffmpeg_executable(), '-hide_banner', '-nostdin', '-i', str(path)]
    try:
        proc = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'FFmpeg mất hơn {timeout}s để đọc thời lượng video.') from exc
    meta = proc.stderr.decode('utf-8', errors='replace')
    found = re.search(r'Duration:\s*(\d{1,3}):(\d{2}):(\d{2}(?:\.\d+)?)', meta)
    if not found:
        raise RuntimeError('Không đọc được thời lượng MP4; không dùng video làm frame nối cảnh.')
    duration = int(found.group(1))*3600 + int(found.group(2))*60 + float(found.group(3))
    if duration <= 0:
        raise ValueError('MP4 có thời lượng không hợp lệ.')
    return duration


def ensure_video_duration(path: Path, prompt: str, *, tolerance: float = .20) -> dict:
    """Trim a video that is too long; refuse an undersized one.

    Atomic replace prevents damaged/unfinished transcodes from destroying an
    already downloaded source. Never renumber the output file.
    """
    path = Path(path)
    wanted = requested_duration(prompt)
    if wanted is None:
        return {'requested': None, 'action': 'not_specified'}
    measured = mp4_duration(path)
    audit = path.parent / '_duration_checks' / f'{path.stem}.json'
    audit.parent.mkdir(parents=True, exist_ok=True)
    report = {'file': path.name, 'requested_seconds': wanted,
              'downloaded_seconds': measured, 'action': 'unchanged'}
    try:
        if measured < wanted-tolerance:
            report['action'] = 'too_short'
            # Save the short draft for inspection, but free the numbered path
            # so retry can download a replacement without an overwrite hazard.
            review = path.parent / 'can_kiem_tra'
            review.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with path.open('rb') as source:
                for chunk in iter(lambda: source.read(1024*1024), b''):
                    digest.update(chunk)
            suffix = digest.hexdigest()[:10]
            moved = review / f'{path.stem}_video_ngan_{suffix}.mp4'
            os.replace(path, moved)
            report['quarantined_file'] = str(moved)
            raise ValueError(f'Video chỉ dài {measured:.2f}s, nhưng prompt yêu cầu {wanted:.2f}s. '
                             'Bản video ngắn đã được giữ trong can_kiem_tra; không dùng để nối cảnh.')
        if measured > wanted+tolerance:
            temp = path.with_name(path.stem + '.trim_in_progress.mp4')
            try:
                temp.unlink(missing_ok=True)
                args = [ffmpeg_executable(), '-hide_banner', '-loglevel', 'error', '-nostdin',
                        '-y', '-i', str(path), '-t', f'{wanted:.5f}', '-map', '0:v:0',
                        '-map', '0:a?', '-c:v', 'libx264', '-preset', 'veryfast',
                        '-crf', '19', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                        '-movflags', '+faststart', str(temp)]
                proc = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL,
                                      timeout=max(60, min(600, int(wanted*5+30))))
                if proc.returncode or not JobJournal._valid_image(temp):
                    raise RuntimeError('FFmpeg không thể cắt MP4: ' +
                                       proc.stderr.decode('utf-8', 'replace')[-240:])
                actual = mp4_duration(temp)
                if abs(actual-wanted) > tolerance:
                    raise RuntimeError(f'Cắt xong {actual:.2f}s, không đúng {wanted:.2f}s.')
                os.replace(temp, path)
                report['action'] = 'trimmed_locally'
                report['saved_seconds'] = actual
            finally:
                temp.unlink(missing_ok=True)
        else:
            report['saved_seconds'] = measured
        return report
    except Exception as exc:
        report['error'] = str(exc)
        raise
    finally:
        # Diagnostics are best-effort only: a locked log must not corrupt MP4.
        try:
            audit.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError:
            pass
