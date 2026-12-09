"""Muse browser automation: ONE async Playwright owner, concurrent tabs, shared login.

No unofficial Muse API. One context, one page per worker, and one journal writer
on the same asyncio loop. UI events are forwarded to the Tk main thread.
"""
from __future__ import annotations

import asyncio
import base64
import io
import os
import queue
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote_to_bytes

from .core import JobJournal, RunOptions

DEFAULT_URL = 'https://muse.ai/'
MAX_PARALLEL = 4

CAPTURE_SCRIPT = r'''({kind}) => {
  try { if (window.__musePickCleanup) window.__musePickCleanup(); } catch (_) {}
  delete window.__musePicked;
  function esc(s) { return CSS.escape(String(s)); }
  function unique(sel) { try { return document.querySelectorAll(sel).length === 1; } catch (_) { return false; } }
  function selector(el) {
    if (el.id) { let s = '#' + esc(el.id); if (unique(s)) return s; }
    for (const attr of ['data-testid','data-test','data-qa','aria-label','name']) {
      const v = el.getAttribute(attr);
      if (v) { const s = el.tagName.toLowerCase() + '[' + attr + '=' + JSON.stringify(v) + ']';
        if (unique(s)) return s; }
    }
    const parts = [];
    for (let e=el; e && e.nodeType===1; e=e.parentElement) {
      const t=e.tagName.toLowerCase();
      if (e.id) { parts.unshift('#'+esc(e.id)); break; }
      const siblings = e.parentElement ? Array.from(e.parentElement.children).filter(x=>x.tagName===e.tagName) : [e];
      const n = siblings.indexOf(e)+1;
      parts.unshift(t + (siblings.length>1 ? ':nth-of-type(' + n + ')' : ''));
      const full=parts.join(' > ');
      if (unique(full)) return full;
    }
    return parts.join(' > ');
  }
  const handler = function(event) {
    let el = event.target;
    if (kind === 'prompt') el = el.closest('textarea,input,[contenteditable="true"],[role="textbox"]') || el;
    if (kind === 'generate' || kind === 'download' || kind === 'new_chat') el = el.closest('button,[role="button"],a') || el;
    if (kind === 'image') el = el.closest('img') || el.querySelector('img') || el;
    event.preventDefault(); event.stopImmediatePropagation(); event.stopPropagation();
    const tag = el.tagName.toLowerCase();
    const validPrompt = tag==='textarea' || (tag==='input' && !['button','submit','hidden'].includes(el.type)) ||
      el.isContentEditable || el.getAttribute('role')==='textbox';
    const validButton = tag==='button' || el.getAttribute('role')==='button' ||
      (tag==='input' && ['submit','button'].includes(el.type)) || tag==='a';
    const validImage = tag==='img';
    if (!((kind==='prompt' && validPrompt) || ((kind==='generate' || kind==='download' || kind==='new_chat') && validButton) ||
          (kind==='image' && validImage))) {
      window.__musePickNotice='Bạn nhấp sai phần tử. Hãy nhấp trực tiếp vào ' +
        (kind==='prompt'?'Ô nhập prompt':kind==='image'?'ẢNH được tạo':'NÚT tạo ảnh') + '.';
      return;
    }
    delete window.__musePickNotice;
    window.__musePicked = {selector: selector(el), tag: el.tagName.toLowerCase(), outer: el.outerHTML.slice(0,300)};
    cleanup();
  };
  function cleanup() { document.removeEventListener('click', handler, true);
    delete window.__musePickCleanup; document.documentElement.style.cursor = ''; }
  window.__musePickCleanup = cleanup;
  document.documentElement.style.cursor = 'crosshair';
  document.addEventListener('click', handler, true);
  return true;
}'''


class SiteBlocked(RuntimeError):
    """Quota, CAPTCHA, or login gate: do NOT retry automatically."""


