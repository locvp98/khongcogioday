"""Stable, immutable imported sources for file-drop and pasted prompt lists.

Every imported source is content-addressed so edits cannot silently alter a
running or previously completed job queue. Source separation: blank lines.
"""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
from typing import NamedTuple
from .core import parse_prompts, load_prompts


class PreparedSource(NamedTuple):
    file_path: Path
    prompts: list[str]
    origin: str


def decode_txt(path: Path) -> str:
    # UTF-8 with/without BOM, strict error reporting; do not alter prompts.
    if path.suffix.lower() != '.txt':
        raise ValueError('Chỉ nhận file .txt. Hãy xuất file TXT UTF-8 rồi thử lại.')
    try:
        return path.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValueError('TXT phải được mã hóa UTF-8 (có thể có BOM).') from exc


def normalize_input(raw: str) -> tuple[str,list[str]]:
    if not isinstance(raw,str):
        raise ValueError('Nội dung prompt không hợp lệ.')
    prompts = parse_prompts(raw)
    if not prompts:
        raise ValueError('Chưa có prompt. Mỗi prompt phải cách nhau ít nhất một dòng trống.')
    # Do not collapse newlines within a prompt or silently rewrite wording.
    canonical = '\n\n'.join(prompts) + '\n'
    return canonical, prompts


def prepare_source(source_mode: str, raw_text: str, file_location: str, cache_dir: Path) -> PreparedSource:
    if source_mode == 'file':
        path = Path(file_location.strip().strip('"'))
        if not path.is_file():
            raise ValueError('Hãy chọn hoặc kéo thả một file TXT có tồn tại.')
        raw = decode_txt(path)
        origin = str(path.resolve())
        prefix = 'file'
        snapshot_stem = path.stem
    elif source_mode == 'paste':
        raw = raw_text
        origin = 'Nội dung dán trực tiếp'
        prefix = 'dan'
        snapshot_stem = 'promt_dan'
    else:
        raise ValueError('Nguồn prompt phải là TXT hoặc văn bản dán.')
    text, prompts = normalize_input(raw)
    digest = hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]
    # Preserve original TXT stem for legacy output-folder/resume compatibility.
    # Distinct content hashes live in distinct directories.
    target = cache_dir / f'{prefix}_{digest}' / f'{snapshot_stem}.txt'
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        if target.read_text(encoding='utf-8') != text:
            raise RuntimeError('Trùng mã nguồn với nội dung khác; dừng để tránh sai thứ tự.')
    else:
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix='._prompt_',suffix='.txt',dir=cache_dir)
        try:
            with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as stream:
                stream.write(text)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(tmp,target)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    # Re-parse from the actual on-disk snapshot: this is what workers consume.
    if load_prompts(target) != prompts:
        raise RuntimeError('Kiểm tra file snapshot thất bại; không bắt đầu render.')
    return PreparedSource(target,prompts,origin)
