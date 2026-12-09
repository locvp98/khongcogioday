"""Find and safely save a *new* Muse MP4 for the active, single-job Chrome.

Recognizes direct links, video/source tags, data attributes and visible text
links that Muse may render without an <a> element. No ambiguous matches are
silently paired with a job. On failure, create a LOCAL diagnostic record.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from .core import JobJournal
from .video_duration import ensure_video_duration, requested_duration
from .browser_v11 import SiteBlocked
from .mp4_integrity import MAX_VIDEO_BYTES, assert_fresh_output, commit_verified_mp4

class ResetRequested(RuntimeError):
    """Operator interrupted an ambiguous / long-running video operation."""

class PauseRequested(ResetRequested):
    """Stop THIS automation immediately without waiting for Muse to render."""

class VideoAttributionError(RuntimeError):
    """The result may exist, but cannot be reliably attributed to this prompt.

    Do not automatically submit the prompt a second time: it can duplicate an
    unfinished video, consume quota or contaminate the frame chain.
    """


NEW_REPLY_SELECTOR = '[data-message-item][data-message-role="assistant"]'
MUSE_ALERT_SELECTOR = '[role="alert"]:visible, [role="status"]:visible, [data-sonner-toast]:visible'
DELIVERY_FAILURE = re.compile(r'^Delivery not confirmed\.?$', re.I)
TURN_STATE_JS = r'''(prompt) => {
  const users = [...document.querySelectorAll(
    '[data-message-role="user"],[data-message-author-role="user"],[data-role="user"]'
  )].filter(el => !el.closest('nav,aside,[role="navigation"],[role="complementary"]'));
  const latest = users.at(-1);
  const normalize = text => (text || '').replace(/\s+/g, ' ').trim();
  const wanted = normalize(prompt);
  const anchored = !!latest && !latest.hasAttribute('data-muse-before-send-user') &&
    (normalize(latest.innerText) === wanted ||
    [...latest.querySelectorAll('div,p,[data-message-content]')]
      .some(el => normalize(el.innerText) === wanted));
  const mode = anchored ? 'anchored' : (latest || ['anchored', 'pending'].includes(
    document.documentElement.dataset.museTurnMode) ? 'pending' : 'legacy');
  document.documentElement.dataset.museTurnMode = mode;
  const visible = el => el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== 'hidden';
  const stop = [...document.querySelectorAll('button,[role="button"]')].some(el => {
    const label = [el.getAttribute('aria-label'), el.title, el.dataset.testid].join(' ');
    if (/stop[-_ ]*(?:generat|respond|response|stream)|dừng (?:tạo|phản hồi)/i.test(label))
      return visible(el);
    const composer = el.closest('form,[data-testid*="composer" i]');
    return composer && visible(el) && !!el.querySelector(
      'svg.lucide-square,svg[data-lucide="square"]');
  });
  const busy = stop || [...document.querySelectorAll('div,span,p')].some(el =>
    !el.childElementCount && !el.closest('[data-message-item]') && visible(el) &&
    /^(?:creating video|checking duration|rendering video|trimming video)$/i.test(
      (el.textContent || '').trim().replace(/^[^\p{L}]+/u, '')));
  for (const reply of document.querySelectorAll('[data-message-item][data-message-role="assistant"]')) {
    const after = anchored && !reply.closest('nav,aside,[role="navigation"],[role="complementary"]')
      && !!(latest.compareDocumentPosition(reply) & Node.DOCUMENT_POSITION_FOLLOWING);
    reply.toggleAttribute('data-muse-current-reply', after);
  }
  return {mode, busy};
}'''
DOWNLOAD_CONTROL_SELECTOR = (
    'button[aria-label*="download" i],a[download],a[aria-label*="download" i],'
    'button[aria-label*="tải xuống" i],button[title*="tải xuống" i],'
    '[role="button"][aria-label*="download" i],'
    'button[title*="download" i],a[title*="download" i]'
)
MORE_CONTROL_SELECTOR = (
    'button[aria-label*="more" i],button[title*="more" i],'
    'button[aria-label*="options" i],button[title*="options" i],'
    'button[aria-label*="thêm" i],button[title*="thêm" i],'
    'button[aria-haspopup="menu"],button:has(svg.lucide-ellipsis),'
    'button:has(svg.lucide-ellipsis-vertical),button:has(svg.lucide-more-horizontal),'
    'button:has(svg.lucide-more-vertical),button:has(svg[data-lucide="ellipsis"]),'
    '[role="button"][aria-label*="more" i],button[aria-label*="ellipsis" i],button[title*="ellipsis" i],button[data-testid*="more" i],button[data-testid*="menu" i]'
)
VIDEO_CARD_SELECTOR = ('video,[data-testid*="video" i],button[aria-label*="play" i],'
                       'button:has(svg.lucide-play),button:has(svg[data-lucide="play"])')
PLAYER_SOURCE_JS = '(v) => v.currentSrc || v.src || v.querySelector("source")?.src || ""'

# A video player may be REPLACED by Muse instead of appended. Counting
# <video> elements then misses the finished result, even though its media
# source is new. Attribute a player only when exactly ONE media source was
# absent from the sources captured BEFORE Send. A remounted OLD source never
# qualifies, regardless of its DOM node identity or position.
SIGNED_PARAM = r'^(?:x-(?:amz|goog)-.*|x-expires|x-signature|expires|signature|policy|key-pair-id)$'
FRESH_VIDEO_CANDIDATE_JS = r'''(oldSources) => {
  const identity = raw => {
    try {
      const u = new URL(raw, document.baseURI);
      if (u.protocol === 'blob:') return u.href;
      for (const k of [...u.searchParams.keys()])
        if (SIGNED_PARAM.test(k)) u.searchParams.delete(k);
      u.searchParams.sort();
      u.hash = '';
      return u.href;
    } catch (_) { return raw; }
  };
  const baseline = new Set((oldSources || []).map(identity));
  const players = [...document.querySelectorAll('video')];
  const sources = v => [v.currentSrc, v.getAttribute('src'),
    v.querySelector('source')?.src, v.querySelector('source')?.getAttribute('src')]
    .filter(Boolean);
  document.querySelectorAll('[data-muse-fresh-video-target]').forEach(
    v => v.removeAttribute('data-muse-fresh-video-target'));
  const fresh = players.filter(v => {
    const keys = sources(v).map(identity);
    return keys.length && keys.every(k => !baseline.has(k));
  });
  if (fresh.length === 1) fresh[0].setAttribute('data-muse-fresh-video-target', '1');
  return {count: fresh.length, total: players.length,
          marked: fresh.length === 1,
          key: fresh.length === 1 ? identity(sources(fresh[0])[0]) : null};
}'''.replace('SIGNED_PARAM', '/' + SIGNED_PARAM + '/i')



VIDEO_LOCATOR_JS = r'''() => {
  const found = new Set();
  const acceptable = (url) => {
    try {
      const u = new URL(url, document.baseURI);
      // Direct .mp4 links and official Muse-generated file shares only.
      if (u.protocol !== 'https:' && u.protocol !== 'http:') return;
      if (!/\.mp4$/i.test(u.pathname)) return;
      found.add(u.href);
    } catch (_) {}
  };
  const attributes = ['href', 'src', 'data-src', 'data-url', 'data-download-url'];
  for (const el of document.querySelectorAll('a[href],video,source,[data-src],[data-url],[data-download-url]')) {
    if (el.closest('form,[contenteditable="true"],textarea')) continue;
    for (const attr of attributes) acceptable(el.getAttribute(attr));
  }
  // Muse may display a generated file link as text instead of an <a> tag.
  // Only use a *direct* text node (not a container's aggregated innerText),
  // and only links in Muse's own /files/ path. This excludes typical thumbnails.
  const share = /https?:\/\/(?:www\.)?muse\.ai\/files\/[^\s<>"'()\[\]]+?\.mp4(?:\?[^\s<>"'()\[\]]*)?/gi;
  const list = Array.from(document.querySelectorAll('p,pre,code,span,div')).slice(-1800);
  for (const el of list) {
    if (el.closest('form,[contenteditable="true"],textarea,[data-role="user"],[data-message-author-role="user"]')) continue;
    for (const node of el.childNodes) {
      if (node.nodeType !== 3) continue;
      const text = node.textContent || '';
      if (text.length > 4000 || !text.includes('muse.ai/files/')) continue;
      const matches = text.match(share) || [];
      for (const match of matches) acceptable(match);
    }
  }
  return Array.from(found);
}'''


# Muse's chat renders generated video in assistant message cards. Unlike a plain
# file link, a video card can expose only video.currentSrc (sometimes blob:).
# Only *new* assistant messages are inspected, never previous chat history.
REPLY_VIDEO_JS = r'''(beforeCount) => {
  const assistants = [...document.querySelectorAll('[data-message-item][data-message-role="assistant"]')];
  const recent = document.documentElement.dataset.museTurnMode === 'anchored'
    ? assistants.filter(msg => msg.hasAttribute('data-muse-current-reply'))
    : assistants.slice(beforeCount);
  const urls = new Set();
  function add(input) {
    if (!input || typeof input !== 'string') return;
    if (input.startsWith('blob:')) { urls.add(input); return; }
    try {
      const u = new URL(input, document.baseURI);
      if (['https:','http:'].includes(u.protocol) && /\.mp4$/i.test(u.pathname)) urls.add(u.href);
    } catch (_) {}
  }
  // Later Muse assistant replies supersede earlier drafts of this prompt.
  // When the last reply is text-only verification, retain the latest reply
  // that actually contains a video. All replies are after this job's send.
  for (const msg of recent) {
    const current = new Set();
    function addCurrent(input) {
      if (!input || typeof input !== 'string') return;
      if (input.startsWith('blob:')) { current.add(input); return; }
      try {
        const u = new URL(input, document.baseURI);
        if (['https:','http:'].includes(u.protocol) && /\.mp4$/i.test(u.pathname)) current.add(u.href);
      } catch (_) {}
    }
    for (const el of msg.querySelectorAll('video,video source,source,a[href],[data-src],[data-url],[data-download-url]')) {
      addCurrent(el.currentSrc); addCurrent(el.src); addCurrent(el.href);
      for (const key of ['src','href','data-src','data-url','data-download-url']) addCurrent(el.getAttribute(key));
    }
    const match = (msg.innerText || '').match(/https?:\/\/[^\s<>"'()\[\]]+?\.mp4(?:\?[^\s<>"'()\[\]]*)?/gi) || [];
    for (const m of match) addCurrent(m);
    if (current.size || msg.querySelector('video,[data-testid*="video" i],button[aria-label*="play" i]')) {
      urls.clear();
      for (const u of current) urls.add(u);
    }
  }
  return {newMessages: recent.length, urls: [...urls]};
}'''


def _safe_muse_link(url: str) -> bool:
    """Avoid fetching arbitrary host/user URLs using authenticated context."""
    p = urlparse(url)
    return (p.scheme == 'https' and bool(p.hostname) and
            ((p.hostname in ('muse.ai', 'www.muse.ai') and p.path.startswith('/files/'))
             or (p.hostname.endswith('.muse.ai') and p.hostname not in ('muse.ai', 'www.muse.ai')))
            and p.path.lower().endswith('.mp4'))


def _media_identity(url: str):
    """Ignore signing changes while retaining query fields that identify media."""
    if url.startswith('blob:'):
        return url
    p = urlparse(url)
    return (p.scheme, p.netloc, p.path, tuple(sorted(
        (k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
        if not re.fullmatch(SIGNED_PARAM, k, re.I))))


class VideoMixin:
    def _assert_no_manual_reset(self):
        pause = getattr(self, 'pause_now', None)
        if pause is not None and pause.is_set():
            raise PauseRequested('PAUSE ngay: dừng chờ Muse, không chờ MP4 hiện tại.')
        signal = getattr(self, 'reset_event', None)
        if signal is not None and signal.is_set():
            raise ResetRequested('Người dùng đã yêu cầu RESET tab; hủy lần chờ này.')

    async def _resettable_await(self, task_awaitable):
        """Cancel a blocking network request promptly on manual RESET.

        All browser calls still run on their owning asyncio thread.
        """
        task = asyncio.ensure_future(task_awaitable)
        try:
            while not task.done():
                self._assert_no_manual_reset()
                await asyncio.wait((task,), timeout=0.6)
            self._assert_no_manual_reset()
            return await task
        finally:
            if not task.done():
                task.cancel()

    async def _select_new_reply(self, page, before_assistants: int):
        """Scope interaction to the ONE new assistant response with a video.

        Never click the global Download / More button from an older scene.
        """
        scoped = False
        if callable(getattr(page, 'evaluate', None)):
            mode = await page.evaluate('() => document.documentElement.dataset.museTurnMode')
            if mode == 'pending':
                raise VideoAttributionError('Chưa xác nhận được vị trí prompt vừa gửi.')
            scoped = mode == 'anchored'
        selector = NEW_REPLY_SELECTOR + '[data-muse-current-reply]' if scoped else NEW_REPLY_SELECTOR
        all_replies = page.locator(selector)
        if scoped:
            before_assistants = 0
        count = await all_replies.count()
        if count <= before_assistants:
            raise RuntimeError('Không có phản hồi Muse MỚI để lấy video; không bấm Download cũ.')
        with_media = []
        for index in range(before_assistants, count):
            node = all_replies.nth(index)
            if (await node.locator(VIDEO_CARD_SELECTOR).count() or
                    await node.locator(DOWNLOAD_CONTROL_SELECTOR).count()):
                with_media.append(node)
        if with_media:
            # A single submitted prompt may produce a draft video and then a
            # second, corrected/trimmed version. Both are newer than the
            # before_assistants boundary, so choose the LAST video reply.
            # Do not fall back to a global last-video from earlier prompts.
            return with_media[-1]
        if count - before_assistants == 1:
            return all_replies.nth(before_assistants)
        raise VideoAttributionError('Nhiều phản hồi mới nhưng chưa xác định được video nào thuộc prompt.')

    @staticmethod
    async def _only_visible(locator):
        """Fail closed: require one and only one visible control."""
        found = []
        for i in range(min(await locator.count(), 24)):
            item = locator.nth(i)
            if await item.is_visible():
                found.append(item)
        if len(found) == 1:
            return found[0]
        return None

    async def _nearby_video_more_button(self, page, video):
        """Find an ellipsis control visually linked to exactly one video.

        Some Muse layouts render the action toolbar as a SIBLING of the video,
        so searching only ancestors containing <video> misses the real menu.
        Candidate must look like More/ellipsis and be spatially nearest to the
        selected video. Never select a generic Share/Download icon or a menu
        belonging to another video. No download occurs on an ambiguous match.
        """
        self._assert_no_manual_reset()
        try:
            box = await video.bounding_box()
        except Exception:
            return None
        if not box:
            return None
        try:
            result = await page.evaluate(r"""(box) => {
              document.querySelectorAll('[data-muse-identified-more="1"]').forEach(el=>el.removeAttribute('data-muse-identified-more'));
              const videos = [...document.querySelectorAll('video')];
              const xs = document.querySelectorAll('button,[role="button"]');
              const cx = box.x+box.width/2, cy=box.y+box.height/2;
              const rows=[];
              for (const el of xs) {
                const r=el.getBoundingClientRect(), cs=getComputedStyle(el);
                if (r.width<9 || r.height<9 || cs.visibility==='hidden' || cs.display==='none') continue;
                const label = [el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('data-testid'),el.innerText].join(' ').toLowerCase();
                const svg = el.querySelector('svg');
                const svgText=(svg ? [svg.getAttribute('class'),svg.getAttribute('data-lucide'),svg.outerHTML.slice(0,700)].join(' ') : '').toLowerCase();
                const dots = /^(?:\s*[.·•…⋯]{2,5}\s*)$/.test((el.innerText||'').trim());
                const looksMore = /more|ellipsis|options|actions|thêm|tùy chọn|tuỳ chọn/.test(label)
                    || /ellipsis|more-horizontal|more-vertical/.test(svgText)
                    || (svg && svg.querySelectorAll('circle').length >= 3) || dots;
                if (!looksMore) continue;
                const x=r.x+r.width/2, y=r.y+r.height/2;
                const dx=Math.max(box.x-x, 0, x-(box.x+box.width));
                const dy=Math.max(box.y-y, 0, y-(box.y+box.height));
                const gap=Math.hypot(dx,dy);
                if(gap > 300) continue;
                // A menu that is physically closer to a DIFFERENT video is not ours.
                const own=Math.hypot(x-cx,y-cy);
                const belongsOther=videos.some(v=>{
                  const q=v.getBoundingClientRect();
                  if(!q.width || !q.height) return false;
                  const vcx=q.x+q.width/2, vcy=q.y+q.height/2;
                  const other=Math.hypot(x-vcx,y-vcy);
                  return other+25 < own && (Math.abs(vcx-cx)>8 || Math.abs(vcy-cy)>8);
                });
                if (belongsOther) continue;
                rows.push({el,gap,score:gap+own*.01});
              }
              rows.sort((a,b)=>a.score-b.score);
              if (!rows.length) return {matched:0};
              if (rows.length>1 && rows[1].score-rows[0].score<25) return {matched:rows.length,ambiguous:true};
              rows[0].el.setAttribute('data-muse-identified-more','1');
              return {matched:1};
            }""", box)
        except Exception:
            return None
        if result.get('matched') != 1 or result.get('ambiguous'):
            return None
        return await self._only_visible(page.locator('[data-muse-identified-more="1"]'))

    async def _save_unscoped_new_video(self, page, output: Path, stage=None,
                                      baseline_video_count: int | None = None,
                                      baseline_video_sources: set[str] | None = None) -> None:
        """Fallback without assistant-role tags, based on pre-Send evidence.

        A new player can replace an old player (same DOM count). Prefer the
        unique NEW source marked by FRESH_VIDEO_CANDIDATE_JS. Only when no
        source is known may we use the stricter net-one-new-card rule.
        Neither path can silently select a historical last video.
        """
        self._assert_no_manual_reset()
        marked = page.locator('video[data-muse-fresh-video-target="1"]')
        videos = page.locator('video:not([data-muse-preexisting-video])')
        total = await page.locator('video').count()
        source_verified = False
        if baseline_video_sources is not None:
            # Refresh the marker: Muse may have remounted the video after
            # detection, which invalidates the old locator.
            fingerprint = await page.evaluate(
                FRESH_VIDEO_CANDIDATE_JS, list(baseline_video_sources))
            if fingerprint.get('count') == 1 and await marked.count() == 1:
                video = marked.first
                source_verified = True
            elif fingerprint.get('count', 0) > 1:
                raise VideoAttributionError('Muse có nhiều nguồn video mới; không tự đoán video cuối.')
            elif (baseline_video_count is not None and
                  total == baseline_video_count + 1 and await videos.count() == 1):
                video = videos.first
            else:
                raise VideoAttributionError('Nguồn video mới đã thay đổi hoặc biến mất; không dùng video cũ.')
        elif baseline_video_count is not None:
            if total != baseline_video_count + 1 or await videos.count() != 1:
                raise VideoAttributionError('Không có duy nhất một video mới so với trước Send.')
            video = videos.first
        else:
            if await videos.count() != 1:
                raise VideoAttributionError('Không xác định được DUY NHẤT một video mới sau prompt.')
            video = videos.first
        source = ''
        if baseline_video_sources is not None:
            source = await video.evaluate(PLAYER_SOURCE_JS)
        if source and not source_verified and baseline_video_sources is not None:
            raise VideoAttributionError('Thẻ video có nguồn chưa xác minh; không bấm tải.')
        if source_verified and await self._try_player_source(page, source, output, stage):
            return
        await video.hover(timeout=8000)
        node = video
        target = None
        for _ in range(10):
            node = node.locator('xpath=..')
            if await node.locator('video').count() != 1:
                break  # do not escalate to a global toolbar with old videos
            direct = await self._only_visible(node.locator(DOWNLOAD_CONTROL_SELECTOR))
            if direct is not None:
                try:
                    await self._save_chrome_download(page, direct, output, stage=stage)
                    return
                except (ResetRequested, SiteBlocked):
                    raise
                except Exception:
                    if output.exists():
                        raise
            more = await self._only_visible(node.locator(MORE_CONTROL_SELECTOR))
            if more is not None:
                target = more
                break
        if target is None:
            target = await self._nearby_video_more_button(page, video)
        if target is None:
            raise VideoAttributionError('Thấy video mới nhưng không xác định được nút tải của thẻ.')
        if stage:
            stage('Đang thử tải tự động qua menu của video mới')
        await target.click(timeout=8000)
        await self._save_download_from_open_menu(page, output, stage=stage)

    async def _save_download_from_open_menu(self, page, output: Path, stage=None) -> None:
        """Choose exactly one Download item from the menu we JUST opened."""
        candidates = [
            page.get_by_role('menuitem', name=re.compile(r'download|tải xuống|ダウンロード', re.I)),
            page.locator('[role="menu"] button').filter(has_text=re.compile(r'^\s*(Download|Tải xuống|ダウンロード)\s*$', re.I)),
            page.locator('[data-radix-menu-content] button').filter(has_text=re.compile(r'^\s*(Download|Tải xuống|ダウンロード)\s*$', re.I)),
            page.locator('[role="menu"] a').filter(has_text=re.compile(r'^\s*(Download|Tải xuống|ダウンロード)\s*$', re.I)),
        ]
        if callable(getattr(page, 'get_by_text', None)):
            candidates.append(page.get_by_text(re.compile(r'^\s*(Download|Tải xuống|ダウンロード)\s*$', re.I), exact=True))
        choice = None
        for candidate in candidates:
            choice = await self._only_visible(candidate)
            if choice is not None:
                break
        if choice is None:
            raise VideoAttributionError('Menu dấu ba chấm không có đúng một lựa chọn Download khả dụng.')
        if callable(getattr(choice, 'evaluate', None)):
            href = await choice.evaluate('(el) => el.closest("a[href]")?.href || ""')
            if await self._try_player_source(page, href, output, stage):
                return
        await self._save_chrome_download(page, choice, output, stage=stage, menu_item=True)

    async def _save_muse_menu_download(self, page, before_assistants: int,
                                       output: Path, stage=None) -> None:
        """Open the ellipsis inside the job's new Muse reply, then Download.

        The menu is often rendered in a portal outside the reply. Only after
        opening exactly one scoped More menu may we select the single visible
        Download menu item. In ambiguous cases we fail instead of mispairing.
        """
        self._assert_no_manual_reset()
        msg = await self._select_new_reply(page, before_assistants)
        if await msg.locator('video').count() > 1:
            raise VideoAttributionError('Phản hồi mới có nhiều thẻ video; chưa xác định được bản cuối.')
        await msg.hover(timeout=8000)
        more = await self._only_visible(msg.locator(MORE_CONTROL_SELECTOR))
        if more is None:
            # Some Muse versions place the reaction toolbar in an adjacent
            # wrapper; only use the parent if it contains this ONE assistant.
            parent = msg.locator('xpath=..')
            if await parent.locator(NEW_REPLY_SELECTOR).count() == 1:
                more = await self._only_visible(parent.locator(MORE_CONTROL_SELECTOR))
        if more is None:
            vids = msg.locator('video')
            if await vids.count() == 1:
                more = await self._nearby_video_more_button(page, vids.first)
        if more is None:
            raise VideoAttributionError('Chưa xác định được nút dấu ba chấm thuộc đúng phản hồi mới; '
                               'không bấm menu của video cũ.')
        if stage:
            stage('Đã thấy video · mở menu dấu ba chấm để tải MP4')
        await more.click(timeout=8000)
        # The Download item may live in a portal outside the message DOM.
        await self._save_download_from_open_menu(page, output, stage=stage)

    async def _save_chrome_download(self, page, control, output: Path, stage=None, *, menu_item=False):
        self._assert_no_manual_reset()
        output.parent.mkdir(parents=True, exist_ok=True)
        assert_fresh_output(output)
        temp = output.with_name(output.stem + '.incomplete.mp4')
        try:
            if stage:
                stage('Muse đã tạo video · đang yêu cầu Chrome tải MP4')
            # Automatic downloads are already stored under their numbered scene.
            # Do not also save a second large copy in tai_thu_cong/.
            automatic_pages = getattr(self, '_automation_download_pages', None)
            if automatic_pages is not None:
                automatic_pages.add(page)
            try:
                async with page.expect_download(timeout=25000) as dl_info:
                    if menu_item and callable(getattr(control, 'evaluate', None)):
                        # Muse can remount an animated portal before Playwright's
                        # pointer stability check completes. Activate the resolved
                        # visible item in the same browser task that checks it.
                        await control.evaluate("""el => {
                            if (!el.isConnected || !el.getClientRects().length ||
                                getComputedStyle(el).visibility !== 'visible' ||
                                el.closest('[aria-disabled="true"],[disabled]'))
                                throw new Error('Download menu item is no longer available');
                            el.click();
                        }""", timeout=4000)
                    else:
                        await control.click(timeout=8000)
                download = await dl_info.value
            finally:
                if automatic_pages is not None:
                    automatic_pages.discard(page)
            if stage:
                stage('Chrome đã nhận file · đang lưu và kiểm tra MP4')
            await self._resettable_await(download.save_as(str(temp)))
            failure = await self._resettable_await(download.failure())
            if failure:
                raise RuntimeError(f'Muse tải MP4 bị lỗi: {failure}')
            self._assert_no_manual_reset()
            await self._resettable_await(asyncio.to_thread(commit_verified_mp4, temp, output, self._assert_no_manual_reset))
        finally:
            temp.unlink(missing_ok=True)

    async def _attach_video_reference(self, page, field, image_path, stage=None):
        '''Attach an explicit local reference image to this exact message composer.

        Never guess which of multiple upload elements to use; fail safely if
        Muse changes its attachment UI.
        '''
        from .video_reference import validate_reference_image
        image_path = validate_reference_image(image_path)
        form = field.locator('xpath=ancestor::form[1]')
        in_form = await form.count() == 1
        candidates = form.locator('input[type="file"]') if in_form else page.locator('input[type="file"]')
        count = await candidates.count()
        parent = form if in_form else page.locator('body')
        preview_js = '''(e) => [...e.querySelectorAll(
          'img[src^="blob:"],img[src^="data:"],[data-testid*="attachment"],[aria-label*="remove image" i]'
        )].filter(el => !el.closest('[data-message-item],nav,aside,[role="complementary"]'))
          .map(el => [el.tagName, el.getAttribute('src'), el.getAttribute('title'),
                      el.getAttribute('aria-label'), el.textContent.trim()])'''
        previous_previews = await parent.evaluate(preview_js)
        if count != 1:
            button = (form if in_form else page).locator('button[aria-label*="attach" i],button[title*="attach" i],button[aria-label*="upload" i]')
            if count == 0 and await button.count() == 1:
                async with page.expect_file_chooser(timeout=8000) as chooser:
                    await button.click()
                await (await chooser.value).set_files(str(image_path))
            else:
                raise RuntimeError(f'Không tìm thấy đúng 1 ô tải ảnh trong khung chat Muse (tìm thấy {count}). '
                                   'Hãy kiểm tra nút đính kèm trước khi tạo hàng loạt.')
        else:
            await candidates.set_input_files(str(image_path), timeout=20000)
        if stage:
            stage('Đã chọn ảnh tham chiếu · đang xác nhận tệp đính kèm')
        deadline = time.monotonic() + 20
        await self._resettable_await(asyncio.sleep(0.8))
        while time.monotonic() < deadline:
            self._assert_no_manual_reset()
            if await candidates.count() == 1:
                files = await candidates.first.evaluate(
                    '(e) => Array.from(e.files || []).map(f => f.name)')
                if image_path.name in files:
                    return
            previews = await parent.evaluate(preview_js)
            if any(preview not in previous_previews for preview in previews):
                return
            await asyncio.sleep(0.4)
        raise RuntimeError('Muse chưa xác nhận ảnh tham chiếu MỚI sau 20 giây. '
                           'Kiểm tra ảnh đính kèm trong ô chat trước khi tiếp tục.')

    async def _video_urls(self, page) -> set[str]:
        urls = await page.evaluate(VIDEO_LOCATOR_JS)
        return {u for u in urls if isinstance(u, str) and _safe_muse_link(u)}

    async def _new_reply_videos(self, page, before_assistants: int) -> tuple[int, set[str]]:
        """Only scan media in assistant replies appended after THIS job's prompt."""
        data = await page.evaluate(REPLY_VIDEO_JS, before_assistants)
        urls = set()
        for url in data.get('urls', []):
            if isinstance(url, str) and (url.startswith('blob:') or _safe_muse_link(url)):
                urls.add(url)
        # A video card may expose both a direct MP4 and a blob preview.
        # Prefer the direct downloadable MP4, without treating these as two videos.
        direct = {u for u in urls if not u.startswith('blob:')}
        if len(direct) == 1:
            urls = direct
        return int(data.get('newMessages', 0)), urls

    async def _save_browser_source(self, page, url: str, output: Path) -> None:
        """Transfer a blob or verified player URL from its owning Chrome page."""
        assert_fresh_output(output)
        temp = output.with_name(output.stem + '.incomplete.mp4')
        try:
            info = await self._resettable_await(page.evaluate('''async (url) => {
              const u = new URL(url);
              if (u.protocol === 'blob:' ? u.origin !== location.origin :
                  (u.protocol !== 'https:' || u.username || u.password))
                throw new Error('unsupported video source');
              const controller = new AbortController();
              window.__museMediaAbort = controller;
              const r = await fetch(url, {credentials: 'same-origin',
                signal: AbortSignal.any([controller.signal, AbortSignal.timeout(60000)])});
              if (!r.ok || r.status === 206) throw new Error('source fetch failed or partial');
              const maxBytes = MAX_BYTES;
              if (Number(r.headers.get('content-length')) > maxBytes)
                throw new Error('source exceeds size limit');
              const reader = r.body.getReader();
              const chunks = [];
              let size = 0;
              while (true) {
                const {value, done} = await reader.read();
                if (done) break;
                size += value.byteLength;
                if (size > maxBytes) {
                  await reader.cancel();
                  throw new Error('source exceeds size limit');
                }
                chunks.push(value);
              }
              if (controller.signal.aborted) throw new Error('transfer canceled');
              window.__museBlobTransfer = new Blob(chunks);
              return {size};
            }'''.replace('MAX_BYTES', str(MAX_VIDEO_BYTES)), url))
            size = int(info['size'])
            if not 1024 <= size <= MAX_VIDEO_BYTES:
                raise ValueError('Nguồn video rỗng hoặc quá lớn để tải tự động.')
            output.parent.mkdir(parents=True, exist_ok=True)
            with temp.open('wb') as f:
                for offset in range(0, size, 512 * 1024):
                    self._assert_no_manual_reset()
                    chunk = await self._resettable_await(page.evaluate('''async ([offset,end]) => {
                        const bytes = new Uint8Array(await window.__museBlobTransfer.slice(offset,end).arrayBuffer());
                        let binary = '';
                        for (let i=0;i<bytes.length;i+=32768)
                            binary += String.fromCharCode(...bytes.subarray(i,i+32768));
                        return btoa(binary);
                    }''', [offset, min(offset + 512 * 1024, size)]))
                    f.write(base64.b64decode(chunk, validate=True))
            if temp.stat().st_size != size:
                raise ValueError('Blob tải không đủ số byte Muse công bố.')
            self._assert_no_manual_reset()
            await self._resettable_await(asyncio.to_thread(commit_verified_mp4, temp, output, self._assert_no_manual_reset))
        finally:
            try:
                await page.evaluate('''() => {
                    window.__museMediaAbort?.abort();
                    delete window.__museMediaAbort;
                    delete window.__museBlobTransfer;
                }''')
            except Exception:
                pass
            temp.unlink(missing_ok=True)

    async def _try_player_source(self, page, source, output, stage=None):
        """Try the source of a player already attributed to this prompt."""
        if not source.startswith(('blob:', 'https://')):
            return False
        if stage:
            stage('Đang tải MP4 trực tiếp từ nguồn phát của video')
        try:
            await self._save_browser_source(page, source, output)
            return True
        except (ResetRequested, FileExistsError):
            raise
        except Exception:
            if output.exists():
                raise
            return False

    async def _save_download_button(self, page, before_assistants: int, output: Path,
                                    stage=None) -> None:
        """Direct Download control inside this scene's one new reply."""
        msg = await self._select_new_reply(page, before_assistants)
        if await msg.locator('video').count() > 1:
            raise VideoAttributionError('Phản hồi mới có nhiều thẻ video; chưa xác định được bản cuối.')
        direct = await self._only_visible(msg.locator(DOWNLOAD_CONTROL_SELECTOR))
        if direct is None:
            raise RuntimeError('Không có đúng một nút Download trực tiếp trong phản hồi mới.')
        if callable(getattr(direct, 'evaluate', None)):
            href = await direct.evaluate('(el) => el.closest("a[href]")?.href || ""')
            if await self._try_player_source(page, href, output, stage):
                return
        await self._save_chrome_download(page, direct, output, stage=stage)

    async def _video_debug(self, page, output: Path, reason: str) -> None:
        """Local-only snapshot. Do not write share URLs or cookies to the log."""
        try:
            folder = output.parent / 'can_kiem_tra' / f'video_{output.stem}'
            folder.mkdir(parents=True, exist_ok=True)
            signals = await page.evaluate('''() => ({
                a: document.querySelectorAll('a[href]').length,
                videos: document.querySelectorAll('video').length,
                sources: document.querySelectorAll('video source,source').length,
                downloadButtons: document.querySelectorAll('[download],button[aria-label*="ownload"],a[aria-label*="ownload"]').length,
                mediaLinks: document.querySelectorAll('a[href*="/files/"]').length,
                assistantMessages: document.querySelectorAll('[data-message-item][data-message-role="assistant"]').length,
                blobSources: document.querySelectorAll('video[src^="blob:"],source[src^="blob:"]').length,
                moreControls: document.querySelectorAll('button[aria-label*="more" i],button[title*="more" i],button[aria-haspopup="menu"]').length,
                unmarkedVideos: document.querySelectorAll('video:not([data-muse-preexisting-video])').length
            })''')
            (folder / 'debug_video.json').write_text(json.dumps({
                'error': str(reason)[:500], 'page_host': urlparse(page.url).hostname,
                'signals': signals, 'note': 'No private URL or cookies captured. Do not share a screenshot without reviewing its contents.',
                'recommendation': 'If card detection fails, capture the Muse reply containing the final video and its three-dot menu.'
            }, ensure_ascii=False, indent=2), encoding='utf-8')
            try:
                await page.screenshot(path=str(folder / 'muse_video.png'), full_page=False, timeout=8000)
            except Exception:
                pass
        except Exception:
            # A diagnostic cannot replace the original error.
            pass

    async def _wait_for_new_video(self, page, old: set[str], timeout_seconds: int,
                                  stage=None, excluded_text: str = '', before_assistants: int | None = None,
                                  settle_seconds: float = 3.0,
                                  baseline_video_count: int | None = None,
                                  baseline_video_sources: set[str] | None = None,
                                  baseline_alerts: set[str] | None = None,
                                  baseline_delivery_count: int | None = None) -> str:
        start = time.monotonic()
        stable_url = None
        stable_since = 0.0
        last_status = -1
        download_button_seen_at = None
        card_seen_at = None
        fallback_card_seen_at = None
        ambiguous_card_seen_at = None
        last_reply_count = -1
        ambiguous_links_since = None
        scoped_player_key = None
        fresh_source_seen_at = None
        fresh_source_key = None
        old_keys = {_media_identity(u) for u in old | (baseline_video_sources or set())}
        poll_errors = 0
        saw_chat_turn = False
        def eligible(urls):
            unique = {}
            for url in sorted(urls):
                key = _media_identity(url)
                if key not in old_keys and url not in excluded_text:
                    unique[key] = url
            return set(unique.values())

        while time.monotonic() - start < timeout_seconds:
            self._assert_no_manual_reset()
            try:
                new_count = 0
                turn_mode = 'legacy'
                if before_assistants is not None and excluded_text:
                    if baseline_delivery_count is not None:
                        delivery_errors = page.get_by_text(DELIVERY_FAILURE).and_(page.locator(':visible'))
                        if await delivery_errors.count() > baseline_delivery_count:
                            raise VideoAttributionError('Muse báo Delivery not confirmed cho prompt vừa gửi.')
                    turn = await page.evaluate(TURN_STATE_JS, excluded_text)
                    alerts = await page.locator(MUSE_ALERT_SELECTOR).all_inner_texts()
                    replies = await page.locator(NEW_REPLY_SELECTOR).all_inner_texts()
                    fresh = [*replies[before_assistants:],
                             *(alert for alert in alerts if alert not in (baseline_alerts or set()))]
                    for message in fresh:
                        message = ' '.join(message.split())
                        if re.search(r'\b(?:daily (?:usage |generation |video )?limit|limit (?:for|today|per day)|daily quota|24[-–\s]+hours?\s+(?:video\s+)?limit)\b|(?:giới hạn|hạn mức)\s+(?:trong |hằng |hàng |mỗi )?ngày', message, re.I):
                            raise SiteBlocked(f'Muse báo giới hạn ngày: {message[:350]}')
                        if re.search(r'usage limit|out of usage|quota exceeded|too many requests|rate limit|you have reached your limit|hết hạn mức', message, re.I):
                            raise SiteBlocked(f'Muse báo giới hạn sử dụng: {message[:350]}')
                    if isinstance(turn, dict):
                        turn_mode = turn['mode']
                        saw_chat_turn |= turn_mode != 'legacy'
                        if turn['busy'] or turn_mode == 'pending' or (saw_chat_turn and turn_mode == 'legacy'):
                            stable_url = fresh_source_seen_at = card_seen_at = download_button_seen_at = None
                            ambiguous_card_seen_at = ambiguous_links_since = fallback_card_seen_at = None
                            if stage and last_status != -2:
                                stage('Đang chờ Muse hoàn tất phản hồi của prompt vừa gửi')
                                last_status = -2
                            await asyncio.sleep(1.5)
                            continue
                if before_assistants is not None:
                    new_count, new_urls = await self._new_reply_videos(page, before_assistants)
                    new_urls = eligible(new_urls)
                    if new_count != last_reply_count:
                        # A final, duration-corrected reply supersedes the draft.
                        last_reply_count = new_count
                        stable_url = None
                        stable_since = 0.0
                        card_seen_at = None
                        download_button_seen_at = None
                        fallback_card_seen_at = None
                    # Muse sometimes uses a different message markup, or
                    # replaces the last reply instead of appending it. A
                    # newly-appeared *unique* direct Muse file link is still
                    # observable from the pre-Send URL baseline.
                    if not new_urls and turn_mode == 'legacy':
                        new_urls = eligible(await self._video_urls(page))
                else:
                    new_urls = eligible(await self._video_urls(page))
                poll_errors = 0
            except (ResetRequested, SiteBlocked, VideoAttributionError):
                raise
            except Exception as exc:
                poll_errors += 1
                turn_mode = 'pending'
                new_urls = set()
                if poll_errors >= 8:
                    raise VideoAttributionError(
                        'Không đọc được trạng thái phản hồi Muse liên tiếp; '
                        f'lỗi trình duyệt: {type(exc).__name__}. '
                        'Dừng để không gửi prompt trùng.') from exc
            if before_assistants is not None and not new_urls and turn_mode == 'legacy':
                fresh_count = 0
                # Independently of assistant count: Muse can re-use the OLD
                # player element and update its source after finishing. This
                # must not wait for 1800s just because video count is constant.
                try:
                    fingerprint = await page.evaluate(
                        FRESH_VIDEO_CANDIDATE_JS, list(baseline_video_sources or []))
                    fresh_count = int(fingerprint.get('count', 0))
                    if fresh_count == 1:
                        key = fingerprint.get('key')
                        if fresh_source_seen_at is None or fresh_source_key != key:
                            fresh_source_key = key
                            fresh_source_seen_at = time.monotonic()
                            if stage: stage('Muse đã trả video mới · kiểm tra ổn định trước khi tải')
                        elif time.monotonic() - fresh_source_seen_at >= max(8, settle_seconds):
                            return '__NEW_UNSCOPED_VIDEO_CARD__'
                    else:
                        fresh_source_seen_at = None
                    if fresh_count > 1:
                        # Allow a later final reply to disambiguate; don't
                        # click the last player based on DOM order alone.
                        if ambiguous_card_seen_at is None:
                            ambiguous_card_seen_at = time.monotonic()
                    else:
                        ambiguous_card_seen_at = None
                except ResetRequested:
                    raise
                except VideoAttributionError:
                    raise
                except Exception:
                    pass
                # If the player has no source at all, keep the conservative
                # DOM-count + pre-send-marker fallback from v1.3.5.
                try:
                    new_cards = page.locator('video:not([data-muse-preexisting-video])')
                    card_count = await new_cards.count()
                    total_count = await page.locator('video').count()
                    # DOM-only fallback is safe ONLY when the page gained one
                    # video since Send. React often remounts all old videos and
                    # makes them look 'new'; previously this crashed at 0s.
                    net_one_new = (baseline_video_count is not None and
                                   total_count == baseline_video_count + 1)
                    # Also reject re-mounted old media when its src stays the
                    # same even though Muse recycled the DOM node.
                    latest_src = ''
                    if net_one_new and card_count == 1:
                        try:
                            latest_src = await new_cards.first.evaluate(
                                '(v) => v.currentSrc || v.src || v.querySelector("source")?.src || ""')
                        except Exception:
                            pass
                    safe_single = (net_one_new and card_count == 1 and not latest_src
                                   and fresh_count == 0)
                    if safe_single:
                        ambiguous_card_seen_at = None
                        if fallback_card_seen_at is None:
                            fallback_card_seen_at = time.monotonic()
                        elif time.monotonic() - fallback_card_seen_at >= max(10, settle_seconds):
                            return '__NEW_UNSCOPED_VIDEO_CARD__'
                    else:
                        fallback_card_seen_at = None
                except ResetRequested:
                    raise
                except RuntimeError:
                    raise
                except Exception:
                    pass
            if (before_assistants is not None and new_count > 0 and
                    len(new_urls) != 1):
                try:
                    msg = await self._select_new_reply(page, before_assistants)
                    direct = msg.locator(DOWNLOAD_CONTROL_SELECTOR)
                    more = msg.locator(MORE_CONTROL_SELECTOR)
                    media_count = await msg.locator(VIDEO_CARD_SELECTOR).count()
                    players = msg.locator('video')
                    player_count = await players.count()
                    if len(new_urls) > 1:
                        # Text links can include old drafts or alternate URLs.
                        # Resolve ambiguity only via the reply's single fresh player.
                        source = await players.first.evaluate(PLAYER_SOURCE_JS) if player_count == 1 else ''
                        if not source or not eligible({source}):
                            card_seen_at = download_button_seen_at = None
                            raise ValueError('Không có nguồn phát duy nhất để phân biệt các liên kết.')
                        key = _media_identity(source)
                        if key != scoped_player_key:
                            scoped_player_key = key
                            card_seen_at = download_button_seen_at = None
                    # Avoid polling for the full 30min if a playable video card
                    # already exists but lacks a public MP4 URL.
                    if player_count <= 1 and await self._only_visible(direct) is not None:
                        if download_button_seen_at is None:
                            download_button_seen_at = time.monotonic()
                        elif time.monotonic() - download_button_seen_at > settle_seconds:
                            return '__NEW_REPLY_DOWNLOAD_BUTTON__'
                    elif player_count <= 1 and media_count > 0 and (await more.count() > 0 or player_count == 1):
                        download_button_seen_at = None
                        if card_seen_at is None:
                            card_seen_at = time.monotonic()
                        elif time.monotonic() - card_seen_at > max(5, settle_seconds):
                            return '__NEW_REPLY_VIDEO_MENU__'
                    else:
                        download_button_seen_at = None
                        card_seen_at = None
                except ResetRequested:
                    raise
                except Exception:
                    pass
            if len(new_urls) > 1:
                # The same prompt may produce a draft and a corrected/trimmed
                # final clip. Keep observing for a later *scoped* assistant
                # reply instead of failing immediately at t=0 or guessing.
                stable_url = None
                if ambiguous_links_since is None:
                    ambiguous_links_since = time.monotonic()
                    if stage: stage('Muse có nhiều bản video · đợi bản cuối cùng đã cắt')
                elif turn_mode == 'legacy' and time.monotonic() - ambiguous_links_since >= max(30, 2 * settle_seconds):
                    raise VideoAttributionError('Muse còn nhiều MP4 trong phản hồi mới; '
                        'chưa xác định được bản cuối. Cảnh cần kiểm tra.')
                await asyncio.sleep(1.5)
                continue
            ambiguous_links_since = None
            if len(new_urls) == 1:
                url = next(iter(new_urls))
                if _media_identity(url) != stable_url:
                    stable_url = _media_identity(url)
                    stable_since = time.monotonic()
                elif time.monotonic() - stable_since > settle_seconds:
                    return url
            else:
                stable_url = None
            try:
                body = (await page.locator('body').inner_text(timeout=2500))[:3500].lower()
            except Exception:
                body = ''
            if any(t in body for t in ('captcha', 'verify you are human', 'quota exceeded',
                                       'daily limit reached', 'you have reached your limit',
                                       'too many requests', 'rate limit')):
                raise SiteBlocked('Muse yêu cầu xác minh hoặc báo hết hạn mức; dừng để bạn kiểm tra.')
            seconds = int(time.monotonic() - start)
            if stage and seconds // 20 != last_status:
                last_status = seconds // 20
                stage(f'Đang tìm video MP4 mới từ Muse · {seconds}s / {timeout_seconds}s')
            await asyncio.sleep(1.5)
        if saw_chat_turn or ambiguous_card_seen_at is not None or ambiguous_links_since is not None:
            raise VideoAttributionError('Hết thời gian chờ nhưng chưa xác nhận được MP4 của prompt vừa gửi. '
                                        'Kiểm tra kết quả trong chat Muse trước khi gửi lại.')
        raise TimeoutError('Muse có thể đã tạo video, nhưng app không tìm thấy liên kết MP4 MỚI trong phản hồi. Hãy tải thủ công, rồi gán video đúng prompt trong GridView.')

    async def _save_video_from_url(self, page, url: str, output: Path):
        self._assert_no_manual_reset()
        assert_fresh_output(output)
        if url.startswith('blob:'):
            return await self._save_browser_source(page, url, output)
        if not _safe_muse_link(url):
            raise ValueError('Liên kết MP4 không thuộc Muse. Không tự tải từ nguồn không tin cậy.')
        response = None
        try:
            # BrowserContext request shares Muse cookies. Download is buffered
            # by Playwright; bound size and make both awaits PAUSE-interruptible.
            response = await self._resettable_await(page.context.request.get(url, timeout=180000))
            if not response.ok:
                raise RuntimeError(f'Muse trả HTTP {response.status} khi tải video.')
            header_length = response.headers.get('content-length', '').strip()
            if header_length.isdigit() and int(header_length) > MAX_VIDEO_BYTES:
                raise ValueError('Video lớn hơn giới hạn an toàn 800 MB.')
            data = await self._resettable_await(response.body())
            if header_length.isdigit() and len(data) != int(header_length):
                raise ValueError('MP4 tải thiếu byte so với Content-Length của Muse.')
            if len(data) < 1024 or len(data) > MAX_VIDEO_BYTES or data[4:8] != b'ftyp':
                raise ValueError('Muse không trả MP4 hợp lệ hoặc video quá lớn.')
            output.parent.mkdir(parents=True, exist_ok=True)
            temp = output.with_name(output.stem + '.incomplete.mp4')
            try:
                # Yield regularly, so Pause interrupts even when writing a
                # large Playwright response to disk.
                with temp.open('wb') as destination:
                    for offset in range(0, len(data), 1024 * 1024):
                        self._assert_no_manual_reset()
                        destination.write(data[offset:offset + 1024 * 1024])
                        if offset % (8 * 1024 * 1024) == 0:
                            await asyncio.sleep(0)
                self._assert_no_manual_reset()
                await self._resettable_await(asyncio.to_thread(commit_verified_mp4, temp, output, self._assert_no_manual_reset))
            finally:
                temp.unlink(missing_ok=True)
        except ResetRequested:
            raise
        except (ValueError, FileExistsError):
            raise
        except Exception as exc:
            raise RuntimeError(f'Không tải được MP4 qua phiên Chrome Muse: '
                               f'{type(exc).__name__}. Có thể tải bằng trình duyệt và gán thủ công.') from exc
        finally:
            if response is not None:
                try:
                    await response.dispose()
                except Exception:
                    pass

    async def _download_current_result(self, page, url: str, before_assistants: int,
                                       output: Path, baseline_video_count: int,
                                       baseline_video_sources: set[str], stage=None) -> None:
        """Download a detected result. Never submit another prompt here."""
        if url in ('__NEW_REPLY_DOWNLOAD_BUTTON__', '__NEW_REPLY_VIDEO_MENU__'):
            reply = await self._select_new_reply(page, before_assistants)
            players = reply.locator('video')
            if await players.count() == 1:
                source = await players.first.evaluate(PLAYER_SOURCE_JS)
                old_sources = {_media_identity(u) for u in baseline_video_sources}
                if source and _media_identity(source) not in old_sources:
                    if _safe_muse_link(source):
                        try:
                            await self._save_video_from_url(page, source, output)
                            return
                        except (ResetRequested, FileExistsError):
                            raise
                        except Exception:
                            if output.exists():
                                raise
                    if await self._try_player_source(page, source, output, stage):
                        return
        if url == '__NEW_REPLY_DOWNLOAD_BUTTON__':
            try:
                await self._save_download_button(page, before_assistants, output, stage=stage)
            except (ResetRequested, FileExistsError):
                raise
            except Exception:
                if output.exists():
                    raise
                await self._save_muse_menu_download(page, before_assistants, output, stage=stage)
        elif url == '__NEW_REPLY_VIDEO_MENU__':
            try:
                await self._save_muse_menu_download(page, before_assistants, output, stage=stage)
            except ResetRequested:
                raise
            except Exception as scoped_exc:
                mode = await page.evaluate('() => document.documentElement.dataset.museTurnMode')
                if mode in ('anchored', 'pending'):
                    raise VideoAttributionError(
                        'Không tải được qua menu trong phản hồi của prompt vừa gửi. '
                        f'Lỗi: {type(scoped_exc).__name__}') from scoped_exc
                try:
                    await self._save_unscoped_new_video(
                        page, output, stage=stage,
                        baseline_video_count=baseline_video_count,
                        baseline_video_sources=baseline_video_sources)
                except ResetRequested:
                    raise
                except Exception as fallback_exc:
                    raise VideoAttributionError(
                        'Không tải được từ nút trong phản hồi hoặc video mới: '
                        f'{type(scoped_exc).__name__}; {type(fallback_exc).__name__}') from fallback_exc
        elif url == '__NEW_UNSCOPED_VIDEO_CARD__':
            await self._save_unscoped_new_video(
                page, output, stage=stage,
                baseline_video_count=baseline_video_count,
                baseline_video_sources=baseline_video_sources)
        else:
            try:
                await self._save_video_from_url(page, url, output)
            except (ResetRequested, FileExistsError):
                raise
            except Exception as direct_exc:
                if output.exists():
                    raise
                if _safe_muse_link(url) and await self._try_player_source(page, url, output, stage):
                    return
                # A file link can expire while its player still has a usable
                # blob or playback URL in the same reply.
                try:
                    reply = await self._select_new_reply(page, before_assistants)
                    players = reply.locator('video')
                    if await players.count() == 1:
                        source = await players.first.evaluate(PLAYER_SOURCE_JS)
                        old_sources = {_media_identity(u) for u in baseline_video_sources}
                        if (source and _media_identity(source) not in old_sources | {_media_identity(url)}
                                and await self._try_player_source(page, source, output, stage)):
                            return
                except (ResetRequested, FileExistsError):
                    raise
                except Exception:
                    if output.exists():
                        raise
                if stage: stage('Nguồn MP4 chưa tải được · thử nút tải tự động trong phản hồi')
                try:
                    await self._save_download_button(page, before_assistants, output, stage=stage)
                    return
                except (ResetRequested, FileExistsError):
                    raise
                except Exception:
                    if output.exists():
                        raise
                try:
                    await self._save_muse_menu_download(page, before_assistants, output, stage=stage)
                except (ResetRequested, FileExistsError):
                    raise
                except Exception as menu_exc:
                    raise VideoAttributionError(
                        'Không tải được từ URL và menu video mới: '
                        f'{type(direct_exc).__name__}; {type(menu_exc).__name__}') from menu_exc

    async def _one_video(self, page, prompt, sel, output, timeout_seconds, stage=None,
                         reference_image=None):
        target_duration = requested_duration(prompt)
        duration_instruction = (
            f'Produce a FINAL clip of {target_duration:.2f} seconds. '
            'After rendering, measure the actual duration and, if needed, trim '
            'it to this exact duration before providing the final downloadable '
            'MP4. The initial untrimmed draft is NOT the final result.\n\n'
            if target_duration is not None else ''
        )
        video_request = ('Pause all other work in this conversation and process only the prompt '
                         'below. Do not continue, retry, or return results from any earlier request. '
                         'The MP4 you return must be created from this prompt alone.\n\n'
                         'Create a VIDEO clip, not a still image. Return one completed '
                         'downloadable MP4 video for this scene. Preserve the scene '
                         'details exactly as specified.\n\n' +
                         duration_instruction + prompt)
        async with self._composer_lock:
            self._assert_no_manual_reset()
            field = await self._wait_for_prompt_field(page, sel['prompt'])
            self._assert_no_manual_reset()
            before = await self._video_urls(page)
            before_assistants = await page.locator(NEW_REPLY_SELECTOR).count()
            baseline_alerts = set(await page.locator(MUSE_ALERT_SELECTOR).all_inner_texts())
            delivery_errors = page.get_by_text(DELIVERY_FAILURE).and_(page.locator(':visible'))
            baseline_delivery_count = await delivery_errors.count()
            baseline_video_count = await page.locator('video').count()
            baseline_video_sources = set(await page.evaluate('''() =>
              [...document.querySelectorAll('video')].flatMap(v => [
                v.currentSrc, v.getAttribute('src'),
                v.querySelector('source')?.src,
                v.querySelector('source')?.getAttribute('src')
              ]).filter(Boolean)'''))
            # Conservative DOM fallback for Muse skins lacking message-role attrs.
            # Never use a global 'last video' that existed before this request.
            await page.evaluate("""() => {
                for (const v of document.querySelectorAll('video'))
                    v.setAttribute('data-muse-preexisting-video', '1');
            }""")
            if reference_image is not None:
                if stage:
                    stage('Đang tải ảnh tham chiếu hoặc frame nối cảnh lên Muse…')
                await self._attach_video_reference(page, field, reference_image, stage=stage)
                video_request = ('Use the ATTACHED IMAGE as the FIRST FRAME / visual starting point '
                                 'of the next video. Preserve character identity, palette, environment '
                                 'and camera continuity unless the scene description changes them.\n\n'
                                 + video_request)
            if stage:
                stage('Đang nhập prompt VIDEO')
            self._assert_no_manual_reset()
            await field.fill(video_request, timeout=12000)
            self._assert_no_manual_reset()
            actual = (await field.input_value() if await field.evaluate('(el) => el.matches("input,textarea")')
                      else await field.inner_text())
            if actual.strip() != video_request.strip():
                raise RuntimeError('Ô Muse chưa nhận đủ prompt video.')
            button = await self._wait_for_send_after_fill(page, sel['generate'])
            if stage:
                stage('Đang gửi yêu cầu VIDEO')
            self._assert_no_manual_reset()
            await page.evaluate('''() => {
              delete document.documentElement.dataset.museTurnMode;
              for (const el of document.querySelectorAll(
                '[data-message-role="user"],[data-message-author-role="user"],[data-role="user"]'))
                el.setAttribute('data-muse-before-send-user', '');
            }''')
            await button.click(timeout=15000)
        if stage: stage('Đã gửi prompt VIDEO thành công đến Muse · đang đợi kết quả')
        try:
            if stage:
                stage('Muse đang tạo, kiểm tra và cắt video theo thời lượng prompt…')
            # Muse may post a draft, then later verify/trim and return an
            # updated MP4. Allow a brief settling interval for corrections.
            settle = 12.0 if requested_duration(prompt) is not None else 4.0
            url = await self._wait_for_new_video(page, before, min(timeout_seconds, 240), stage,
                                                  excluded_text=video_request,
                                                  before_assistants=before_assistants,
                                                  settle_seconds=settle,
                                                  baseline_video_count=baseline_video_count,
                                                  baseline_video_sources=baseline_video_sources,
                                                  baseline_alerts=baseline_alerts,
                                                  baseline_delivery_count=baseline_delivery_count)
            self._assert_no_manual_reset()
            if stage:
                stage('Đã nhận diện MP4 mới · đang tải và kiểm tra file')
            # A final video sometimes becomes downloadable AFTER its player
            # appears. Retry DOWNLOAD in this same chat without ever sending
            # the prompt twice. Re-detect the current final version each time.
            retry_deadline = time.monotonic() + 300
            next_attempt_at = time.monotonic()
            download_attempt = 0
            while True:
                self._assert_no_manual_reset()
                try:
                    if download_attempt:
                        delay = max(0, next_attempt_at - time.monotonic())
                        if stage:
                            stage(f'Chờ Muse chuẩn bị MP4 thêm {delay:.0f}s trước lần tải '
                                  f'{download_attempt+1} trong cùng cuộc trò chuyện')
                        await self._resettable_await(asyncio.sleep(delay))
                    next_attempt_at = time.monotonic() + 30
                    if download_attempt:
                        url = await self._wait_for_new_video(
                            page, before, max(0, min(30, retry_deadline - time.monotonic())), stage,
                            excluded_text=video_request,
                            before_assistants=before_assistants,
                            settle_seconds=min(settle, 5.0),
                            baseline_video_count=baseline_video_count,
                            baseline_video_sources=baseline_video_sources)
                    turn = await page.evaluate(TURN_STATE_JS, video_request)
                    if (turn['mode'] != 'anchored' or turn['busy']
                            or url == '__NEW_UNSCOPED_VIDEO_CARD__'):
                        raise VideoAttributionError(
                            'Chưa xác nhận được video thuộc phản hồi của prompt vừa gửi.')
                    await self._download_current_result(
                        page, url, before_assistants, output,
                        baseline_video_count, baseline_video_sources, stage=stage)
                    break
                except ResetRequested:
                    raise
                except SiteBlocked:
                    raise
                except Exception as download_exc:
                    # A legitimate MP4 already written is never overwritten.
                    # If its duration is invalid, the later duration audit
                    # handles it; don't re-download on top of a saved MP4.
                    if JobJournal._valid_image(output):
                        raise
                    if max(time.monotonic(), next_attempt_at) >= retry_deadline:
                        raise VideoAttributionError(
                            f'Muse đã có video nhưng không tự tải được sau {download_attempt+1} lần '
                            'thử trong khung tải lại 5 phút. Cảnh cần kiểm tra. '
                            f'Lỗi cuối: {type(download_exc).__name__}') from download_exc
                    if stage:
                        stage('Video đã xuất hiện nhưng nút/file tải chưa sẵn sàng · '
                              f'sẽ thử lại trong chat hiện tại ({type(download_exc).__name__})')
                    download_attempt += 1
            if stage:
                stage('MP4 đã tải · đang kiểm tra thời lượng yêu cầu')
            audit = await asyncio.to_thread(ensure_video_duration, output, prompt)
            if stage and audit['action'] == 'trimmed_locally':
                stage(f'MP4 ban đầu {audit["downloaded_seconds"]:.2f}s · đã cắt đúng '
                      f'{audit["requested_seconds"]:.2f}s')
            if stage:
                stage('Video MP4 cuối cùng đã lưu, kiểm tra thời lượng và xác minh')
        except PauseRequested:
            # Immediate PAUSE must not wait for debug screenshot or re-download.
            raise
        except Exception as exc:
            await self._video_debug(page, output, str(exc))
            raise