class BrowserWorker:
    """A background asyncio event loop owns ALL Playwright objects.

    Never pass Page/Context objects to another thread. Tabs use a shared
    persistent Chromium profile but have distinct DOM/results.
    """

    def __init__(self, root: Path, config: dict, on_event: Callable[[str, Any], None]):
        self.root = root
        self.config = config
        self.on_event = on_event
        self.actions: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = threading.Thread(target=self._thread_entry, name='MuseBrowser', daemon=True)
        self.worker.start()

    def send(self, action: str, data: Any = None):
        if action == 'stop':
            self.stop_event.set()
        else:
            self.actions.put((action, data))

    def emit(self, event: str, payload: Any):
        self.on_event(event, payload)

    def log(self, message: str):
        self.emit('log', message)

    def _thread_entry(self):
        asyncio.run(self._loop())

    async def _loop(self):
        self.playwright = None
        self.context = None
        self.page = None
        self.tabs = []
        try:
            while True:
                # Queue.get in to_thread is not cancellable and leaks a blocked
                # background thread on application exit. Poll a tiny async interval.
                try:
                    action, data = self.actions.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.12)
                    continue
                try:
                    if action == 'quit':
                        return
                    if action == 'browser':
                        await self._open_browser()
                    elif action == 'capture':
                        await self._capture(data)
                    elif action == 'prepare':
                        await self._prepare_pages(int(data))
                    elif action in ('run', 'test'):
                        await self._run(data, test_only=(action == 'test'))
                except Exception as exc:
                    self.log(f'LỖI ({action}): {exc}')
                    self.emit('error', str(exc))
                finally:
                    if action in ('run', 'test', 'capture', 'prepare'):
                        self.emit('idle', None)
        finally:
            if self.context:
                try:
                    await self.context.close()
                except Exception:
                    pass
            if self.playwright:
                try:
                    await self.playwright.stop()
                except Exception:
                    pass

    async def _open_browser(self):
        if self.context:
            if self.page and not self.page.is_closed():
                await self.page.bring_to_front()
                self.log('Đã chuyển sang cửa sổ Muse đang mở.')
                return
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError('Chưa cài Playwright. Chạy cai_dat (.bat/.command) trước.') from exc
        self.playwright = await async_playwright().start()
        folder = self.root / 'browser_profile'
        folder.mkdir(exist_ok=True, parents=True)
        args = dict(user_data_dir=str(folder), headless=False, accept_downloads=True,
                    viewport={'width': 1360, 'height': 900})
        try:
            self.context = await self.playwright.chromium.launch_persistent_context(channel='chrome', **args)
        except Exception as exc:
            self.log(f'Chrome không khởi động được ({str(exc)[:120]}). Thử Chromium của Playwright.')
            try:
                self.context = await self.playwright.chromium.launch_persistent_context(**args)
            except Exception as other:
                raise RuntimeError('Không mở được Chrome/Chromium. Hãy chạy cai_dat (.bat/.command) hoặc đóng cửa sổ Muse.') from other
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        if self.page.url in ('about:blank', ''):
            await self.page.goto(self.config.get('url', DEFAULT_URL), wait_until='domcontentloaded', timeout=60000)
        self.tabs = [self.page]
        self.log('Đã mở Muse. Đăng nhập thủ công; đặt Text to Image và 16:9 trong mỗi tab.')
        self.emit('browser_ready', self.page.url)

    async def _active_page(self):
        if not self.context:
            await self._open_browser()
        if self.page and not self.page.is_closed():
            return self.page
        pages = [p for p in self.context.pages if not p.is_closed()]
        if not pages:
            self.page = await self.context.new_page()
        else:
            self.page = next((p for p in pages if 'muse.ai' in p.url), pages[-1])
        if self.page not in self.tabs:
            self.tabs.insert(0, self.page)
        return self.page

    async def _capture(self, kind):
        self.emit('busy', f'Chọn {kind} trên trình duyệt...')
        page = await self._active_page()
        self.log(f'Đang ghi nhận {kind}: nhấp vào phần tử trên tab đầu tiên (tối đa 60 giây).')
        await page.bring_to_front()
        await page.evaluate(CAPTURE_SCRIPT, {'kind': kind})
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            picked = await page.evaluate('() => window.__musePicked || null')
            if picked:
                self.emit('captured', {'kind': kind, **picked})
                self.log(f'Đã ghi nhận {kind}: {picked["selector"]}')
                return
            await asyncio.sleep(0.25)
        try:
            await page.evaluate('() => { if (window.__musePickCleanup) window.__musePickCleanup(); }')
        except Exception:
            pass
        raise RuntimeError('Hết 60 giây. Hãy chọn lại phần tử.')

    async def _prepare_pages(self, workers: int):
        if not 1 <= workers <= MAX_PARALLEL:
            raise ValueError(f'Số luồng phải từ 1 đến {MAX_PARALLEL}.')
        primary = await self._active_page()
        self.tabs = [p for p in self.tabs if not p.is_closed()]
        if primary not in self.tabs:
            self.tabs.insert(0, primary)
        # Always open the same URL as the tab the user configured.
        # Do not clone its cookies: pages in one context naturally share the session.
        url = primary.url if primary.url not in ('about:blank', '') else self.config.get('url', DEFAULT_URL)
        while len(self.tabs) < workers:
            tab = await self.context.new_page()
            try:
                await tab.goto(url, wait_until='domcontentloaded', timeout=60000)
            except Exception:
                await tab.close()
                raise
            self.tabs.append(tab)
            self.log(f'Đã mở tab Muse {len(self.tabs)} ({url}).')
        self.emit('prepared', {'count': workers, 'total_tabs': len(self.tabs)})
        self.log(f'Sẵn sàng {workers} tab, cùng phiên đăng nhập. Hãy kiểm tra Text to Image và tỷ lệ 16:9 ở TỪNG tab trước khi chạy.')

    def _selectors(self):
        sel = dict(self.config.get('selectors', {}))
        for key in ('prompt', 'generate', 'image'):
            if not sel.get(key, '').strip():
                raise ValueError(f'Chưa chọn phần tử: {key}. Hãy dùng nút Chọn trên trang.')
        return sel

    @staticmethod
    async def _fingerprints(page, selector):
        return await page.locator(selector).evaluate_all('''els => els.map(el => {
          const img = el.tagName.toLowerCase() === 'img' ? el : el.querySelector('img');
          if (!img || !img.complete || img.naturalWidth < 128 || img.naturalHeight < 128) return null;
          return {src: img.currentSrc || img.src, width: img.naturalWidth, height: img.naturalHeight};
        }).filter(Boolean)''')

    async def _wait_for_new_image(self, page, selector, old, timeout_seconds):
        old_src = {x['src'] for x in old}
        started = time.monotonic()
        last = None
        stable_since = None
        while time.monotonic() - started < timeout_seconds:
            try:
                fingerprints = await self._fingerprints(page, selector)
            except Exception:
                fingerprints = []
            news = [x for x in fingerprints if x.get('src') and x['src'] not in old_src]
            if news:
                candidate = news[-1]
                if candidate['src'] != last:
                    last = candidate['src']
                    stable_since = time.monotonic()
                elif stable_since is not None and time.monotonic() - stable_since > 1.0:
                    return candidate
            # Stop on verification or quota, not on routine network/page lag.
            try:
                hint = (await page.locator('body').inner_text(timeout=3000))[:2500].lower()
            except Exception:
                hint = ''
            markers = ('verify you are human', 'captcha', 'daily limit reached',
                       'upgrade to max', 'quota exceeded', 'too many requests',
                       'rate limit', '429 too many requests')
            if any(m in hint for m in markers):
                raise SiteBlocked('Trang yêu cầu xác minh hoặc giới hạn tác vụ/hạn mức; dừng để người dùng xử lý thủ công.')
            await asyncio.sleep(0.6)
        raise TimeoutError('Không nhận thấy ảnh mới; kiểm tra lại selector, trạng thái tab hoặc thời gian chờ.')

    @staticmethod
    def _save_png(source: bytes, destination: Path, crop_16_9: bool):
        from PIL import Image, ImageOps
        if len(source) < 100:
            raise ValueError('Dữ liệu tải xuống quá nhỏ, có thể không phải ảnh.')
        with Image.open(io.BytesIO(source)) as im:
            im.load()
            im = ImageOps.exif_transpose(im)
            if crop_16_9:
                w, h = im.size
                if abs(w / h - 16 / 9) > 0.008:
                    if w / h > 16 / 9:
                        new_w = int(h * 16 / 9)
                        left = (w - new_w) // 2
                        im = im.crop((left, 0, left + new_w, h))
                    else:
                        new_h = int(w * 9 / 16)
                        top = (h - new_h) // 2
                        im = im.crop((0, top, w, top + new_h))
            if im.mode not in ('RGB', 'RGBA'):
                im = im.convert('RGBA' if 'A' in im.getbands() else 'RGB')
            destination.parent.mkdir(parents=True, exist_ok=True)
            tmp = destination.with_name(destination.stem + '.incomplete.png')
            im.save(tmp, format='PNG')
            os.replace(tmp, destination)

    @staticmethod
    async def _fetch_image_bytes(page, src: str):
        if src.startswith('data:'):
            head, data = src.split(',', 1)
            return base64.b64decode(data) if ';base64' in head else unquote_to_bytes(data)
        if src.startswith('blob:'):
            base = await page.evaluate('''async url => {
              const r=await fetch(url); if (!r.ok) throw new Error('HTTP '+r.status);
              const b=await r.blob(); return await new Promise((resolve,reject) => {
                const reader=new FileReader(); reader.onload=()=>resolve(reader.result);
                reader.onerror=reject; reader.readAsDataURL(b);
              });
            }''', src)
            return base64.b64decode(base.split(',', 1)[1])
        response = await page.context.request.get(src, timeout=60000)
        if not response.ok:
            raise RuntimeError(f'Ảnh trả về HTTP {response.status}.')
        return await response.body()

    async def _download_new_image(self, page, selector, image_data, path, crop_16_9):
        download_selector = selector.get('download', '').strip()
        raw = None
        if download_selector:
            try:
                async with page.expect_download(timeout=12000) as dl_info:
                    await page.locator(download_selector).last.click(timeout=8000)
                download = await dl_info.value
                if await download.failure():
                    raise RuntimeError(await download.failure())
                with tempfile.TemporaryDirectory() as tmp:
                    file = Path(tmp) / 'source-file'
                    await download.save_as(str(file))
                    raw = file.read_bytes()
            except Exception as exc:
                self.log(f'Không tải được qua nút tải ({str(exc)[:130]}), thử đọc ảnh hiển thị.')
        if raw is None:
            raw = await self._fetch_image_bytes(page, image_data['src'])
        await asyncio.to_thread(self._save_png, raw, path, crop_16_9)

    async def _one(self, page, prompt, sel, output, timeout_seconds, crop_16_9):
        if not await page.locator(sel['prompt']).count() or not await page.locator(sel['generate']).count():
            raise RuntimeError('Không tìm thấy ô prompt hoặc nút tạo trên tab này; kiểm tra tab và chọn lại selector.')
        before = await self._fingerprints(page, sel['image'])
        prompt_field = page.locator(sel['prompt']).first
        await prompt_field.fill(prompt, timeout=10000)
        await page.locator(sel['generate']).first.click(timeout=10000)
        new_img = await self._wait_for_new_image(page, sel['image'], before, timeout_seconds)
        await self._download_new_image(page, sel, new_img, output, crop_16_9)

    async def _run(self, options: RunOptions, test_only=False):
        if not 1 <= options.parallelism <= MAX_PARALLEL:
            raise ValueError(f'Số luồng phải trong khoảng 1–{MAX_PARALLEL}.')
        self.stop_event.clear()
        self.emit('busy', 'Đang tạo ảnh...')
        selectors = self._selectors()
        await self._active_page()
        # Drop closed tabs before counting active workers.
        self.tabs = [p for p in self.tabs if not p.is_closed()]
        if self.page not in self.tabs:
            self.tabs.insert(0, self.page)
        journal = JobJournal(options)
        self.emit('folder', str(journal.folder))
        self.emit('progress', journal.progress())
        indices = [i for i, state in enumerate(journal.status) if state['state'] != 'done']
        if test_only:
            indices = indices[:1]
        if not indices:
            self.log('Tất cả ảnh đã hợp lệ, không còn prompt cần tạo.')
            self.emit('completed', {'done': journal.progress()[0], 'total': len(journal.prompts), 'folder': str(journal.folder)})
            return
        workers = 1 if test_only else min(options.parallelism, len(indices))
        if workers > 1 and len([p for p in self.tabs if not p.is_closed()]) < workers:
            raise RuntimeError('Chưa chuẩn bị đủ tab. Bấm “MỞ TAB CHO CÁC LUỒNG”, kiểm tra tỷ lệ 16:9 trên từng tab rồi chạy.')
        pages = self.tabs[:workers] if workers > 1 else [await self._active_page()]
        for n, page in enumerate(pages, 1):
            try:
                await page.locator(selectors['prompt']).first.wait_for(state='visible', timeout=15000)
                await page.locator(selectors['generate']).first.wait_for(state='visible', timeout=15000)
            except Exception as exc:
                raise RuntimeError(f'Tab {n} thiếu ô prompt/nút tạo. Kiểm tra chế độ Text to Image trong từng tab.') from exc
        tasks = asyncio.Queue()
        for i in indices:
            tasks.put_nowait(i)
        self.log(f'Bắt đầu {len(indices)} prompt, {workers} luồng / {workers} tab, dùng chung phiên đăng nhập Chrome.')
        self.log('Lưu ý: Muse có thể giới hạn tác vụ đồng thời; phần mềm sẽ dừng khi có thông báo giới hạn hoặc CAPTCHA.')
        active = 0
        async def consume(worker_num: int, page):
            nonlocal active
            while not self.stop_event.is_set():
                try:
                    idx = tasks.get_nowait()
                except asyncio.QueueEmpty:
                    return
                success = False
                active += 1
                self.emit('threads', {'active': active, 'limit': workers, 'worker': worker_num, 'index': idx+1})
                try:
                    for attempt in range(options.max_retries + 1):
                        if self.stop_event.is_set():
                            break
                        journal.mark(idx, 'running', increment=True)
                        self.log(f'[Luồng {worker_num}] [{idx+1:0{journal.width}d}/{len(journal.prompts)}] Lần {attempt+1}/{options.max_retries+1}')
                        try:
                            await self._one(page, journal.prompts[idx], selectors, journal.image_path(idx),
                                            options.timeout_seconds, options.crop_16_9)
                            if not JobJournal._valid_image(journal.image_path(idx)):
                                raise RuntimeError('Ảnh tải về không hợp lệ.')
                            journal.mark(idx, 'done')
                            success = True
                            self.log(f'[Luồng {worker_num}] Hoàn thành ảnh {idx+1:0{journal.width}d}.png')
                            break
                        except SiteBlocked as exc:
                            journal.mark(idx, 'pending', str(exc))
                            self.stop_event.set()
                            self.log(f'DỪNG TẤT CẢ: {exc}')
                            break
                        except Exception as exc:
                            journal.mark(idx, 'failed', str(exc))
                            self.log(f'[Luồng {worker_num}] Lỗi ảnh {idx+1}: {str(exc)[:180]}')
                            if attempt < options.max_retries and not self.stop_event.is_set():
                                await asyncio.sleep(options.pause_seconds)
                    self.emit('progress', journal.progress())
                finally:
                    active -= 1
                    self.emit('threads', {'active': active, 'limit': workers, 'worker': worker_num, 'index': idx+1})
                    tasks.task_done()
                if self.stop_event.is_set():
                    break
                if success and options.pause_seconds > 0:
                    await asyncio.sleep(options.pause_seconds)
        # The worker page is fixed to its own tab. No cross-thread Playwright calls,
        # and each output index is removed from the queue exactly once.
        await asyncio.gather(*(consume(n+1, pages[n]) for n in range(workers)))
        done, total = journal.progress()
        self.log(f'Kết thúc: {done}/{total} ảnh. {"Đã dừng." if self.stop_event.is_set() else "Có thể tiếp tục ảnh lỗi."}')
        self.emit('completed', {'done': done, 'total': total, 'folder': str(journal.folder)})
