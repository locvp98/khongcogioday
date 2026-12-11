"""v1.9: One account = one independent Chrome persistent context = one queue worker.

Only accounts that pass a non-destructive editor readiness check join a run.
The serial per-account lane prevents mirrored cross-tab conversation images.
Job IDs and verified output names are independent of completion order.
"""
from __future__ import annotations

from account_picker import account_limit_active, additional_tokens_exhausted
import asyncio
import hashlib
import json
import queue
import re
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from .browser_v11 import BrowserWorker as BaseWorker, CAPTURE_SCRIPT, SiteBlocked
from .core import JobJournal, RunOptions, digest_file
from .folder_queue import discover, status_for, journal_for, round_indices, write_batch_result, rearm_unfinished_for_manual_resume
from .video_media import VideoMixin, ResetRequested, PauseRequested, VideoAttributionError
from .video_reference import (validate_reference_image, reference_for_job, extract_last_frame,
                              assert_chain_compatible, ensure_previous_frame, persist_frame_provenance)
from .manual_downloads import save_manual_download
from settings_store import batch_profile

DEFAULT_URL = 'https://muse.ai/'
# A temporarily suspended Chrome is retried every five minutes while the run has unfinished work.
# Auto-close Muse promo popups (e.g. "Connect to shop smarter and faster with Muse")
# that cover the prompt box. Runs inside every page, independent of the Python loops.
POPUP_KILLER_JS = r"""
(() => {
  if (window.__museKillPopups) return;
  window.__museKillPopups = true;
  const PROMO = ['Connect to shop smarter', 'shop smarter and faster'];
  function closeOne() {
    try {
      let hit = null;
      for (const t of PROMO) {
        const r = document.evaluate('//*[contains(text(),"' + t + '")]', document, null,
                                    XPathResult.FIRST_ORDERED_NODE_TYPE, null);
        if (r.singleNodeValue) { hit = r.singleNodeValue; break; }
      }
      if (!hit) return;
      let node = hit;
      for (let i = 0; i < 12 && node; i++, node = node.parentElement) {
        const btn = node.querySelector('button[aria-label*="close" i],button[aria-label*="dismiss" i],[role="button"][aria-label*="close" i]');
        if (btn) { btn.click(); return; }
      }
      node = hit;
      for (let i = 0; i < 12 && node; i++, node = node.parentElement) {
        const icons = [...node.querySelectorAll('button')].filter(b => !(b.innerText || '').trim() && b.querySelector('svg'));
        if (icons.length) { icons[0].click(); return; }
      }
      document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', code: 'Escape', keyCode: 27, bubbles: true}));
    } catch (e) {}
  }
  setInterval(closeOne, 1000);
})();
"""

CHROME_RECOVERY_DELAY_SECONDS = 10
PROMPT_EDITOR_TIMEOUT_MS = 30_000
PROMPT_EDITOR_ATTEMPTS = 3


def allocate_workers(accounts: list[dict], thread_count: int | None = None) -> list[dict]:
    """One enabled account = exactly one slot; thread_count is ignored for old callers.

    Live website/editor readiness is checked separately, immediately before rendering.
    """
    enabled = [a for a in accounts if a.get('enabled', True)]
    if len({a['id'] for a in enabled}) != len(enabled):
        raise ValueError('ID tài khoản Muse trùng nhau; cần kiểm tra cấu hình.')
    return [{'account_id': a['id'], 'worker_id': i, 'account_label': a['label']}
            for i, a in enumerate(enabled, 1)]


class UnreadyAccount(RuntimeError):
    """Account does not have a visible, usable Muse text editor (not proof of expiry)."""


class AmbiguousImage(RuntimeError):
    """Several images arrived; requires manual selection to prevent wrong job pairing."""

    def __init__(self, message: str, candidates: list[dict] | None = None):
        super().__init__(message)
        self.candidates = candidates or []


@dataclass
class AccountSession:
    account_id: str
    label: str
    context: Any
    page: Any


