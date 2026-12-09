"""Persistent local copy for downloads initiated manually in Playwright Chrome.

Playwright assigns temporary GUID filenames to accepted downloads and deletes
those artifacts when the browser context closes. Always call download.save_as()
to store an independent, user-accessible copy.
"""
from __future__ import annotations
import ntpath
import os
import asyncio
import re
import uuid
from pathlib import Path


def safe_filename(original: str) -> str:
    name = ntpath.basename(str(original or ''))
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', '_', name).strip(' .')[:160]
    if not name or name.upper().split('.')[0] in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        name = 'muse_download'
    return name


def guess_extension(header: bytes) -> str:
    if header.startswith(b'\x89PNG\r\n\x1a\n'): return '.png'
    if header[:3] == b'\xff\xd8\xff': return '.jpg'
    if header.startswith(b'GIF8'): return '.gif'
    if header.startswith(b'RIFF') and header[8:12] == b'WEBP': return '.webp'
    if len(header) >= 12 and header[4:8] == b'ftyp': return '.mp4'
    return ''


async def save_manual_download(download, folder: Path) -> Path:
    """Wait for the browser download, verify bytes and save outside its temp folder.

    Does not guess which prompt the user clicked on; use original suggested name
    and a collision-proof suffix, never overwrite other downloads.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / f'.in_progress_{uuid.uuid4().hex}.part'
    try:
        await download.save_as(str(temporary))
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError('File tải về rỗng.')
        name = safe_filename(download.suggested_filename)
        if not Path(name).suffix:
            with temporary.open('rb') as f:
                name += guess_extension(f.read(32))
        p = Path(name)
        # Playwright only guarantees bytes were downloaded, not that a server
        # returned a decodable MP4. Do not present a corrupt download as good.
        if p.suffix.lower() == '.mp4':
            from .mp4_integrity import verify_downloaded_mp4
            await asyncio.to_thread(verify_downloaded_mp4, temporary)
        stem = p.stem
        ext = p.suffix
        for n in range(10000):
            target = folder / (name if n == 0 else f'{stem}_{n:03d}{ext}')
            # Hardlink publishes a complete file atomically, with no temporary
            # empty target visible and no possibility of overwriting a download.
            try:
                os.link(temporary, target)
            except FileExistsError:
                continue
            except OSError:
                if os.name != 'nt':
                    raise
                # Windows rename is no-replace (unlike os.replace).
                if target.exists():
                    continue
                os.rename(temporary, target)
                return target
            else:
                temporary.unlink(missing_ok=True)
                return target
        raise RuntimeError('Quá nhiều tên file tải trùng nhau.')
    finally:
        try: temporary.unlink(missing_ok=True)
        except OSError: pass