class BrowserWorker(VideoMixin, BaseWorker):
    def __init__(self, root: Path, config: dict, on_event: Callable[[str, Any], None]):
        # The legacy superclass starts the thread; configure v1.2 before that.
        self.sessions: dict[str, AccountSession] = {}
        self.extra_tabs: dict[str, list[Any]] = {}  # cleanup/migration only
        self._composer_lock = asyncio.Lock()
        self.prepared_signature: tuple = ()
        self.playwright = None
        self._manual_download_tasks: set[asyncio.Task] = set()
        self._automation_download_pages: set[Any] = set()
        self.reset_event = threading.Event()
        self.pause_now = threading.Event()
        self._active_run_task: asyncio.Task | None = None
        self._event_loop: asyncio.AbstractEventLoop | None = None
        self.reset_requires_fresh_chat = False
        super().__init__(root, config, on_event)

    def send(self, action: str, data: Any = None):
        if action == 'find_prompt_controls':
            loop = self._event_loop
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(self._request_prompt_search, data)
            return
        if action == 'mobile_send_text':
            loop = self._event_loop
            if loop is not None and loop.is_running():
                def send_to_current_chat():
                    session = self.sessions.get(data['id'])
                    loop.create_task(self._mobile_send_text(
                        {**data, 'page': session.page if session else None}))
                loop.call_soon_threadsafe(send_to_current_chat)
                return
        if action == 'mobile_screenshot':
            loop = self._event_loop
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(
                    lambda: loop.create_task(self._mobile_screenshot(data)))
                return
        if action == 'pause_now':
            # Pause is immediate, NOT 'after the current video'. Keep the Muse
            # Chrome open but interrupt this worker's current automation task.
            # The old Muse request can still finish on the WEBSITE; its late
            # result is never assigned to a clip on another account.
            self.pause_now.set()
            loop = self._event_loop
            if loop is not None and loop.is_running():
                def interrupt():
                    task = self._active_run_task
                    if task is not None and not task.done():
                        task.cancel()
                loop.call_soon_threadsafe(interrupt)
            self.log('[PAUSE] Đã ngắt yêu cầu chờ Muse, không đợi video hiện tại xuất xong. '
                     'Chỉ MP4 đã xác minh mới được dùng làm frame chuyển tài khoản.')
            return
        # The current Playwright run owns the event loop and cannot dequeue
        # commands until its active await finishes. A thread-safe flag can
        # interrupt a long Muse wait without touching Playwright off-thread.
        if action == 'reset_active':
            self.reset_requires_fresh_chat = True
            self.reset_event.set()
            self.log('[RESET] Ngắt chờ hiện tại; sẽ gửi lại sau khi kiểm tra frame và chụp mốc lịch sử trước prompt mới.')
            return
        return super().send(action, data)

    async def _loop(self):
        self._event_loop = asyncio.get_running_loop()
        try:
            while True:
                try:
                    action, data = self.actions.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.12)
                    continue
                try:
                    if action == 'quit':
                        return
                    if action == 'open_account':
                        await self._open_account(data)
                    elif action == 'import_muse_session':
                        await self._import_muse_session(data)
                    elif action == 'purge_account':
                        await self._purge_account(data)
                    elif action == 'close_account':
                        await self._close_account(data)
                    elif action == 'capture':
                        await self._capture_account(data['id'], data['kind'])
                    elif action == 'read_usage':
                        await self._read_account_usage(data['id'])
                    elif action == 'mobile_screenshot':
                        await self._mobile_screenshot(data)
                    elif action == 'broadcast_prompt':
                        await self._broadcast_prompt(data)
                    elif action == 'mobile_send_text':
                        await self._mobile_send_text(data)
                    elif action in ('check_accounts', 'prepare_workers'):
                        await self._check_ready_accounts(data['accounts'])
                    elif action in ('run','test'):
                        for worker in data.get('previous_workers', ()):
                            await asyncio.to_thread(worker.join, 45)
                            if worker.is_alive():
                                raise RuntimeError('Chrome cũ chưa đóng. Hãy thử chạy tab lại.')
                        if self.stop_event.is_set() or self._pause_is_requested():
                            self.log('PAUSE/DỪNG trước khi tác vụ bắt đầu; chưa gửi prompt mới.')
                        else:
                            self._parallel_admissions = data.get('admissions')
                            self._automatic_run = bool(data.get('automatic'))
                            self._closed_run_accounts = set()
                            task = asyncio.create_task(self._run_multi(
                                data['options'], data['accounts'], action == 'test'))
                            self._active_run_task = task
                            try:
                                await task
                            except asyncio.CancelledError:
                                if not self.pause_now.is_set():
                                    raise
                                self.log('[PAUSE] Đã dừng luồng tự động ngay; giữ Chrome và MP4 cũ.')
                            finally:
                                self._active_run_task = None
                                self._parallel_admissions = None
                                self._automatic_run = False
                                self._closed_run_accounts.clear()
                    elif action == 'run_folder':
                        await self._run_folder_queue(data)
                except Exception as exc:
                    self.log(f'LỖI {action}: {exc}')
                    self.emit('error_detail', traceback.format_exc())
                    self.emit('error', str(exc))
                finally:
                    # Identify completion of the *run* action separately from
                    # login/capture/check actions. A queued login must not make
                    # the GUI release a video TXT before it has started.
                    if action != 'quit':
                        self.emit('action_finished', {'action': action,
                            **({'account': data} if action == 'close_account' else {})})
                        self.emit('idle', None)
        finally:
            if self._manual_download_tasks:
                # Give in-progress manual downloads a chance to finish before
                # Playwright closes its download artifacts.
                try:
                    await asyncio.wait_for(asyncio.gather(*list(self._manual_download_tasks), return_exceptions=True), timeout=45)
                except asyncio.TimeoutError:
                    self.log('Tải thủ công chưa xong: giữ Chrome mở cho đến khi tải hoàn tất trong lần sau.')
            for account_tabs in list(self.extra_tabs.values()):
                for tab in account_tabs:
                    try:
                        if not tab.is_closed():
                            await tab.close()
                    except Exception:
                        pass
            for session in list(self.sessions.values()):
                try:
                    await session.context.close()
                except Exception:
                    pass
            if self.playwright:
                await self.playwright.stop()

    async def _purge_account(self, request):
        import shutil

        aid = request['id']
        try:
            await self._close_account(aid)
            if not request['shared']:
                root = self.root.resolve() / 'profiles'
                profile = root / aid
                if root.resolve() != root or profile.resolve() != profile:
                    raise ValueError('Đường dẫn hồ sơ Chrome không hợp lệ.')
                if profile.exists():
                    await asyncio.to_thread(shutil.rmtree,profile)
        except Exception as exc:
            self.emit('purge_account',f'Đã gỡ tài khoản nhưng chưa xóa được hồ sơ Chrome: {exc}')
        else:
            self.emit('purge_account','Đã xóa tài khoản và hồ sơ Chrome riêng.'
                      if not request['shared'] else 'Đã xóa tài khoản khỏi MuseVideo.')

    async def _close_account(self, account_id: str):
        """Close removed account's Chrome and tabs but NEVER delete its persistent profile."""
        if not re.fullmatch(r'acc_\d{2,}', account_id):
            raise ValueError('ID tài khoản không hợp lệ.')
        self.prepared_signature = ()
        tabs = self.extra_tabs.pop(account_id, [])
        for tab in tabs:
            try:
                if not tab.is_closed():
                    await tab.close()
            except Exception as exc:
                self.log(f'Không đóng được tab {account_id}: {exc}')
        session = self.sessions.pop(account_id, None)
        if session:
            try:
                await session.context.close()
            except Exception:
                if not session.page.is_closed():
                    self.sessions[account_id] = session
                    raise
        self.emit('account_closed', {'id': account_id})
        self.log(f'Đã đóng Chrome/tab của {account_id} và ngừng sử dụng. Profile trên đĩa được giữ.')

    def _browser_closed(self, session: AccountSession):
        """Release the current session when its Chrome closes outside the app."""
        aid = session.account_id
        if self.sessions.get(aid) is not session:
            return
        if getattr(self,'_parallel_admissions',None) is not None:
            self._closed_run_accounts.add(aid)
        self.sessions.pop(aid)
        self.extra_tabs.pop(aid, None)
        self.prepared_signature = ()
        if not self.sessions and not getattr(self,'_automatic_run',False):
            self.pause_now.set()
            task = self._active_run_task
            if task is not None and not task.done():
                task.cancel()
        self.emit('account_closed', {'id': aid})

    def _watch_manual_downloads(self, context, account_id: str) -> None:
        """Capture downloads the user clicks inside Playwright-managed Chrome."""
        target = self.root / 'tai_thu_cong' / account_id

        def listen(page):
            def received(download):
                if page in self._automation_download_pages:
                    return  # Already saved as video/XXX.mp4 by _save_chrome_download
                async def save():
                    try:
                        path = await save_manual_download(download, target)
                        self.log(f'[TẢI THỦ CÔNG][{account_id}] Đã lưu: {path}')
                    except Exception as exc:
                        self.log(f'[TẢI THỦ CÔNG][{account_id}] Lỗi tải: {exc}')

                task = asyncio.create_task(save())
                self._manual_download_tasks.add(task)
                task.add_done_callback(self._manual_download_tasks.discard)

            page.on('download', received)

        context.on('page', listen)
        for pg in list(context.pages):
            listen(pg)

    async def _import_muse_session(self, request):
        account = request['account']
        status = 'Cần kiểm tra · Không mở hoặc nhập được cookie'
        try:
            await self._open_account(account, muse_cookies=request['cookies'])
            selector = (self.config.get('selectors') or {}).get('prompt', '').strip()
            if selector:
                session = self.sessions[account['id']]
                await self._wait_for_prompt_control(session.page, selector)
                status = 'Đã mở · Tìm thấy ô prompt Muse'
            else:
                status = 'Đã nhập cookie · Kiểm tra đăng nhập trong Chrome'
        except Exception:
            if account['id'] in self.sessions:
                status = 'Đã mở · Cần kiểm tra đăng nhập hoặc ô prompt'
        self.emit('import_muse_session',status)

    async def _set_window_state(self, page, state):
        if sys.platform == 'darwin':
            return  # macOS: minimized Chrome stops rendering Muse; keep windows visible.
        try:
            cdp = await page.context.new_cdp_session(page)
            try:
                window = await cdp.send('Browser.getWindowForTarget')
                if window.get('bounds', {}).get('windowState') != state:
                    await cdp.send('Browser.setWindowBounds', {
                        'windowId': window['windowId'], 'bounds': {'windowState': state}})
            finally:
                await cdp.detach()
        except Exception as exc:
            self.log(f'Không đổi được trạng thái cửa sổ Chrome: {type(exc).__name__}')

    async def _open_account(self, account: dict, *, muse_cookies=None, background=False):
        account_id = account['id']
        if not re.fullmatch(r'acc_\d{2,}', account_id):
            raise ValueError('ID tài khoản không hợp lệ.')
        session = self.sessions.get(account_id)
        if session and not session.page.is_closed():
            if background:
                await self._set_window_state(session.page, 'minimized')
            else:
                await self._set_window_state(session.page, 'normal')
                await session.page.bring_to_front()
            self.emit('account', {'id': account_id, 'state': 'Đã mở', 'job': ''})
            return
        if session:  # User may have manually closed this Chrome window.
            self.sessions.pop(account_id, None)
            try:
                await session.context.close()
            except Exception:
                pass
        if not self.playwright:
            from playwright.async_api import async_playwright
            self.playwright = await async_playwright().start()
        if 'batch_account_id' in account:
            folder = batch_profile(account['batch_account_id'])
            if not folder.is_dir():
                raise ValueError('Không tìm thấy hồ sơ Chrome gốc của MuseBatchStudio.')
        else:
            folder = self.root / 'profiles' / account_id
            folder.mkdir(exist_ok=True, parents=True)
            self._set_chrome_profile_name(folder, account)
        args = dict(user_data_dir=str(folder), headless=False, accept_downloads=True,
                    viewport={'width': 1360, 'height': 900},
                    # Playwright adds this stealth switch by default. It triggers
                    # Chrome's unsupported-command-line infobar; leave Chrome's
                    # automation state unmodified and keep the browser clean.
                    ignore_default_args=['--disable-blink-features=AutomationControlled'])
        chromium_exe = self.playwright.chromium.executable_path
        if background and sys.platform != 'darwin':
            args['args'] = ['--start-minimized']
        self.log(f'[{account_id}] Chromium đang dùng: {chromium_exe}')
        # macOS: prefer the installed Google Chrome. Windows/Linux keep the bundled Chromium.
        context = None
        if sys.platform == 'darwin':
            try:
                context = await self.playwright.chromium.launch_persistent_context(
                    channel='chrome', **args)
            except Exception:
                context = None
        if context is None:
            context = await self.playwright.chromium.launch_persistent_context(
                executable_path=chromium_exe, **args)
        self._watch_manual_downloads(context, account_id)
        try:
            await context.add_init_script(POPUP_KILLER_JS)
            for _pg in list(context.pages):
                try:
                    await _pg.evaluate(POPUP_KILLER_JS)
                except Exception:
                    pass
        except Exception as exc:
            self.log(f'[{account_id}] Không cài được bộ tự tắt popup: {type(exc).__name__}')
        try:
            # Old v1.4-v1.7 profiles might restore multiple tabs from one account.
            # Keep exactly one managed page; this version never adds extra tabs.
            pages = list(context.pages)
            page = next((pg for pg in pages if 'muse.ai' in (pg.url or '').lower()),
                        pages[0] if pages else await context.new_page())
            if background:
                await self._set_window_state(page, 'minimized')
            for duplicate_tab in pages:
                if duplicate_tab is not page and not duplicate_tab.is_closed():
                    await duplicate_tab.close()
            if muse_cookies:
                await context.add_cookies(muse_cookies)
            await self._brand_chrome_tab(page, account)
            session = AccountSession(account_id, account['label'], context, page)
            self.sessions[account_id] = session
            context.on('close', lambda _: self._browser_closed(session))
            if muse_cookies or page.url in ('about:blank', ''):
                try:
                    await page.goto(DEFAULT_URL if muse_cookies else self.config.get('url', DEFAULT_URL),
                                    wait_until='domcontentloaded', timeout=60000)
                except Exception as exc:
                    if page.is_closed() or self.sessions.get(account_id) is not session:
                        raise
                    self.prepared_signature = ()
                    self.emit('account', {'id': account_id,
                        'state': 'Đã mở · Muse chưa tải được', 'job': ''})
                    self.log(f'[{account["label"]}] Giữ Chrome mở để kiểm tra kết nối Muse: {exc}')
                    return
            self.prepared_signature = ()
            self.emit('account', {'id': account_id, 'state': 'Đã mở · kiểm tra đăng nhập', 'job': ''})
            self.log(f'[{account["label"]}] Chrome riêng đã mở. Đăng nhập thủ công, chọn Text to Image và 16:9.')
        except Exception:
            current = self.sessions.get(account_id)
            if current is not None and current.context is context:
                self.sessions.pop(account_id)
                self.prepared_signature = ()
                self.emit('account_closed', {'id': account_id})
            await context.close()
            raise

    async def _brand_chrome_tab(self, page, account: dict) -> None:
        """Keep the Muse tab title visibly tied to its account in the Chrome tab strip."""
        label = f'{account["label"]} | {account["id"]}'
        script = f'''(() => {{
          const label = {json.dumps(label, ensure_ascii=False)};
          const prefix = label + ' — ';
          const update = () => {{
            const title = document.querySelector('title');
            if (!title) return;
            const current = title.textContent || '';
            if (current === label || current.startsWith(prefix)) return;
            const clean = current.replace(/^(?:Muse \\d+ \\| acc_\\d+ — )+/, '');
            title.textContent = prefix + clean;
          }};
          const install = () => {{
            if (!document.head) return;
            new MutationObserver(update).observe(document.head,
              {{subtree: true, childList: true, characterData: true}});
            update();
          }};
          if (document.readyState === 'loading')
            document.addEventListener('DOMContentLoaded', install, {{once: true}});
          else install();
        }})();'''
        try:
            await page.add_init_script(script)
            await page.evaluate(script)
        except Exception as exc:
            self.log(f'Không thể gắn nhãn tab Chrome cho {account["id"]} '
                     f'({type(exc).__name__}); nhãn vẫn có trong hồ sơ Chrome.')

    def _set_chrome_profile_name(self, user_data_dir: Path, account: dict) -> None:
        """Name this isolated Chrome profile so its toolbar identifies the Muse account."""
        local_state = Path(user_data_dir) / 'Local State'
        temporary = local_state.with_name('Local State.codex-tmp')
        display_name = f'{account["label"]} | {account["id"]}'
        try:
            if local_state.is_file():
                state = json.loads(local_state.read_text(encoding='utf-8'))
                if not isinstance(state, dict):
                    raise ValueError('Local State is not a JSON object')
            else:
                state = {}
            profile = state.setdefault('profile', {})
            if not isinstance(profile, dict):
                raise ValueError('Chrome profile state is not a JSON object')
            cache = profile.setdefault('info_cache', {})
            if not isinstance(cache, dict):
                raise ValueError('Chrome profile info cache is not a JSON object')
            entry = cache.setdefault('Default', {})
            if not isinstance(entry, dict):
                raise ValueError('Chrome profile entry is not a JSON object')
            entry['name'] = display_name
            entry['is_using_default_name'] = False
            temporary.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
            temporary.replace(local_state)
        except Exception as exc:
            temporary.unlink(missing_ok=True)
            # Chrome still opens if a profile file cannot be customized; never
            # replace or reset the existing login profile because of a label.
            self.log(f'Không đặt được nhãn Chrome cho {account.get("id", "?")} '
                     f'({type(exc).__name__}); vẫn giữ nguyên profile đăng nhập.')

    async def _capture_account(self, account_id: str, kind: str):
        session = self.sessions.get(account_id)
        if not session or session.page.is_closed():
            raise RuntimeError('Trước tiên mở Chrome của tài khoản đang chọn.')
        page = session.page
        await page.bring_to_front()
        await page.evaluate(CAPTURE_SCRIPT, {'kind':kind})
        self.log(f'[{session.label}] Nhấp vào {kind} trên website (60 giây).')
        deadline = time.monotonic() + 60
        previous_notice = None
        while time.monotonic() < deadline:
            notice = await page.evaluate('() => window.__musePickNotice || null')
            if notice and notice != previous_notice:
                self.log(f'[{session.label}] {notice}')
                previous_notice = notice
            choice = await page.evaluate('() => window.__musePicked || null')
            if choice:
                self.emit('captured', {'kind':kind, 'id': account_id, **choice})
                return
            await asyncio.sleep(0.2)
        try:
            await page.evaluate('() => window.__musePickCleanup?.()')
        except Exception:
            pass
        raise TimeoutError('Hết 60 giây chọn phần tử trên Muse.')

    async def _read_account_usage(self, aid):
        session = self.sessions.get(aid)
        temporary_page = None
        cdp = None
        target_id = None
        usage = ''
        stage = 'kiểm tra Chrome'
        error = ''
        try:
            if session is None or session.page.is_closed():
                error = 'Chrome chưa sẵn sàng'
                return
            for open_page in session.context.pages:
                if open_page.is_closed() or not self._is_muse_usage_page(open_page.url):
                    continue
                usage = await self._visible_usage_text(open_page)
                if usage:
                    break
            if not usage:
                stage = 'mở tab nền'
                cdp = await session.context.new_cdp_session(session.page)
                info = (await cdp.send('Target.getTargetInfo'))['targetInfo']
                params = {'url': 'about:blank', 'background': True}
                if info.get('browserContextId'):
                    params['browserContextId'] = info['browserContextId']
                async with session.context.expect_page(timeout=8000) as created:
                    target_id = (await cdp.send('Target.createTarget', params))['targetId']
                temporary_page = await created.value
                identity = await session.context.new_cdp_session(temporary_page)
                try:
                    actual_id = (await identity.send('Target.getTargetInfo'))['targetInfo']['targetId']
                finally:
                    await identity.detach()
                if actual_id != target_id:
                    raise RuntimeError('Sai tab nền')
                stage = 'tải trang Muse'
                await temporary_page.goto(self.config['url'], wait_until='domcontentloaded', timeout=15000)
                stage = 'tìm Settings'
                settings = temporary_page.get_by_role('button', name=re.compile(r'^(settings|cài đặt)$', re.I))
                settings = settings.or_(temporary_page.get_by_text(re.compile(r'^(settings|cài đặt)$', re.I)))
                settings = settings.and_(temporary_page.locator(':visible')).first
                try:
                    await settings.wait_for(timeout=4000)
                except Exception:
                    account_menu = temporary_page.get_by_role(
                        'button', name=re.compile(r'^(account menu|user menu|profile|profile menu|account|tài khoản)$', re.I))
                    await account_menu.and_(temporary_page.locator(':visible')).first.evaluate(
                        '(el) => el.click()', timeout=4000)
                await self._open_usage_settings(temporary_page, settings)
                stage = 'chờ Settings → General'
                general = temporary_page.get_by_role('button', name='General', exact=True).or_(
                    temporary_page.get_by_role('tab', name='General', exact=True)).or_(
                    temporary_page.get_by_role('link', name='General', exact=True)).or_(
                    temporary_page.get_by_role('menuitem', name='General', exact=True)).or_(
                    temporary_page.get_by_text('General', exact=True))
                general = general.and_(temporary_page.locator(':visible')).first
                general_seen = False
                for attempt in range(30):
                    usage = await self._visible_usage_text(temporary_page)
                    if usage:
                        break
                    if attempt >= 4 and not general_seen and await general.is_visible():
                        general_seen = True
                        await general.evaluate("""el => {
                            const control = el.closest('button,a,[role="button"],[role="tab"],[role="menuitem"]') || el;
                            if (!control.matches('[aria-selected="true"],[aria-current="page"],[aria-pressed="true"]'))
                                control.click();
                        }""", timeout=3000)
                    await asyncio.sleep(0.5)
                if not usage:
                    error = ('General mở nhưng chưa thấy số liệu Usage' if general_seen
                             else 'Không thấy General hoặc số liệu Usage')
        except Exception as exc:
            error = f'Lỗi {stage} ({type(exc).__name__})'
            self.log(f'[{aid}] Usage: {error}.')
        finally:
            if cdp is not None:
                try:
                    if target_id:
                        await cdp.send('Target.closeTarget', {'targetId': target_id})
                except Exception:
                    pass
                finally:
                    try:
                        await cdp.detach()
                    except Exception:
                        pass
            self.emit('account_usage', {'id': aid, 'usage': usage, 'error': error})
        return usage

    @staticmethod
    async def _open_usage_settings(page, trigger):
        # Muse uses a Radix menu. Its trigger opens on pointer down, and the
        # Settings item has a keyboard shortcut in its accessible name.
        await trigger.click(timeout=5000)
        item = page.get_by_role('menuitem', name=re.compile(r'^(settings|cài đặt)(?:\s|$)', re.I))
        general = page.get_by_role('button', name='General', exact=True)
        await item.or_(general).and_(page.locator(':visible')).first.wait_for(timeout=7000)
        if await item.first.is_visible():
            await item.first.click(timeout=5000)

    @staticmethod
    def _is_muse_usage_page(url):
        return re.match(r'^https://(?:www\.)?muse\.ai(?:[/?#]|$)', url, re.I) is not None

    @staticmethod
    async def _visible_usage_text(page):
        for frame in page.frames:
            try:
                visible = await frame.evaluate("() => document.body?.innerText || ''")
            except Exception:
                continue
            visible = re.sub(r'\s+', ' ', visible)
            plans = list(re.finditer(r'\bUsage\b\s+(?=.{0,180}\b(?:plan|limit resets|additional tokens)\b)',
                                     visible, re.I))
            for heading in plans:
                section = re.split(r'\b(?:Upgrade|Language|Appearance)\b',
                                   visible[heading.end():heading.end() + 600], maxsplit=1, flags=re.I)[0]
                percentages = list(re.finditer(r'(\d+(?:[.,]\d+)?)\s*%\s*used\b', section, re.I))
                if not percentages:
                    continue
                extra = re.search(r'\bAdditional tokens\b', section, re.I)
                details = []
                for match in percentages:
                    amount = match[1].replace(',', '.')
                    if extra and match.start() > extra.start():
                        remaining = re.search(
                            r'([\d,.]+\s*[KMBT]?)\s+tokens?\s+left\b',
                            section[match.end():], re.I)
                        detail = f'Token bổ sung: {amount}% đã dùng'
                        if remaining:
                            detail += f' ({remaining[1].strip()} token còn lại)'
                        details.append(detail)
                    else:
                        details.append(f'{amount}% đã dùng')
                reset = re.search(r'\blimit resets(?: on)?\s+(.+?)(?=\s+(?:Additional tokens|\d+(?:[.,]\d+)?\s*%|$)|$)',
                                  section, re.I)
                if reset:
                    details.insert(1, f'Đặt lại: {reset[1].strip()}')
                return ' · '.join(details)
        return ''

    async def _mobile_screenshot(self, request: dict):
        session = self.sessions.get(request['id'])
        if not session or session.page.is_closed():
            self.emit('mobile_screenshot', {**request, 'result': 'Chrome chưa mở trên PC.'})
            return
        try:
            image = await session.page.screenshot(type='png', full_page=False, timeout=12000)
        except Exception as exc:
            image = f'Không chụp được Chrome trên PC ({type(exc).__name__}).'
        self.emit('mobile_screenshot', {**request, 'result': image})

    async def _broadcast_prompt(self, request: dict):
        account = request['account']
        aid = account['id']
        try:
            await self._open_account(account)
        except Exception as exc:
            self.emit('broadcast_prompt', {'id':aid,'ok':False,'message':str(exc)[:500]})
            return
        await self._mobile_send_text({**request,'id':aid,'page':self.sessions[aid].page,
                                      'result_event':'broadcast_prompt'})

    async def _mobile_send_text(self, request: dict):
        """Send a phone-entered message through the configured Muse editor."""
        message = request.get('text', '')
        result = {'tab': request.get('tab', ''), 'request_id': request.get('request_id', '')}
        try:
            session = self.sessions.get(request.get('id'))
            if not session or session.page.is_closed():
                raise RuntimeError('Chrome Muse của tài khoản này chưa mở.')
            if not isinstance(message, str) or not message.strip() or len(message) > 12000:
                raise ValueError('Nội dung gửi trống hoặc vượt quá 12.000 ký tự.')
            selectors = request.get('selectors') or self.config.get('selectors') or {}
            prompt_selector = selectors.get('prompt', '').strip()
            send_selector = selectors.get('generate', '').strip()
            if not prompt_selector or not send_selector:
                raise RuntimeError('Chưa cấu hình selector ô prompt và nút gửi trong app PC.')
            page = session.page
            if request.get('page') is not page:
                raise RuntimeError('Chrome đã đổi trang trong lúc chờ. Hãy kiểm tra chat rồi gửi lại.')
            async with self._composer_lock:
                if session.page is not page or page.is_closed():
                    raise RuntimeError('Trang chat Muse đã thay đổi. Hãy mở lại khung gửi prompt.')
                field = await self._wait_for_prompt_field(page, prompt_selector)
                await field.fill(message, timeout=12000)
                current = await field.evaluate('''el => {
                  if (el.matches('input,textarea')) return el.value;
                  return el.innerText || el.textContent || '';
                }''')
                if current.strip() != message.strip():
                    raise RuntimeError('Ô Muse chưa nhận đúng nội dung đã nhập; chưa bấm gửi.')
                button = await self._wait_for_send_after_fill(page, send_selector)
                await button.click(timeout=12000)
            result.update(ok=True, message='Đã gửi nội dung vào Muse.')
        except Exception as exc:
            result.update(ok=False, message=str(exc)[:500])
        self.emit(request.get('result_event','mobile_send_text'), {**result,'id':request.get('id')})

    async def _wait_for_new_image(self, page, selector, old, timeout_seconds):
        old_urls = {x['src'] for x in old}
        start = time.monotonic()
        last = None
        stable = None
        while time.monotonic() - start < timeout_seconds:
            try:
                current = await self._fingerprints(page, selector)
            except Exception:
                current = []
            newly_seen = {x['src']: x for x in current if x.get('src') and x['src'] not in old_urls}
            if len(newly_seen) > 1:
                # Preserve every candidate for review rather than guessing the first.
                # The browser can mirror images from another concurrently running tab.
                await asyncio.sleep(0.65)
                current = await self._fingerprints(page, selector)
                newly_seen = {x['src']: x for x in current if x.get('src') and x['src'] not in old_urls}
                raise AmbiguousImage(
                    'Có nhiều ảnh mới trong cùng cuộc trò chuyện. Cần chọn thủ công ảnh đúng cho prompt.',
                    list(newly_seen.values()))
            if len(newly_seen) == 1:
                src, candidate = next(iter(newly_seen.items()))
                if last != src:
                    last, stable = src, time.monotonic()
                elif stable and time.monotonic() - stable > 1:
                    return candidate
            else:
                last, stable = None, None
            try:
                body = (await page.locator('body').inner_text(timeout=2000))[:2500].lower()
            except Exception:
                body = ''
            if any(s in body for s in ('verify you are human','captcha','daily limit reached',
                                        'you have reached your limit','quota exceeded','too many requests',
                                        'rate limit','429 too many requests')):
                raise SiteBlocked('Muse báo hạn mức hoặc xác minh. Tạm dừng toàn bộ để xử lý thủ công.')
            await asyncio.sleep(0.5)
        raise AmbiguousImage('Không tìm thấy ảnh MỚI. Không dùng ảnh cũ để gán cho prompt.')

    async def _save_review_candidates(self, page, candidates, output: Path, prompt: str):
        """Save uncertain results in a job-specific quarantine; NEVER mark any as done.

        These may belong to another tab's prompt. User approval is mandatory.
        """
        if not candidates:
            return 0
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
        target = output.parent.parent / 'can_kiem_tra' / f'job_{output.stem}' / stamp
        target.mkdir(parents=True, exist_ok=True)
        evidence = {'job': output.stem, 'prompt_sha256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                    'captured_at': datetime.now(timezone.utc).isoformat(), 'candidates': []}
        for i, candidate in enumerate(candidates, 1):
            item = {'file': f'candidate_{i:02d}.png',
                    'source_hash': hashlib.sha256(candidate.get('src', '').encode()).hexdigest()[:16],
                    'width': candidate.get('width'), 'height': candidate.get('height')}
            try:
                raw = await self._fetch_image_bytes(page, candidate['src'])
                dest = target / item['file']
                await asyncio.to_thread(self._save_png, raw, dest, False)
                item['saved'] = True
            except Exception as exc:
                item['saved'] = False
                item['error'] = str(exc)[:300]
            evidence['candidates'].append(item)
        (target / 'manifest.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
        return sum(c.get('saved', False) for c in evidence['candidates'])

    async def _diagnostic_unknown_image(self, page, sel: dict, output: Path, prompt: str):
        """Save non-secret local debugging evidence when result locator misses an image.

        Do not infer job mapping from a screenshot; never mark a job completed.
        """
        stamp=datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
        folder=output.parent / 'can_kiem_tra' / f'job_{output.stem}' / stamp
        folder.mkdir(parents=True,exist_ok=True)
        info={'reason':'Không nhận diện được ảnh mới sau Send',
              'prompt_sha256':hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
              'time':datetime.now(timezone.utc).isoformat(),
              'url':str(page.url)[:500], 'selectors':sel}
        try:
            info['count_images_matched']=await page.locator(sel['image']).count()
            info['visible_result_fingerprints']=await self._fingerprints(page,sel['image'])
            # Do not write full image URLs or cookies into the diagnosis JSON.
            info['visible_result_fingerprints']=[{
                'src_hash':hashlib.sha256(str(im.get('src','')).encode()).hexdigest()[:18],
                'width':im.get('width'), 'height':im.get('height')}
                for im in info['visible_result_fingerprints']]
        except Exception as exc:
            info['locator_error']=str(exc)[:300]
        (folder/'debug.json').write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf-8')
        try:
            await page.screenshot(path=str(folder/'trang_muse.png'),full_page=False,timeout=5000)
        except Exception:
            pass
        return folder

    def _request_prompt_search(self, aid):
        session = self.sessions.get(aid)
        waits = getattr(self, '_prompt_search_waits', {})
        events = waits.get(session.page, ()) if session else ()
        for event in events:
            event.set()
        self.log(f'[{aid}] ' + ('Đang tìm lại ô prompt / nút Gửi.'
                 if events else 'Chrome hiện không chờ ô prompt hoặc nút Gửi.'))

    async def _wait_for_prompt_control(self, page, selector, *, enabled=False,
                                       attempts=PROMPT_EDITOR_ATTEMPTS):
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        waits = self.__dict__.setdefault('_prompt_search_waits', {})
        retry = asyncio.Event()
        waits.setdefault(page, set()).add(retry)
        label = 'nút Gửi' if enabled else 'ô prompt'
        try:
            for attempt in range(1, attempts + 1):
                if attempt > 1:
                    self.log(f'Đang tìm lại {label} lần {attempt}/{attempts}.')
                deadline = time.monotonic() + PROMPT_EDITOR_TIMEOUT_MS / 1000
                while time.monotonic() < deadline or retry.is_set():
                    if retry.is_set():
                        retry.clear()
                        deadline = time.monotonic() + PROMPT_EDITOR_TIMEOUT_MS / 1000
                    if page.is_closed():
                        raise RuntimeError('Chrome đã đóng trước khi gửi prompt.')
                    control = page.locator(selector).and_(page.locator(':visible')).first
                    try:
                        if await control.count() and (not enabled or await control.is_enabled(timeout=1000)):
                            return control
                    except PlaywrightTimeoutError:
                        pass
                    try:
                        await asyncio.wait_for(retry.wait(), timeout=.25)
                    except asyncio.TimeoutError:
                        pass
            raise RuntimeError(f'Không tìm thấy {label} sau {attempts} lần kiểm tra '
                               f'({PROMPT_EDITOR_TIMEOUT_MS // 1000} giây mỗi lần).')
        finally:
            waits[page].discard(retry)
            if not waits[page]:
                del waits[page]

    async def _wait_for_prompt_field(self, page, selector: str):
        # Only a real, visible input/editor is safe for a full prompt.
        try:
            attempts = 1 if getattr(self, '_automatic_run', False) else PROMPT_EDITOR_ATTEMPTS
            locator = await self._wait_for_prompt_control(page, selector, attempts=attempts)
            editable = await locator.evaluate('''(el) => {
              const t=el.tagName.toLowerCase();
              return t==='textarea' || (t==='input' && !['button','submit','hidden'].includes(el.type)) ||
                     el.isContentEditable || el.getAttribute('role')==='textbox';
            }''')
            if not editable:
                raise ValueError('Ô prompt đã chọn không phải vùng nhập văn bản. Hãy chọn lại Ô nhập prompt trên Muse.')
            return locator
        except ValueError:
            raise
        except Exception as exc:
            raise RuntimeError(
                f'Không thấy Ô nhập prompt ({selector}) trên tab hiện tại. '
                'Hãy kiểm tra đã ở trang tạo ảnh, rồi chọn lại ô nhập prompt. '
                f'Địa chỉ tab: {page.url}'
            ) from exc

    async def _wait_for_send_after_fill(self, page, selector: str):
        return await self._wait_for_prompt_control(page, selector, enabled=True)

    async def _one(self, page, prompt, sel, output, timeout_seconds, crop_16_9, stage=None):
        # v1.6 FIX: do NOT wait for Send before filling the prompt.
        # Some Muse UIs hide/disable the button while the editor is empty.
        field = await self._wait_for_prompt_field(page, sel['prompt'])
        before = await self._fingerprints(page, sel['image'])
        if stage: stage('Đang nhập prompt vào Muse')
        await field.fill(prompt, timeout=12000)
        actual = (await field.input_value() if await field.evaluate('(el) => el.matches("input,textarea")')
                  else await field.inner_text())
        if actual.strip() != prompt.strip():
            raise ValueError('Ô nhập prompt chưa nhận đúng nguyên văn nội dung; không tạo ảnh.')
        if stage: stage('Đã nhập prompt · kiểm tra nút tạo ảnh')
        button = await self._wait_for_send_after_fill(page, sel['generate'])
        if stage: stage('Đã nhập prompt · đang gửi')
        await button.click(timeout=15000)
        if stage: stage('Muse đang tạo ảnh…')
        try:
            result = await self._wait_for_new_image(page, sel['image'], before, timeout_seconds)
        except AmbiguousImage as exc:
            if stage: stage('Nhiều ảnh cùng xuất hiện · lưu để bạn duyệt')
            saved = await self._save_review_candidates(page, exc.candidates, output, prompt)
            if not exc.candidates:
                report=await self._diagnostic_unknown_image(page, sel, output, prompt)
                self.log(f'Ảnh không được nhận diện: đã lưu ảnh chụp/chẩn đoán tại {report}')
            raise AmbiguousImage(
                f'{exc} Đã lưu {saved} ảnh nghi vấn trong can_kiem_tra/job_{output.stem}. '
                'Mở thẻ lỗi trên GridView và chọn ảnh đúng (không tự gán).', exc.candidates) from exc
        # Read only the NEW result from this tab; never click a global download button.
        if stage: stage('Đã có kết quả · đang tải ảnh')
        data = await self._fetch_image_bytes(page, result['src'])
        await asyncio.to_thread(self._save_png, data, output, crop_16_9)
        if stage: stage('Ảnh đã lưu · xác minh')


    async def _probe_account(self, account: dict, selector: str, *, background=False,
                             prompt_attempts=PROMPT_EDITOR_ATTEMPTS) -> tuple[dict, Any | None]:
        """Open its OWN persistent Chrome; accept only a visible editable prompt field.

        This check cannot prove remaining quota; no prompts are sent during probing.
        Failed checks leave the account enabled but excluded from this particular run.
        """
        aid = account['id']
        probe_started = time.monotonic()
        self.log(f'[KHỞI ĐỘNG] {account["label"]}: mở/kiểm tra Chrome...')
        try:
            if account_limit_active(account):
                raise UnreadyAccount('Tài khoản đang chờ giới hạn ngày hoặc đã hết token bổ sung.')
            await self._open_account(account, background=background)
            session = self.sessions.get(aid)
            if not session or session.page.is_closed():
                raise UnreadyAccount('Chrome chưa mở được.')
            page = session.page
            # Blocked challenges and login forms must not be mistaken for readiness.
            url = (page.url or '').lower()
            if re.search(r'/(login|signin|sign-in|auth)(?:[/?#]|$)', url):
                raise UnreadyAccount('Đang ở màn hình đăng nhập; hãy đăng nhập lại.')
            locator = await self._wait_for_prompt_control(page, selector, attempts=prompt_attempts)
            editable = await locator.evaluate("""(el) => {
              const tag = el.tagName.toLowerCase();
              const editor = tag==='textarea' || (tag==='input' && !['button','submit','hidden'].includes(el.type))
                || el.isContentEditable || el.getAttribute('role')==='textbox';
              const readOnly = (tag==='textarea' || tag==='input') && el.readOnly;
              const rect = el.getBoundingClientRect();
              return editor && !el.disabled && !readOnly
                && el.getAttribute('aria-disabled') !== 'true'
                && rect.width > 0 && rect.height > 0;
            }""")
            if not editable:
                raise UnreadyAccount('Ô prompt không thể nhập văn bản.')
            await self._set_window_state(page, 'minimized')
            # Do not use a trial click as a readiness gate: Chrome may be
            # covered by another account window or an overlay even though the
            # visible editor is enabled and fillable. A trial click falsely
            # removed healthy accounts from multi-account runs.
            elapsed = time.monotonic() - probe_started
            self.log(f'[KHỞI ĐỘNG] {account["label"]}: SẴN SÀNG sau {elapsed:.1f}s.')
            self.emit('account', {'id': aid, 'state': 'Sẵn sàng · 1 Chrome / 1 luồng', 'job': ''})
            return account, page
        except Exception as exc:
            # Don't delete or turn off the profile: login/modals/site changes can be temporary.
            reason = str(exc).splitlines()[0][:145]
            self.emit('account', {'id': aid, 'state': 'Cần kiểm tra đăng nhập / ô prompt', 'job': ''})
            self.log(f'[KHỞI ĐỘNG] {account["label"]}: KHÔNG SẴN SÀNG sau {time.monotonic() - probe_started:.1f}s: {reason}. Không xóa phiên Chrome.')
            return account, None

    async def _ready_workers(self, accounts: list[dict], *, background=False, batch_size=4,
                             on_ready=None):
        """Automatic non-destructive check: 1 independent Chrome per usable account."""
        slots = allocate_workers(accounts)
        if not slots:
            raise ValueError('Chưa có tài khoản Muse đang bật; hãy thêm/bật tài khoản.')
        selector = (self.config.get('selectors') or {}).get('prompt', '').strip()
        if not selector:
            raise ValueError('Chưa chọn Ô nhập prompt trên Muse để kiểm tra tài khoản.')
        # Start Playwright ONCE before concurrent Chrome launches to avoid a driver race.
        if not getattr(self, 'playwright', None) and any(
                a.get('enabled', True) and (a['id'] not in self.sessions or self.sessions[a['id']].page.is_closed())
                for a in accounts):
            from playwright.async_api import async_playwright
            self.playwright = await async_playwright().start()
        # Probes are parallel: many Chrome windows, but exactly one per account.
        start_probe = time.monotonic()
        self.emit('startup_phase', f'Đang kiểm tra {len(slots)} tài khoản/Chrome...')
        enabled = [a for a in accounts if a.get('enabled', True)]
        batch_size = max(1, batch_size)
        ready = []
        slots_by_id = {slot['account_id']: slot for slot in slots}

        async def probe(account, position=0):
            if position:
                await asyncio.sleep(position * 0.5)   # stagger Chrome launches
            result = await self._probe_account(
                account, selector, background=background, prompt_attempts=1)
            _, page = result
            if page is not None and on_ready is not None:
                on_ready(slots_by_id[account['id']], page)
            return result

        for offset in range(0, len(enabled), batch_size):
            if self.stop_event.is_set() or self._pause_is_requested():
                break
            batch = enabled[offset:offset + batch_size]
            self.log(f'[KHỞI ĐỘNG] Kiểm tra nhóm {offset + 1}–{offset + len(batch)}/{len(enabled)} · {len(batch)} Chrome.')
            ready.extend(await asyncio.gather(*(probe(account, i) for i, account in enumerate(batch))))
        by_id = {a['id']:page for a,page in ready if page is not None}
        workers = [(slot, by_id[slot['account_id']]) for slot in slots
                   if slot['account_id'] in by_id]
        self.prepared_signature = tuple(slot['account_id'] for slot, _ in workers)
        self.log(f'[KHỞI ĐỘNG] Kiểm tra Chrome hoàn tất sau {time.monotonic() - start_probe:.1f}s; {len(workers)}/{len(slots)} sẵn sàng.')
        self.emit('prepared', {
            'limit': len(workers), 'checked': len(slots),
            'slots': [slot for slot, _ in workers],
            'counts': {slot['account_id']: 1 for slot, _ in workers}
        })
        self.log(f'Sẵn sàng {len(workers)}/{len(slots)} tài khoản: '
                 'mỗi tài khoản một Chrome, không dùng thêm tab trong cùng tài khoản.')
        return workers

    async def _check_ready_accounts(self, accounts: list[dict]):
        return await self._ready_workers(accounts)

    async def _prepare_worker_tabs(self, accounts: list[dict], parallelism: int | None = None):
        """Backwards-compatible entry point, with NO extra tabs created."""
        return await self._ready_workers(accounts)

    async def _chat_surface_state(self, page) -> dict:
        """Inspect the active conversation, not media in Chats/sidebar/history.

        Muse can preserve a <video> preview in its navigation sidebar after
        switching to a new conversation. A global document-wide video count
        falsely classified that as an old conversation in v1.3.3.
        """
        return await page.evaluate("""() => {
          const root = document.querySelector('main,[role="main"]') || document.body;
          const nav = 'nav,aside,[role="navigation"],[role="complementary"]';
          const withinChat = (e) => !e.closest(nav);
          const replies = [...root.querySelectorAll('[data-message-item][data-message-role="assistant"]')].filter(withinChat);
          const videos = [...root.querySelectorAll('video')].filter(withinChat);
          return {replies: replies.length, videos: videos.length};
        }""")

    @staticmethod
    def _is_empty_chat_state(state) -> bool:
        return int(state.get('replies',0)) == 0 and int(state.get('videos',0)) == 0

    async def _verify_fresh_muse_chat(self, page) -> None:
        """Use *verified* New Chat, retrying other explicitly named controls.

        A captured CSS selector may point at a wrapper div. Clicking that div
        does not necessarily open a new conversation: v1.3.3 clicked once and
        then stopped. Here each candidate must actually clean the chat; if the
        user's selector does not work, only well-labelled New Chat controls are
        tried. Never send a prompt while an old conversation is visible.
        """
        import re as _re
        async def clean_twice():
            first = await self._chat_surface_state(page)
            if not self._is_empty_chat_state(first):
                return False
            await asyncio.sleep(0.4)
            second = await self._chat_surface_state(page)
            return self._is_empty_chat_state(second)

        if await clean_twice():
            self.log('[TIẾP TỤC] Đã xác nhận chat hiện tại trống; không cần bấm New Chat.')
            return
        selected = ((getattr(self,'config',{}) or {}).get('selectors') or {}).get('new_chat','').strip()
        names = _re.compile(r'(new\s*(chat|conversation)|start\s*(new\s*)?chat|'
                            r'create\s*(chat|conversation)|tạo.*(chat|trò chuyện).*mới|'
                            r'cuộc trò chuyện mới|新しいチャット)', _re.I)
        candidates = []
        if selected:
            try:
                candidates.append(('selector được chọn', page.locator(selected)))
            except Exception:
                pass
        candidates += [
            ('nút New Chat', page.get_by_role('button', name=names)),
            ('liên kết New Chat', page.get_by_role('link', name=names)),
            ('nút có nhãn New Chat', page.locator(
                'button[aria-label*="new chat" i],a[aria-label*="new chat" i],'
                'button[title*="new chat" i],button[title*="new conversation" i]')),
            ('biểu tượng tạo chat', page.locator(
                'button:has(svg.lucide-square-pen),button:has(svg.lucide-message-square-plus),'
                'button:has(svg[data-lucide="square-pen"]),'
                'button:has(svg[data-lucide="message-square-plus"])')),
        ]
        tried = []
        for label,loc in candidates:
            try:
                btn = await self._only_visible(loc)
                if btn is None:
                    continue
                await btn.click(timeout=6000)
                tried.append(label)
                for _ in range(8):
                    if await clean_twice():
                        self.log(f'[TIẾP TỤC] Mở chat MỚI sạch thành công bằng {label}; đã xác minh không còn phản hồi cũ trong khung chat.')
                        return
                    await asyncio.sleep(0.35)
                state = await self._chat_surface_state(page)
                self.log(f'[TIẾP TỤC] {label} chưa mở được chat trống (replies={state.get("replies",0)}, videos={state.get("videos",0)}); thử cách khác.')
            except Exception as exc:
                self.log(f'[TIẾP TỤC] Không dùng được {label}: {type(exc).__name__}.')
        state = await self._chat_surface_state(page)
        raise UnreadyAccount(
            'New Chat chưa tạo được hội thoại trống. Selector đang chọn có thể là khung DIV không hoạt động. '
            f'Đã thử {", ".join(tried) or "không có nút hợp lệ"}; '
            f'khung chat còn {state.get("replies",0)} phản hồi, {state.get("videos",0)} video. '
            'Không gửi prompt để tránh gán nhầm. Trong Chrome Muse hãy tự mở một chat MỚI thật sự '
            'và chọn lại đúng nút New Chat ở CÀI ĐẶT CHUNG (không chọn nút Chats/danh sách chat).')

    async def _fresh_page_for_recovery(self, account: dict, old_page, prompt_selector: str):
        """Isolate delayed results from the previous conversation before reusing a lane.

        Do not reuse the old page: an old response can arrive *after* the timeout
        and be incorrectly attributed to a different prompt. The new page must
        be an empty chat with an editable composer. If Muse restores a previous
        conversation, refuse to send and retry the preflight after cooldown.
        """
        aid = account['id']
        session = self.sessions.get(aid)
        # An operator may already have opened New Chat manually on the
        # persistent Chrome. v1.3.3 ignored that page, created another tab at
        # muse.ai and often restored the *old* conversation again. Reuse the
        # operator's verified empty chat when available. A page with any old
        # assistant reply/video in the main conversation remains disallowed.
        if old_page is not None:
            try:
                if not old_page.is_closed():
                    editor = old_page.locator(prompt_selector).first
                    if await editor.is_visible():
                        state1 = await self._chat_surface_state(old_page)
                        await asyncio.sleep(0.9)
                        state2 = await self._chat_surface_state(old_page)
                        if (self._is_empty_chat_state(state1) and
                                self._is_empty_chat_state(state2)):
                            self.log('[TIẾP TỤC] Chrome đang ở chat trống do người dùng mở; '
                                     'dùng trực tiếp trang này, không mở lại lịch sử cũ.')
                            return old_page
            except Exception:
                pass
        if session is None or session.context is None:
            # A closed browser is reopened using its original persistent profile.
            await self._open_account(account, background=True)
            session = self.sessions.get(aid)
        context = session.context
        try:
            new_page = await context.new_page()
        except Exception:
            # Chrome may have been closed by the OS/user during rendering.
            # Reopen the same account/profile, never allocate another account.
            self.sessions.pop(aid, None)
            try:
                await context.close()
            except Exception:
                pass
            await self._open_account(account, background=True)
            session = self.sessions[aid]
            new_page = await session.context.new_page()
        try:
            await new_page.goto(self.config.get('url', DEFAULT_URL),
                                wait_until='domcontentloaded', timeout=60000)
            editor = new_page.locator(prompt_selector).first
            await editor.wait_for(state='visible', timeout=12000)
            editable = await editor.evaluate("""el => {
                const tag = el.tagName.toLowerCase();
                return !el.disabled && el.getAttribute('aria-disabled') !== 'true' &&
                  (tag === 'textarea' || (tag === 'input' && el.type !== 'hidden') ||
                   el.isContentEditable || el.getAttribute('role') === 'textbox');
            }""")
            if not editable:
                raise UnreadyAccount('Ô nhập prompt chưa sẵn sàng.')
            # Wait for asynchronous restoration of old messages. If Muse
            # restores a conversation, use its explicit New Chat UI instead
            # of silently waiting / sending into the old one.
            await asyncio.sleep(2)
            await self._verify_fresh_muse_chat(new_page)
            # React may remount the previous chat just after the New Chat click.
            # One more delayed verification avoids resuming into a stale reply.
            await asyncio.sleep(1.2)
            if not self._is_empty_chat_state(await self._chat_surface_state(new_page)):
                raise UnreadyAccount('Muse nạp lại video của cuộc chat cũ sau khi mở New Chat. '
                                     'Không gửi prompt; hãy mở chat mới trên Chrome và dùng Tiếp tục.')
            await editor.wait_for(state='visible', timeout=12000)
            # If the old page had an explicit conversation URL, don't reuse it.
            if (old_page is not None and new_page.url == old_page.url and
                    re.search(r'/(chat|conversation|thread)/[^/]+', new_page.url, re.I)):
                raise UnreadyAccount('Chrome vẫn ở cuộc trò chuyện cũ sau khi mở lại.')
            session.page = new_page
            if old_page is not None and old_page is not new_page:
                try:
                    if not old_page.is_closed():
                        await old_page.close()
                except Exception:
                    pass
            return new_page
        except BaseException:
            try:
                await new_page.close()
            except Exception:
                pass
            raise

    async def _isolate_resume_history(self, account: dict, page, prompt_selector: str,
                                      tab_name: str, job_id: int):
        """Resume in the SAME Muse conversation; never require New Chat.

        At send-time, _one_video independently snapshots existing reply/media
        and only accepts results added after the active prompt. A stale or
        ambiguous reply is not attributed to this job. This avoids blocking
        legitimate resumes when Muse only exposes Side chats / an old history.
        """
        if not hasattr(page, 'locator'):
            return page  # Browser-free unit-test lane.
        self.log(f'[TIẾP TỤC] Tab {tab_name}: giữ nguyên chat Muse đang mở; '
                 f'không yêu cầu New Chat. Chuẩn bị gửi lại cảnh #{job_id:03d}.')
        self.emit('batch_job_phase', {
            'name': tab_name, 'job_id': job_id, 'account': account['id'],
            'phase': 'TIẾP TỤC · bỏ qua lịch sử cũ, chuẩn bị gửi prompt mới'
        })
        # A long conversation may still be restoring older messages; allow the
        # DOM to settle before _one_video takes its pre-send baseline.
        field = await self._wait_for_prompt_field(page, prompt_selector)
        if not await field.is_visible():
            raise UnreadyAccount('Không tìm thấy ô nhập prompt hiện tại trong Chrome Muse.')
        await asyncio.sleep(0.6)
        return page

    async def _recover_suspended_worker(self, account: dict, old_page, selector: str,
                                        still_unfinished: Callable[[], bool]):
        """Retry a suspended lane every 300s ONLY while work remains in this run.

        Does not submit a job. A job previously submitted but never confirmed is
        left failed for the existing *one* folder retry round; no unlimited
        prompt resubmissions. Closing the batch or pressing Stop cancels recovery.
        """
        aid = account['id']
        label = account.get('label', aid)
        delay = max(0., float(getattr(self, 'recovery_delay_seconds', CHROME_RECOVERY_DELAY_SECONDS)))
        while not self.stop_event.is_set() and still_unfinished():
            deadline = time.monotonic() + delay
            self.log(f'[{label}] Luồng tạm dừng. Còn prompt chưa hoàn thành; thử khởi động lại sau {int(delay)} giây.')
            while not self.stop_event.is_set() and still_unfinished():
                # CRITICAL: the v1.2 RESET button only signalled reset_event,
                # while this five-minute recovery loop ignored that signal.
                # Consequently the GUI never received action_finished and the
                # prompt appeared not to be resent. Interrupt in <= 0.6s.
                self._assert_no_manual_reset()
                remaining = max(0, deadline - time.monotonic())
                if remaining <= 0:
                    break
                self.emit('account', {'id': aid, 'state': f'Tạm dừng · tự mở lại sau {int(remaining + .999)}s', 'job': ''})
                await self._resettable_await(asyncio.sleep(min(10, remaining)))
            self._assert_no_manual_reset()
            if self.stop_event.is_set() or not still_unfinished():
                self.emit('account', {'id': aid, 'state': 'Đã kết thúc · không tự mở lại', 'job': ''})
                return None
            self.emit('account', {'id': aid, 'state': 'Đang kiểm tra để mở lại Chrome', 'job': ''})
            try:
                # Close the failed Chrome and open a brand-new one for this account.
                fresh = None
                try:
                    # Close quietly: _close_account() would emit 'account_closed', which
                    # the UI treats as the user closing Chrome and PAUSEs the tab.
                    stale = self.sessions.pop(aid, None)
                    self.extra_tabs.pop(aid, None)
                    self.prepared_signature = ()
                    if stale is not None:
                        try:
                            await stale.context.close()
                        except Exception:
                            pass
                    _, fresh = await self._resettable_await(
                        self._probe_account(account, selector))
                except ResetRequested:
                    raise
                except Exception as exc:
                    self.log(f'[{label}] Không mở được Chrome mới: {str(exc).splitlines()[0][:160]}')
                if fresh is None:
                    raise UnreadyAccount('Chrome mới chưa sẵn sàng.')
                page = await self._resettable_await(
                    self._isolate_resume_history(account, fresh, selector, label, 0))
                self.log(f'[{label}] Đã kiểm tra lại Chrome sau thời gian nghỉ; chỉ nhận phản hồi mới sau Send.')
                self.emit('account', {'id': aid, 'state': 'Đã khôi phục · 1 Chrome / 1 luồng', 'job': ''})
                return page
            except ResetRequested:
                raise
            except Exception as exc:
                self.log(f'[{label}] Chưa mở lại an toàn: {str(exc).splitlines()[0][:200]}. '
                         'Thử mở Chrome mới lại sau vài giây nếu vẫn còn prompt.')
        return None

    async def _chain_browser(self, accounts: list[dict]):
        """Only ONE usable Chrome is probed/opened and ever assigned chain jobs."""
        editor = (self.config.get('selectors') or {}).get('prompt', '').strip()
        for a in accounts:
            if not a.get('enabled', True):
                continue
            _, page = await self._probe_account(a, editor)
            if page is not None:
                self.emit('threads', {'active': 0, 'limit': 1})
                self.log(f'[NỐI CẢNH] Chỉ dùng Chrome {a["label"]} cho toàn bộ chuỗi.')
                return a, page
        raise RuntimeError('Không có Chrome Muse nào sẵn sàng cho chuỗi video.')

    async def _chain_clip(self, journal: JobJournal, idx: int, account: dict, page,
                          options: RunOptions, reference):
        """Never advance to the next clip without verified MP4 AND last frame."""
        aid = account['id']
        selected_ref = validate_reference_image(reference) if reference is not None else None
        self.emit('account', {'id': aid, 'state': 'NỐI CẢNH · 1 Chrome', 'job': str(idx + 1)})
        self.emit('threads', {'active': 1, 'limit': 1})
        sel = dict(self.config.get('selectors') or {})
        for attempt in range(1 + min(1, options.max_retries)):
            if self.stop_event.is_set() or self._pause_is_requested():
                return None, page
            journal.mark(idx, 'running', account=aid, increment=True,
                         folder_round=1 if attempt == 0 else 2)
            submitted = [False]
            def stage(phase):
                if phase.startswith('Đã gửi prompt VIDEO'):
                    submitted[0] = True
                self.emit('job_phase', {'job_id': idx+1, 'account': aid, 'phase': phase})
                self.emit('batch_job_phase', {'name': options.file_path.stem,
                           'job_id': idx+1, 'account': aid, 'phase': phase})
            try:
                await self._one_video(page, journal.prompts[idx], sel, journal.image_path(idx),
                                      options.timeout_seconds, stage=stage, reference_image=selected_ref)
                # Persist provenance and checksum in ONE durable commit.
                journal.status[idx]['chain_mode'] = True
                if options.allow_previous_nonchain and idx > 0 and not journal.status[idx-1].get('chain_mode'):
                    # Durable marker: a user-requested transfer started from a
                    # previously saved non-chain MP4. Preserve for future resumes.
                    journal.status[idx]['transfer_from_pause'] = True
                journal.status[idx]['reference_sha256'] = (digest_file(selected_ref) if selected_ref else '')
                journal.mark(idx, 'done', account=aid)
                self.emit('account_ok', {'id': aid})
                try:
                    self.log(f'[NỐI CẢNH] Đã lưu {journal.image_path(idx).name}; đang lấy frame cuối (FFmpeg chỉ đọc đoạn cuối MP4).')
                    self.emit('job_phase', {'job_id': idx+1, 'account': aid,
                        'phase': 'MP4 đã lưu · đang lấy frame cuối để tạo video kế tiếp'})
                    self.emit('batch_job_phase', {'name': options.file_path.stem,
                        'job_id': idx+1, 'account': aid,
                        'phase': 'MP4 đã lưu · đang lấy frame cuối'})
                    extraction_start = time.monotonic()
                    frame = await asyncio.to_thread(extract_last_frame, journal.image_path(idx),
                        journal.folder / '_frames' / f'{idx+1:0{journal.width}d}_last.png')
                    await asyncio.to_thread(persist_frame_provenance, frame, journal.image_path(idx),
                                            journal.status[idx]['image_sha256'])
                    self.log(f'[NỐI CẢNH] Lấy frame cuối thành công sau {time.monotonic()-extraction_start:.1f}s; đã ghi nguồn MP4 và checksum frame.')
                except Exception as frame_exc:
                    # The MP4 is ALREADY committed. Do not render it again.
                    # Expose this distinct phase instead of silently stalling.
                    reason = str(frame_exc)
                    self.emit('error_detail', f'FRAME_EXTRACTION_FAILED tab={options.file_path.stem} job_id={idx+1}\n' + traceback.format_exc())
                    self.log('[LỖI FRAME CUỐI] MP4 đã lưu, nhưng chưa thể gửi prompt kế tiếp: '
                             + reason + '. Giữ nguyên MP4; dùng Tiếp tục để khôi phục frame.')
                    self.emit('job_phase', {'job_id': idx+1, 'account': aid,
                        'phase': 'LỖI TRÍCH FRAME CUỐI · xem Nhật ký; MP4 đã lưu'})
                    self.emit('batch_job_phase', {'name': options.file_path.stem,
                        'job_id': idx+1, 'account': aid,
                        'phase': 'LỖI FRAME · MP4 đã lưu · ' + reason[:125]})
                    return None, page
                self.emit('batch_progress', {'name':options.file_path.stem,
                           'done': journal.progress()[0], 'total':len(journal.prompts)})
                self.emit('progress', journal.progress())
                self.log(f'[NỐI CẢNH] Video {journal.image_path(idx).name} xong; frame cuối {frame.name} đã sẵn sàng.')
                return frame, page
            except PauseRequested:
                journal.mark(idx, 'pending', account=aid,
                    error='PAUSE ngay: cảnh này chưa có MP4 được xác minh; '
                          'video cũ trên Muse có thể còn đang tạo.')
                self.log(f'[PAUSE] Ngắt ngay cảnh #{idx+1:03d}; không đợi render, '
                         'không chuyển sang prompt tiếp theo trong Chrome cũ.')
                return None, page
            except ResetRequested:
                journal.mark(idx, 'pending', account=aid,
                             error='Đã yêu cầu RESET: chờ đối chiếu MP4 và frame trước khi tạo lại.')
                self.log(f'[RESET] Đã ngắt cảnh #{idx+1:03d}; giữ nguyên video đã hoàn thành.')
                self.emit('batch_job_phase', {'name': options.file_path.stem,
                    'job_id': idx+1, 'account': aid,
                    'phase': 'RESET · chờ kiểm tra MP4/frame và gửi lại'})
                return None, page
            except SiteBlocked as exc:
                if str(exc).startswith('Muse báo giới hạn ngày:'):
                    self.emit('daily_limit', {'id': aid, 'until': time.time() + 86400})
                self.stop_event.set()
                raise
            except VideoAttributionError as exc:
                # A result may already exist on Muse; do not automatically
                # resubmit and create a second result for this same scene.
                journal.mark(idx, 'failed', account=aid, error=str(exc))
                self.emit('account_error', {'id': aid, 'error': str(exc)})
                self.emit('error_detail', f'VIDEO_REQUIRES_REVIEW tab={options.file_path.stem} job_id={idx+1}\n' + traceback.format_exc())
                self.log(f'[CẦN KIỂM TRA VIDEO] #{idx+1:03d}: {exc}. '
                         'Không tự gửi lại; hãy tải/xác minh video trên Muse, hoặc RESET có xác nhận.')
                self.emit('batch_job_phase', {'name': options.file_path.stem,
                    'job_id': idx+1, 'account': aid,
                    'phase': 'CẦN KIỂM TRA · có thể Muse đã tạo video'})
                return None, page
            except Exception as exc:
                journal.mark(idx, 'failed', account=aid, error=str(exc))
                self.emit('account_error', {'id': aid, 'error': str(exc)})
                self.emit('error_detail', f'CHAIN_VIDEO_FAILED tab={options.file_path.stem} job_id={idx+1}\n' + traceback.format_exc())
                self.log(f'[NỐI CẢNH] Prompt #{idx+1:03d} lỗi: {exc}')
                if self._pause_is_requested():
                    self.log('[PAUSE] Cảnh gặp lỗi khi yêu cầu tạm dừng: không tự retry, '
                             'cần xem lại kết quả Muse trước khi tiếp tục.')
                    return None, page
                if options.max_retries == 0:
                    return None, page
                if submitted[0] and not self.stop_event.is_set():
                    # An old video could arrive late in this chat. Resume only in
                    # a fresh verified empty chat after the 5-minute cooldown.
                    try:
                        new_page = await self._recover_suspended_worker(
                            account, page, sel['prompt'],
                            lambda: not self.stop_event.is_set())
                    except ResetRequested:
                        journal.mark(idx, 'pending', account=aid,
                            error='RESET đã ngắt chờ hồi phục 5 phút; sẽ đối chiếu frame và gửi lại prompt.')
                        self.log(f'[RESET] Đã hủy cooldown 5 phút của cảnh #{idx+1:03d}; '
                                 'chờ bàn giao Chrome cho lượt RESET.')
                        self.emit('batch_job_phase', {'name': options.file_path.stem,
                            'job_id': idx+1, 'account': aid,
                            'phase': 'RESET · đã hủy chờ 5 phút · sẵn sàng gửi lại prompt'})
                        return None, page
                    if new_page is None:
                        break
                    page = new_page
                if attempt == 0 and not self.stop_event.is_set():
                    self.log('[NỐI CẢNH] Thử lại prompt hiện tại đúng một lần; chưa chuyển cảnh.')
        return None, page

    def _pause_is_requested(self) -> bool:
        flag = getattr(self, 'pause_now', None)
        return bool(flag is not None and flag.is_set())

    async def _sleep_between_prompts(self, seconds: float):
        """Stop waiting promptly once the operator requests a safe PAUSE."""
        until = time.monotonic() + max(0, seconds)
        while (time.monotonic() < until and not self.stop_event.is_set()
               and not self._pause_is_requested()):
            await asyncio.sleep(min(.15, max(0, until - time.monotonic())))

    async def _run_video_chain_single(self, opts: RunOptions, accounts: list[dict], test_only: bool):
        self.stop_event.clear()
        journal = JobJournal(opts)
        assert_chain_compatible(journal,
            allow_previous_nonchain=opts.allow_previous_nonchain)
        first_pending = next((i for i,s in enumerate(journal.status) if s['state'] != 'done'), None)
        if first_pending is None:
            self.emit('completed', {'done':len(journal.prompts),'total':len(journal.prompts),'folder':str(journal.folder)})
            return
        # Preflight *before* opening Chrome: if scene 001.mp4 is saved but its
        # final PNG is missing, rebuild just the PNG and then continue at scene 002.
        # This is deliberately asynchronous so other TXT tabs keep running.
        reference = None
        if first_pending:
            previous = first_pending - 1
            self.log(f'[TIẾP TỤC] Kiểm tra frame nối cảnh #{previous+1:03d} trước prompt #{first_pending+1:03d}… (FFmpeg nhanh + dự phòng)')
            self.emit('job_phase', {'job_id':first_pending+1, 'account':'',
                'phase':f'Đang kiểm tra frame cuối #{previous+1:03d} trước khi tiếp tục…'})
            self.emit('batch_job_phase', {'name': opts.file_path.stem,
                'job_id':first_pending+1, 'account':'',
                'phase':f'Kiểm tra/trích frame cuối #{previous+1:03d}'})
            start_frame = time.monotonic()
            try:
                reference, regenerated = await asyncio.to_thread(
                    ensure_previous_frame, journal, first_pending,
                    allow_previous_nonchain=opts.allow_previous_nonchain)
            except Exception as exc:
                reason = ('Không thể lấy frame cuối từ MP4 đã lưu: ' + str(exc) +
                          '. Giữ nguyên MP4; kiểm tra FFmpeg và bấm Tiếp tục lần nữa.')
                self.log('[TIẾP TỤC] ' + reason)
                # Frame extraction is LOCAL, not a Muse/browser problem. Do not
                # emit a generic account-error event that would retire Chrome.
                self.emit('batch_blocked', {'name':opts.file_path.stem, 'reason':reason})
                self.emit('completed', {'done':journal.progress()[0],
                    'total':len(journal.prompts), 'folder':str(journal.folder)})
                return
            self.log(f'[TIẾP TỤC] ' + ('Đã trích lại' if regenerated else 'Đã có') +
                     f' frame #{previous+1:03d} ({time.monotonic()-start_frame:.1f}s); '
                     f'giữ nguyên {journal.image_path(previous).name}, tiếp tục prompt #{first_pending+1:03d}.')
        elif opts.reference_root:
            reference = reference_for_job(Path(opts.reference_root), opts.file_path.stem,
                                          0, opts.reference_image, journal.width)
        elif opts.reference_image:
            reference = validate_reference_image(opts.reference_image)
        # Never send a new prompt until the *correct* previous frame is ready.
        account, page = await self._chain_browser(accounts)
        # Resume uses the existing chat. _one_video takes a fresh pre-Send
        # snapshot and ignores previously present videos/messages. A result
        # that cannot be attributed to this Send stays unconfirmed.
        if first_pending > 0 and not getattr(self, 'reset_requires_fresh_chat', False):
            try:
                page = await self._isolate_resume_history(
                    account, page, self.config['selectors']['prompt'],
                    opts.file_path.stem, first_pending + 1)
            except UnreadyAccount as exc:
                reason = ('Không thể tiếp tục: ' + str(exc) + ' '
                          'Kiểm tra Chrome Muse và ô nhập prompt rồi thử lại.')
                self.log('[TIẾP TỤC] ' + reason)
                self.emit('batch_blocked', {'name':opts.file_path.stem, 'reason':reason})
                self.emit('completed', {'done':journal.progress()[0],
                    'total':len(journal.prompts), 'folder':str(journal.folder)})
                return
        if getattr(self, 'reset_requires_fresh_chat', False):
            self.log('[RESET] Tiếp tục ngay trong chat Muse hiện tại. '
                     'Đã ghi nhận video cũ; chỉ nhận phản hồi mới phát sinh sau lần gửi.')
            self.emit('batch_job_phase', {'name': opts.file_path.stem,
                'job_id':first_pending+1, 'account': account['id'],
                'phase':'RESET · giữ chat hiện tại, chuẩn bị gửi lại prompt'})
            page = await self._isolate_resume_history(account, page,
                self.config['selectors']['prompt'], opts.file_path.stem,
                first_pending + 1)
            self.reset_requires_fresh_chat = False
        if hasattr(self, 'reset_event'):
            self.reset_event.clear()
        upto = min(len(journal.prompts), first_pending+1) if test_only else len(journal.prompts)
        for i in range(first_pending, upto):
            if self.stop_event.is_set() or self._pause_is_requested(): break
            frame,page = await self._chain_clip(journal, i, account, page, opts, reference)
            if frame is None:
                self.emit('batch_blocked', {'name':opts.file_path.stem, 'reason':'Chuỗi tạm dừng vì video chưa xác minh; không chuyển prompt tiếp.'})
                break
            reference = frame
            if i+1 < upto and opts.pause_seconds:
                self.emit('job_phase', {'job_id': i+1, 'account': account['id'],
                    'phase': f'Frame sẵn sàng · nghỉ {opts.pause_seconds:g}s trước prompt #{i+2:03d}'})
                await self._sleep_between_prompts(opts.pause_seconds)
        self.emit('completed', {'done': journal.progress()[0], 'total':len(journal.prompts),'folder':str(journal.folder)})

    async def _run_video_chain_folder(self, data: dict):
        """A -> B in a SINGLE Chrome, including frame continuity across TXT files."""
        root = Path(data['source_root']).expanduser().resolve()
        template: RunOptions = data['options']
        accounts = data['accounts']
        self.stop_event.clear()
        account, page = await self._chain_browser(accounts)
        processed: set[str] = set()
        reference = None
        initial_used = False
        while not self.stop_event.is_set():
            items = discover(root, 'video')
            self.emit('batch_discovered', [status_for(it) for it in items])
            next_items = [it for it in items if it.name.casefold() not in processed]
            if not next_items: break
            item = next_items[0]
            opts = RunOptions(file_path=item.source, output_root=item.output, direct_folder=True,
                  media_type='video', chain_last_frame=True, reference_image=template.reference_image,
                  reference_root=str(root), timeout_seconds=template.timeout_seconds,
                  pause_seconds=template.pause_seconds, max_retries=1)
            journal = JobJournal(opts)
            assert_chain_compatible(journal)
            first = next((i for i,s in enumerate(journal.status) if s['state'] != 'done'), None)
            if first is None:
                # Complete previous file still provides the first frame of the next.
                reference = await asyncio.to_thread(extract_last_frame, journal.image_path(len(journal.prompts)-1),
                    journal.folder/'_frames'/f'{len(journal.prompts):0{journal.width}d}_last.png')
                initial_used = True
                self.emit('batch_file_done', {'name': item.name, 'done':len(journal.prompts),
                          'total':len(journal.prompts), 'failed':0, 'retried':0})
                processed.add(item.name.casefold())
                continue
            if first > 0:
                # Resume chain at exact saved point within same file.
                reference = await asyncio.to_thread(extract_last_frame, journal.image_path(first-1),
                              journal.folder/'_frames'/f'{first:0{journal.width}d}_last.png')
                initial_used = True
            elif not initial_used:
                reference = reference_for_job(root, item.name, 0, template.reference_image, journal.width)
                initial_used = True
            self.emit('batch_started', {'name':item.name, 'total':item.total})
            self.log(f'[NỐI CẢNH] {item.source.name}: bắt đầu từ #{first+1:03d}. Một Chrome duy nhất.')
            for i in range(first, len(journal.prompts)):
                if self.stop_event.is_set(): break
                frame, page = await self._chain_clip(journal, i, account, page, opts, reference)
                if frame is None:
                    self.emit('batch_blocked', {'name':item.name, 'reason':
                        f'Chuỗi dừng tại prompt #{i+1:03d}; MP4 hoặc frame cuối chưa được xác minh. '
                        'Hãy dùng Tiếp tục phần còn thiếu sau khi xử lý.'})
                    self.emit('batch_finished', {'stopped':True,'processed':len(processed)})
                    return
                reference = frame
                if opts.pause_seconds and not self.stop_event.is_set():
                    await asyncio.sleep(opts.pause_seconds)
            if self.stop_event.is_set(): break
            # Don't accept mid-run TXT mutations or infer story order from files gone missing.
            changed = {it.name:it for it in discover(root,'video')}.get(item.name)
            if changed is None or changed.digest != item.digest:
                self.emit('batch_blocked', {'name':item.name, 'reason':'TXT thay đổi trong lúc nối cảnh. Dừng để tránh nhầm thứ tự.'})
                self.emit('batch_finished', {'stopped':True,'processed':len(processed)})
                return
            summary = write_batch_result(journal, retry_total=sum(s['attempts']>1 for s in journal.status))
            self.emit('batch_file_done', {'name':item.name, 'done':summary['done'],
                      'total':item.total, 'failed':summary['failed'], 'retried':summary.get('retry_total',0)})
            processed.add(item.name.casefold())
        self.emit('batch_discovered', [status_for(it) for it in discover(root,'video')])
        self.emit('batch_finished', {'stopped':self.stop_event.is_set(),'processed':len(processed)})

    async def _run_multi(self, opts: RunOptions, accounts: list[dict], test_only: bool,
                         *, selected_indices: list[int] | None = None,
                         folder_round: int | None = None,
                         excluded_accounts: set[str] | None = None):
        """Run, then audit verified MP4 count and make one final missing-only pass."""
        result = await self._run_multi_once(opts, accounts, test_only,
            selected_indices=selected_indices, folder_round=folder_round,
            excluded_accounts=excluded_accounts)
        # Folder Batch already owns its two bounded rounds. The UI's per-tab
        # runs use this final pass so chain mode also retries missing clips.
        automatic = getattr(self,'_automatic_run',False)
        if (test_only or not opts.direct_folder or folder_round is not None
                or self.stop_event.is_set() or self._pause_is_requested()):
            return result
        for attempt in range(1, 4):
            if self.stop_event.is_set() or self._pause_is_requested():
                return result
            journal = JobJournal(opts)
            missing = journal.pending_indices()
            if not missing:
                return result
            retry_accounts = accounts
            if automatic:
                retry_accounts = [account for account in accounts
                                  if account['id'] in self.sessions
                                  and account['id'] not in self._closed_run_accounts]
                if not retry_accounts:
                    self.log(f'[KIỂM TRA CUỐI] Còn {len(missing)} cảnh thiếu/lỗi, hết tài khoản sẵn sàng.')
                    return result
            reason = f'Kiểm tra cuối {attempt}/3 · chỉ video thiếu/lỗi'
            self.log(f'[{reason}] Chạy lại {len(missing)} cảnh.')
            self.emit('batch_retry', {'name': opts.file_path.stem, 'count': len(missing),
                                      'reason': reason})
            rearm_unfinished_for_manual_resume(journal)
            if opts.media_type == 'video' and opts.chain_last_frame:
                final_options = replace(opts, max_retries=0)
                result = await self._run_video_chain_single(final_options, retry_accounts, False)
            else:
                result = await self._run_multi_once(opts, retry_accounts, False,
                    selected_indices=missing, folder_round=2,
                    excluded_accounts=excluded_accounts)
        if not self.stop_event.is_set() and not self._pause_is_requested():
            remaining = JobJournal(opts).pending_indices()
            if remaining:
                self.log(f'[CẦN KIỂM TRA] Còn {len(remaining)} cảnh thiếu/lỗi sau 3 lượt chạy lại.')
                self.emit('retry_exhausted', {'remaining': len(remaining)})
        return result

    async def _run_multi_once(self, opts: RunOptions, accounts: list[dict], test_only: bool,
                         *, selected_indices: list[int] | None = None,
                         folder_round: int | None = None,
                         excluded_accounts: set[str] | None = None):
        if opts.media_type == 'video' and opts.chain_last_frame:
            return await self._run_video_chain_single(opts, accounts, test_only)
        # The folder queue owns its stop flag across files and retry phases.
        if folder_round is None:
            self.stop_event.clear()
        journal_started = time.monotonic()
        self.emit('startup_phase', 'Đang kiểm tra ảnh/video và trạng thái đã lưu...')
        journal = JobJournal(opts)
        if opts.media_type == 'video' and not opts.chain_last_frame and not opts.allow_independent_after_chain:
            if any(st['state'] == 'done' and st.get('chain_mode') for st in journal.status):
                raise ValueError('Thư mục đang có video thuộc chuỗi nối cảnh. '
                                 'Hãy bật lại NỐI CẢNH để tiếp tục, không trộn hai chế độ.')
        self.log(f'[KHỞI ĐỘNG] Đọc trạng thái {len(journal.prompts)} prompt: {time.monotonic() - journal_started:.1f}s.')
        self.emit('folder', str(journal.folder))
        if opts.direct_folder:
            self.emit('batch_progress', {'name': opts.file_path.stem, 'done': journal.progress()[0],
                                         'total':len(journal.prompts)})
        self.emit('progress', journal.progress())
        pending = (journal.pending_indices() if selected_indices is None else
                   [i for i in selected_indices if journal.status[i]['state'] != 'done'])
        if test_only:
            pending = pending[:1]
        if not pending:
            self.log('Đã đủ ảnh hợp lệ, không cần chạy lại.')
            self.emit('completed', {'done': journal.progress()[0], 'total': len(journal.prompts), 'folder':str(journal.folder)})
            return {'done':journal.progress()[0], 'total':len(journal.prompts), 'folder':str(journal.folder)}
        if opts.media_type == 'video':
            sel = dict(self.config.get('selectors') or {})
            if not (sel.get('prompt') and sel.get('generate')):
                raise ValueError('Video cần chọn Ô prompt và Nút Send trước khi chạy.')
        else:
            sel = self._selectors()
        # Revalidate live account readiness on EACH run, without submitting a prompt.
        excluded = (excluded_accounts or set()) | getattr(self,'_closed_run_accounts',set())
        allowed_accounts = [a for a in accounts if a['id'] not in excluded]
        workers = []
        automatic = getattr(self,'_automatic_run',False)
        tasks: asyncio.PriorityQueue[tuple[int, int]] = asyncio.PriorityQueue()
        for idx in pending:
            tasks.put_nowait((1, idx))
        active = 0
        active_jobs: dict[str, set[int]] = {}
        async def retire_account(account_id, *, replace=True):
            self._closed_run_accounts.add(account_id)
            closed = False
            try:
                await self._close_account(account_id)
                closed = True
            except Exception as exc:
                self.log(f'[{account_id}] Không xác nhận được Chrome đã đóng: {exc}')
            ack = threading.Event()
            self.emit('automatic_replace', {'id': account_id, 'closed': closed,
                                            'replace': replace, 'ack': ack})
            while not ack.is_set() and not self.stop_event.is_set() and not self._pause_is_requested():
                await asyncio.sleep(.05)

        def report_account(account_id: str):
            jobs = sorted(active_jobs.get(account_id, ()))
            self.emit('account', {'id': account_id,
                'state': (f'Đang tạo ({len(jobs)} luồng)' if jobs else ('Đã dừng' if self.stop_event.is_set() else 'Sẵn sàng')),
                'job': ', '.join(str(j) for j in jobs)})

        async def consume(slot, page):
            account_id = slot['account_id']
            worker_id = slot['worker_id']
            session = self.sessions[account_id]
            account = next(a for a in allowed_accounts if a['id'] == account_id)
            nonlocal active
            runs_until_usage = 0
            while not self.stop_event.is_set() and not self._pause_is_requested():
                try:
                    _, idx = tasks.get_nowait()
                except asyncio.QueueEmpty:
                    return
                active += 1
                self.emit('threads', {'active':active, 'limit':len(workers)})
                active_jobs.setdefault(account_id, set()).add(idx + 1)
                report_account(account_id)
                try:
                    for attempt in range(1 if folder_round is not None else opts.max_retries+1):
                        if self.stop_event.is_set() or self._pause_is_requested():
                            break
                        journal.mark(idx, 'running', account=session.account_id, increment=True,
                                     folder_round=folder_round)
                        self.emit('job_phase',{'job_id': idx+1, 'account':session.account_id, 'phase':'Đang chuẩn bị nhập prompt'})
                        self.log(f'[{session.label} · Chrome {worker_id}] Job {idx+1:0{journal.width}d} · '
                                 f'{"RETRY 1/1" if folder_round == 2 else f"lần {attempt+1}"}')
                        submitted = [False]
                        def on_stage(phase):
                            if (phase.startswith('Đã gửi prompt VIDEO') or
                                    phase in ('Muse đang tạo ảnh…', 'Muse đang tạo video…')):
                                submitted[0] = True
                            self.emit('job_phase', {'job_id':idx+1,'account':account_id,'phase':phase})
                            if opts.direct_folder:
                                self.emit('batch_job_phase', {'name':opts.file_path.stem,
                                         'job_id':idx+1,'account':account_id,'phase':phase})
                        try:
                            if opts.media_type == 'video':
                                if automatic and runs_until_usage <= 0:
                                    usage = await self._read_account_usage(account_id)
                                    percentages = [float(value) for value in re.findall(
                                        r'(\d+(?:\.\d+)?)% đã dùng', usage or '')]
                                    if not percentages:
                                        self.log(f'[{session.label}] Usage chưa đọc được. Giữ Chrome và kiểm tra lại trước prompt kế tiếp.')
                                        runs_until_usage = 1
                                    else:
                                        extra = re.search(r'Token bổ sung: (\d+(?:\.\d+)?)% đã dùng', usage)
                                        used = float(extra[1]) if extra else percentages[0]
                                        if additional_tokens_exhausted(usage) or min(percentages) >= 100:
                                            raise SiteBlocked('Muse đã chạm hạn mức theo Usage.')
                                        runs_until_usage = max(1, min(10, int(90 - used)))
                                if automatic:
                                    runs_until_usage -= 1
                                ref = (reference_for_job(Path(opts.reference_root), opts.file_path.stem, idx,
                                                         opts.reference_image, journal.width) if opts.reference_root
                                       else (validate_reference_image(opts.reference_image) if opts.reference_image else None))
                                await self._one_video(page, journal.prompts[idx], sel,
                                                      journal.image_path(idx), opts.timeout_seconds,
                                                      stage=on_stage, reference_image=ref)
                            else:
                                await self._one(page, journal.prompts[idx], sel,
                                                journal.image_path(idx), opts.timeout_seconds, opts.crop_16_9,
                                                stage=on_stage)
                            journal.mark(idx, 'done', account=session.account_id)
                            self.emit('account_ok', {'id': session.account_id})
                            self.log(f'[{session.label}] Lưu {journal.image_path(idx).name} từ prompt #{idx+1}')
                            break
                        except PauseRequested:
                            journal.mark(idx, 'pending', account=session.account_id,
                                error='PAUSE ngay; chưa xác minh MP4 của lần gửi này. '
                                      'Muse trên tài khoản cũ có thể vẫn tạo video.')
                            self.log(f'[PAUSE] Ngắt cảnh #{idx+1:03d} ngay, không retry.')
                            break
                        except SiteBlocked as exc:
                            journal.mark(idx, 'failed', account=session.account_id, error=str(exc))
                            self.emit('account_error', {'id': session.account_id, 'error': str(exc)})
                            daily_limit = str(exc).startswith('Muse báo giới hạn ngày:')
                            if daily_limit:
                                self.emit('daily_limit', {'id': account_id, 'until': time.time() + 86400})
                            if automatic and (daily_limit or re.search(
                                    r'hạn mức|quota|daily limit|usage limit', str(exc), re.I)):
                                self.log(f'[{session.label}] Dừng tài khoản: {exc}')
                                tasks.put_nowait((0, idx))
                                self.log(f'Ưu tiên chạy lại cảnh #{idx+1:03d} trên Chrome khác.')
                                await retire_account(account_id)
                                return
                            if automatic:
                                self.emit('automatic_site_blocked', {'id': account_id})
                                self.log(f'[{session.label}] Muse chặn truy cập: {exc}')
                                await retire_account(account_id, replace=False)
                                return
                            self.stop_event.set()  # Preserve the manual run's stop behavior.
                            self.log('DỪNG TẤT CẢ: ' + str(exc))
                            break
                        except Exception as exc:
                            journal.mark(idx, 'failed', account=session.account_id, error=str(exc))
                            self.emit('account_error', {'id': session.account_id, 'error': str(exc)})
                            self.log(f'[{session.label}] Lỗi prompt #{idx+1}: {exc}')
                            if automatic:
                                tasks.put_nowait((0, idx))
                                self.log(f'Ưu tiên chạy lại cảnh #{idx+1:03d} trên Chrome khác.')
                                await retire_account(account_id)
                                return
                            # If the request was submitted and the result is uncertain,
                            # retire the entire run instead of risking a delayed image
                            # being assigned to the next prompt on this same tab.
                            browser_closed = False
                            try:
                                browser_closed = page.is_closed()
                            except (AttributeError, TypeError):
                                pass
                            error_type = type(exc).__name__.lower()
                            disconnected = (browser_closed or
                                ('closed' in str(exc).lower() and
                                 any(term in error_type for term in ('error', 'timeout'))) or
                                'target closed' in str(exc).lower())
                            missing_editor = ('Không thấy Ô nhập prompt' in str(exc) or
                                              'Ô prompt đã chọn không phải' in str(exc))
                            if submitted[0] or isinstance(exc, AmbiguousImage) or disconnected or missing_editor:
                                if disconnected and account_id not in self.sessions:
                                    return
                                if excluded_accounts is not None:
                                    excluded_accounts.add(account_id)
                                # One Chrome had an uncertain result. Retire only THIS
                                # worker: do not send the next prompt into its chat,
                                # but let other independent accounts finish their jobs.
                                self.log(f'TẠM NGƯNG {session.label}: kết quả prompt #{idx+1} chưa rõ. '
                                         'Các Chrome khác vẫn tiếp tục. Chỉ thử mở lại luồng sau 5 phút '
                                         'nếu batch còn công việc, không gửi đè vào hội thoại cũ.')

                                def still_unfinished():
                                    if self.stop_event.is_set():
                                        return False
                                    # Pending/running/failed are all unfinished, even
                                    # when the last permitted prompt retry has failed.
                                    # Reopen its Chrome once after the cooldown so it
                                    # can safely participate in later TXT files. The
                                    # folder coordinator, not this watchdog, decides
                                    # when to finalize a file with errors.
                                    return any(st['state'] in ('pending','running','failed')
                                               for st in journal.status)

                                replacement = await self._recover_suspended_worker(
                                    account, page, sel['prompt'], still_unfinished)
                                if replacement is None:
                                    return
                                page = replacement  # never reuse a chat with delayed results
                                if excluded_accounts is not None:
                                    excluded_accounts.discard(account_id)
                                if folder_round is None and journal.status[idx]['attempts'] <= opts.max_retries:
                                    tasks.put_nowait((1, idx))  # bounded single-mode retry
                                break  # move on; folder failed prompt waits for round 2

                            if attempt < opts.max_retries and not self.stop_event.is_set():
                                await asyncio.sleep(opts.pause_seconds)
                    self.emit('progress', journal.progress())
                    if opts.direct_folder:
                        self.emit('batch_progress', {'name':opts.file_path.stem,
                                                     'done':journal.progress()[0], 'total':len(journal.prompts)})
                finally:
                    active -= 1
                    self.emit('threads', {'active': active, 'limit':len(workers)})
                    active_jobs.get(account_id, set()).discard(idx+1)
                    if account_id not in self._closed_run_accounts:
                        report_account(account_id)
                    tasks.task_done()
                if opts.pause_seconds and not self.stop_event.is_set():
                    await self._sleep_between_prompts(opts.pause_seconds)

        admissions = getattr(self,'_parallel_admissions',None)
        consumers = set()
        def start_ready(slot, page):
            if (test_only and workers) or self.stop_event.is_set() or self._pause_is_requested():
                return
            workers.append((slot, page))
            self.log(f'[KHỞI ĐỘNG] Bắt đầu giao prompt cho {slot["account_id"]} · {len(workers)} Chrome sẵn sàng.')
            consumers.add(asyncio.create_task(consume(slot, page)))

        try:
            ready = await self._ready_workers(
                allowed_accounts, background=folder_round is not None,
                batch_size=opts.open_batch_size, on_ready=start_ready,
            ) if allowed_accounts else []
            if not ready and not automatic and not self.stop_event.is_set() and not self._pause_is_requested():
                raise RuntimeError('Không có tài khoản Muse nào sẵn sàng. Hãy kiểm tra Chrome, '
                                   'đăng nhập và chọn lại Ô nhập prompt rồi thử lại.')
            if admissions is None:
                await asyncio.gather(*consumers)
            elif automatic and not self.stop_event.is_set() and not self._pause_is_requested():
                ready_ids = {slot['account_id'] for slot, _ in ready}
                consumers.update(asyncio.create_task(retire_account(a['id']))
                                 for a in allowed_accounts if a['id'] not in ready_ids)
        except BaseException:
            for consumer in consumers:
                consumer.cancel()
            await asyncio.gather(*consumers, return_exceptions=True)
            raise

        if admissions is not None:
            opening_slots = asyncio.Semaphore(max(1, opts.open_batch_size))

            async def admit(account, previous_worker, delay=0):
                aid = account['id']
                if delay:
                    await asyncio.sleep(delay)   # stagger Chrome launches
                if previous_worker is not None:
                    await asyncio.to_thread(previous_worker.join,45)
                    if previous_worker.is_alive():
                        self.emit('account',{'id':aid,'state':'Cần kiểm tra · Chrome cũ chưa đóng','job':''})
                        if automatic:
                            self.emit('automatic_replace', {'id': aid, 'closed': False, 'ack': threading.Event()})
                        return
                if self._pause_is_requested() or self.stop_event.is_set() or (tasks.empty() and not active):
                    return
                async with opening_slots:
                    if self._pause_is_requested() or self.stop_event.is_set() or (tasks.empty() and not active):
                        return
                    _, page = await self._probe_account(account,sel['prompt'],background=True)
                if page is None and automatic:
                    await retire_account(aid)
                if page is None or self._pause_is_requested() or self.stop_event.is_set():
                    return
                self._closed_run_accounts.discard(aid)
                if not any(a['id'] == aid for a in allowed_accounts):
                    allowed_accounts.append(account)
                if not any(a['id'] == aid for a in accounts):
                    accounts.append(account)
                slot = {'account_id':aid,'worker_id':len(workers)+1}
                workers.append((slot,page))
                await consume(slot,page)

            try:
                while consumers or (not admissions.empty() and not self.stop_event.is_set()
                                    and not self._pause_is_requested()):
                    if not self.stop_event.is_set() and not self._pause_is_requested():
                        batch = 0
                        while True:
                            try:
                                account, previous_worker = admissions.get_nowait()
                            except queue.Empty:
                                break
                            consumers.add(asyncio.create_task(
                                admit(account,previous_worker,batch * 0.5)))
                            batch += 1
                    if not consumers:
                        break
                    done, consumers = await asyncio.wait(consumers,timeout=.2,
                                                         return_when=asyncio.FIRST_COMPLETED)
                    for finished in done:
                        finished.result()
            finally:
                for consumer in consumers:
                    consumer.cancel()
                await asyncio.gather(*consumers,return_exceptions=True)

        done, total = journal.progress()
        self.log(f'Hoàn thành lượt: {done}/{total}. Xem jobs.csv để đối chiếu chính xác từng ảnh.')
        self.emit('completed', {'done':done,'total':total,'folder':str(journal.folder)})
        return {'done':done,'total':total,'folder':str(journal.folder)}

    async def _run_folder_queue(self, data: dict):
        """Batch A -> B: run all untouched jobs once, then exactly one retry sweep.

        Submitted-but-uncertain Chrome sessions never receive another prompt,
        including jobs in subsequent TXT files. SiteBlocked stays a hard stop.
        """
        root = Path(data['source_root']).expanduser().resolve()
        media_type = data.get('media_type', 'image')
        if media_type == 'video' and data['options'].chain_last_frame:
            return await self._run_video_chain_folder(data)
        template: RunOptions = data['options']
        accounts = data['accounts']
        manual_resume = bool(data.get('resume', False))
        self.stop_event.clear()
        if manual_resume:
            self.log('[TIẾP TỤC] Kiểm tra TXT, checksum và những file còn thiếu; không ghi đè ảnh đã xong.')
        batch_started_at = time.monotonic()
        self.log(f'[KHỞI ĐỘNG] Đã nhận lệnh Folder Batch ({media_type}). Bắt đầu quét nguồn.')
        self.emit('startup_phase', 'Đang quét thư mục TXT và tạo hàng đợi...')
        unsafe_accounts: set[str] = set()
        processed: set[str] = set()
        queued: list[str] = []
        # Discovery is performed in the loop below; avoid duplicate initial scan.
        while not self.stop_event.is_set():
            items = discover(root, media_type)
            self.emit('batch_discovered', [status_for(item) for item in items])
            if not processed:
                self.log(f'[KHỞI ĐỘNG] Quét thư mục xong sau {time.monotonic() - batch_started_at:.1f}s; {len(items)} file TXT.')
            item_by_name = {it.name.casefold(): it for it in items}
            for it in items:
                if it.name.casefold() not in queued:
                    queued.append(it.name.casefold())
            remaining = [name for name in queued if name not in processed]
            if not remaining:
                break
            key = remaining[0]
            if key not in item_by_name:
                reason = f'File {key}.txt đã bị xóa trong hàng chờ.'
                self.emit('batch_blocked', {'name': key, 'reason': reason})
                break
            item = item_by_name[key]
            state = status_for(item)
            if state.get('conflict'):
                self.emit('batch_blocked', {'name': item.name, 'reason': state['conflict']})
                break
            options = RunOptions(file_path=item.source, output_root=item.output, media_type=media_type,
                                 max_retries=0, timeout_seconds=template.timeout_seconds,
                                 pause_seconds=template.pause_seconds,
                                 crop_16_9=template.crop_16_9, direct_folder=True,
                                 reference_image=template.reference_image, reference_root=str(root))
            journal = JobJournal(options)  # validate real PNGs/checksums on resume
            if manual_resume:
                unfinished = rearm_unfinished_for_manual_resume(journal)
                if unfinished:
                    self.log(f'[TIẾP TỤC] {item.source.name}: giữ {item.total - unfinished} file đã lưu, '
                             f'cho phép chạy tiếp {unfinished} prompt chưa hoàn thành.')
                    self.emit('batch_discovered', [status_for(it) for it in items])
            if all(st['state'] == 'done' for st in journal.status):
                write_batch_result(journal, retry_total=sum(
                    int(s.get('folder_round') or 0) == 2 for s in journal.status))
                self.emit('batch_file_done', {'name': item.name, 'done': item.total,
                                              'total': item.total, 'failed': 0, 'retried': 0})
                processed.add(key)
                continue
            # A completed-with-errors file must not silently restart on the next launch.
            result_path = item.output / 'batch_result.json'
            if result_path.is_file():
                previous = json.loads(result_path.read_text(encoding='utf-8'))
                if (not manual_resume and previous.get('digest') == item.digest
                        and previous.get('status') == 'completed_with_errors'):
                    self.log(f'Đã chốt lỗi từ lần trước: {item.source.name}. Bỏ qua, không retry vô hạn.')
                    self.emit('batch_file_done', {'name': item.name, 'done': previous['done'],
                                                 'total': item.total, 'failed': previous['failed'],
                                                 'retried': previous.get('retry_total', 0)})
                    processed.add(key)
                    continue
            self.emit('batch_started', {'name': item.name, 'total': item.total})
            self.log(f'[KHỞI ĐỘNG] Sẵn sàng xử lý {item.source.name} ({item.total} prompt) sau {time.monotonic() - batch_started_at:.1f}s.')
            self.log(f'BẮT ĐẦU {item.source.name}: vòng 1 → retry lỗi đúng 1 lần → file tiếp theo')
            first = round_indices(journal, 1)
            if first:
                if not [a for a in accounts if a.get('enabled', True) and a['id'] not in unsafe_accounts]:
                    self.emit('batch_blocked', {'name': item.name,
                        'reason': 'Không còn Chrome an toàn để chạy; cần kiểm tra thủ công.'})
                    break
                await self._run_multi(options, accounts, False, selected_indices=first,
                                      folder_round=1, excluded_accounts=unsafe_accounts)
            if self.stop_event.is_set():
                break
            journal = JobJournal(options)
            retry = round_indices(journal, 2)
            retry_count = len(retry)
            if retry:
                self.log(f'{item.source.name}: {retry_count} prompt lỗi / gián đoạn; retry duy nhất một vòng.')
                self.emit('batch_retry', {'name': item.name, 'count': retry_count})
                if [a for a in accounts if a.get('enabled', True) and a['id'] not in unsafe_accounts]:
                    await self._run_multi(options, accounts, False, selected_indices=retry,
                                          folder_round=2, excluded_accounts=unsafe_accounts)
                else:
                    self.log('Không còn Chrome an toàn: bỏ qua retry để tránh ghép nhầm ảnh Muse đến muộn.')
            if self.stop_event.is_set():
                break
            fresh = {it.name: it for it in discover(root, media_type)}.get(item.name)
            if fresh is None or fresh.digest != item.digest:
                self.emit('batch_blocked', {'name': item.name,
                    'reason': f'{item.source.name} đã bị sửa/xóa khi render; cần kiểm tra.'})
                break
            journal = JobJournal(options)
            summary = write_batch_result(journal, retry_count)
            self.emit('batch_file_done', {'name': item.name, 'done': summary['done'],
                      'total': item.total, 'failed': summary['failed'],
                      'retried': retry_count})
            self.log(f'KẾT THÚC {item.source.name}: {summary["done"]}/{item.total} {"video" if media_type == "video" else "ảnh"}, '
                     f'lỗi cuối {summary["failed"]}; chuyển file tiếp theo.')
            processed.add(key)
            if not [a for a in accounts if a.get('enabled', True) and a['id'] not in unsafe_accounts]:
                # Do not claim to process B when all Chrome may contain delayed A images.
                remaining_files = [it for it in discover(root, media_type) if it.name.casefold() not in processed]
                if remaining_files:
                    self.emit('batch_blocked', {'name': remaining_files[0].name,
                        'reason': 'Không còn tài khoản Chrome an toàn; đăng nhập/kiểm tra thủ công.'})
                break
        self.emit('batch_discovered', [status_for(it) for it in discover(root, media_type)])
        self.emit('batch_finished', {'stopped': self.stop_event.is_set(),
                                     'processed': len(processed)})
