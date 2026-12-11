"""Muse Video Parallel Studio — isolated video-only Windows desktop app.

Each file TXT has one UI tab. Each running file claims one dedicated persistent
Chrome profile (one account). Tabs run concurrently; scenes inside a tab run
sequentially when last-frame chaining is enabled. Settings/dependencies are
shared, while Chrome/cache never share with MuseBatchStudio image app.
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from pathlib import Path
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk, filedialog, messagebox
from PIL import Image, ImageDraw, ImageColor, ImageTk

from engine.browser import BrowserWorker
from engine.core import RunOptions, JobJournal, read_jobs_snapshot, load_prompts
from engine.folder_queue import prepare_source_folders, status_for, journal_for, write_batch_result, rearm_unfinished_for_manual_resume
from coordinator import BACKUP_WAIT_SECONDS, BackupRun, FileScheduler
from account_picker import AccountPicker, account_limit_active, daily_limit_active
from mobile_control import MobileControl
from settings_store import app_data_root, get_settings, save_settings, next_account, import_batch_accounts
from diagnostics import DiagnosticLog
import sys

IS_MAC = sys.platform == 'darwin'
UI_FONT = 'Helvetica Neue' if IS_MAC else 'Segoe UI'
MONO_FONT = 'Menlo' if IS_MAC else 'Consolas'


BG = '#171624'
SIDEBAR = '#1d1b2b'
PANEL = '#222132'
PANEL2 = '#2a293a'
CARD = '#262538'
BORDER = '#3b394f'
FG = '#f4f2fb'
MUTED = '#b9b5c9'
ACCENT = '#ff7c3c'
CYAN = '#21d0dc'
GREEN = '#31c7a4'
AMBER = '#f2b45f'
RED = '#f07485'


def reveal(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        import subprocess
        subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(path)])


ALLOWED_COUNTRIES = {'CA': 'Canada', 'US': 'Mỹ', 'JP': 'Nhật'}
def _parse_trace(text):
    kv = dict(line.split('=', 1) for line in text.splitlines() if '=' in line)
    return kv.get('ip'), kv.get('loc')


def _json_parser(ip_key, country_key):
    return lambda text: (lambda d: (d.get(ip_key), d.get(country_key)))(json.loads(text))


# Most reliable first. Cloudflare's trace has no rate limit and no API key.
GEO_SERVICES = (
    ('https://www.cloudflare.com/cdn-cgi/trace', _parse_trace),
    ('https://1.1.1.1/cdn-cgi/trace', _parse_trace),
    ('https://ipwho.is/', _json_parser('ip', 'country_code')),
    ('https://ipinfo.io/json', _json_parser('ip', 'country')),
    ('https://api.country.is/', _json_parser('ip', 'country')),
    ('https://ipapi.co/json/', _json_parser('ip', 'country_code')),
    ('https://api.ip.sb/geoip', _json_parser('ip', 'country_code')),
)
_GEO_CACHE = {'at': 0.0, 'value': None}


def detect_public_country(timeout=6):
    """Return (ip, country_code) of this machine's public IP, or raise OSError.

    Tries several services; the check passes as soon as ONE answers. A successful
    answer is reused for 20s so repeated clicks do not hit rate limits (HTTP 429).
    """
    import ssl
    import urllib.request
    if _GEO_CACHE['value'] and time.time() - _GEO_CACHE['at'] < 20:
        return _GEO_CACHE['value']
    try:
        import certifi  # type: ignore
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    failures = []
    for url, parse in GEO_SERVICES:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                ip, country = parse(resp.read().decode('utf-8'))
            if country:
                value = (str(ip or '?'), str(country).upper())
                _GEO_CACHE.update(at=time.time(), value=value)
                return value
            failures.append(f'{url.split("/")[2]}: thiếu quốc gia')
        except Exception as exc:  # try next service
            failures.append(f'{url.split("/")[2]}: {str(exc)[:60]}')
    raise OSError('Không kiểm tra được IP/quốc gia (đã thử ' + str(len(failures)) + ' dịch vụ): '
                  + ' | '.join(failures[:4]))


_MONTHS = {m: i for i, m in enumerate(
    ('jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'), 1)}


def classify_account_error(text):
    t = (text or '').lower()
    if re.search(r'giới hạn ngày|giới hạn sử dụng|hạn mức|video limit|daily limit|usage limit|quota', t):
        return 'limit'
    if 'hết thời gian chờ' in t or 'timeout' in t or 'timed out' in t:
        return 'timeout'
    if 'đăng nhập' in t or 'sign in' in t or 'log in' in t:
        return 'login'
    if 'captcha' in t or 'xác minh' in t or 'chặn' in t:
        return 'blocked'
    if 'targetclosed' in t or 'target closed' in t or 'closed' in t or 'chrome chưa' in t:
        return 'browser'
    return 'other'


def parse_usage_reset(usage):
    """'... Đặt lại: Dec 14 ...' -> datetime.date (next occurrence), or None."""
    from datetime import date
    found = re.search(r'Đặt lại:\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})', usage or '')
    month = _MONTHS.get(found[1].lower()) if found else None
    if not month:
        return None
    today = date.today()
    try:
        when = date(today.year, month, int(found[2]))
    except ValueError:
        return None
    if (today - when).days > 30:
        when = when.replace(year=today.year + 1)
    return when


def renumber_accounts(accounts):
    """Name accounts 'Muse 1..N' by list order; keep email in 'email'."""
    changed = False
    for i, a in enumerate(accounts, 1):
        label = str(a.get('label', ''))
        if '@' in label and not a.get('email'):
            a['email'] = label
            changed = True
        if label != f'Muse {i}':
            a['label'] = f'Muse {i}'
            changed = True
    return changed


class RoundedButton(tk.Canvas):
    def __init__(self, parent, *, text, command, bg=PANEL2, fg=FG,
                 activebackground='#39374c', activeforeground=FG,
                 outline='',
                 outlinewidth=1,
                 glow='', shadow='', gradient=(),
                 roundness=9,
                 font=(UI_FONT, 9, 'bold'), padx=14, pady=10,
                 anchor='center', state='normal', cursor='hand2', **_):
        surface = parent.cget('background') if 'background' in parent.keys() else BG
        super().__init__(parent, background=surface, borderwidth=0, highlightthickness=0)
        self._appearance = dict(text=text, bg=bg, fg=fg, activebackground=activebackground,
                                activeforeground=activeforeground, outline=outline,
                                outlinewidth=outlinewidth, glow=glow, shadow=shadow,
                                gradient=gradient,
                                roundness=roundness, state=state)
        self._command = command
        self._font = tkfont.Font(root=self, font=font)
        self._padx, self._pady, self._anchor = padx, pady, anchor
        self._cursor = cursor
        self._hover = self._pressed = False
        self.bind('<Configure>', lambda _: self._paint())
        self.bind('<Enter>', lambda _: self._set_hover(True))
        self.bind('<Leave>', lambda _: self._set_hover(False))
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<ButtonRelease-1>', self._release)
        for event in ('<space>', '<Return>'):
            self.bind(event, lambda _: self.invoke())
        for event in ('<FocusIn>', '<FocusOut>'):
            self.bind(event, lambda _: self._paint())
        self._resize()

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
            cnf = None
        changed = {key: kwargs.pop(key) for key in tuple(kwargs) if key in self._appearance}
        changed = {key: value for key, value in changed.items() if self._appearance[key] != value}
        self._appearance.update(changed)
        result = super().configure(cnf, **kwargs) if cnf is not None or kwargs else None
        if changed:
            self._resize()
        return result

    config = configure

    def _resize(self):
        style = self._appearance
        enabled = style['state'] != 'disabled'
        super().configure(width=self._font.measure(style['text']) + 2*self._padx,
                          height=self._font.metrics('linespace') + 2*self._pady,
                          takefocus=int(enabled), cursor=self._cursor if enabled else '')
        self._paint()

    def _set_hover(self, hover):
        self._hover = hover
        self._paint()

    def _press(self, _event):
        if self._appearance['state'] != 'disabled':
            self._pressed = True
            self.focus_set()

    def _release(self, event):
        pressed, self._pressed = self._pressed, False
        if pressed and 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.invoke()

    def invoke(self):
        if self._appearance['state'] != 'disabled':
            self._command()

    def _has_focus(self):
        # focus_get() raises KeyError when focus is inside Tk-internal widgets
        # (e.g. the Combobox 'popdown' list on macOS) -> compare path names.
        try:
            return str(self.tk.call('focus')) == str(self)
        except tk.TclError:
            return False

    def _paint(self):
        self.delete('button')
        w, h = self.winfo_width() - 1, self.winfo_height() - 1
        if min(w, h) < 2:
            return
        style = self._appearance
        inset = max(2, (style['outlinewidth'] + 1) // 2)
        left, top = inset, inset
        right = w - inset
        bottom = h - inset - (2 if style['shadow'] else 0)
        r = min(style['roundness'], (right - left) // 2, (bottom - top) // 2)
        disabled = style['state'] == 'disabled'
        hover = self._hover and not disabled
        points = (left+r,top, right-r,top, right,top, right,top+r,
                  right,bottom-r, right,bottom, right-r,bottom,
                  left+r,bottom, left,bottom, left,bottom-r,
                  left,top+r, left,top)
        if style['shadow']:
            shadow_points = tuple(value + (2 if index % 2 else 0)
                                  for index, value in enumerate(points))
            self.create_polygon(*shadow_points, smooth=True, fill=style['shadow'],
                                outline='', tags='button')
        if style['glow']:
            self.create_polygon(*points, smooth=True, fill=style['bg'],
                                outline=style['glow'], width=3, tags='button')
        outline = CYAN if self._has_focus() and not disabled else (style['glow'] or style['outline'])
        if style['gradient']:
            start = ImageColor.getrgb(style['gradient'][0])
            end = ImageColor.getrgb(style['gradient'][1])
            strip = Image.new('RGB', (w + 1, 1))
            colors = []
            for x in range(w + 1):
                ratio = x / max(w, 1)
                color = tuple(round(a + (b - a) * ratio) for a, b in zip(start, end))
                colors.append(color)
            strip.putdata(colors)
            gradient = strip.resize((w + 1, h + 1))
            mask = Image.new('L', (w + 1, h + 1), 0)
            ImageDraw.Draw(mask).rounded_rectangle((left, top, right, bottom), radius=r, fill=255)
            gradient.putalpha(mask)
            self._gradient_image = ImageTk.PhotoImage(gradient)
            self.create_image(0, 0, anchor='nw', image=self._gradient_image, tags='button')
            if style['glow']:
                self.create_polygon(*points, smooth=True, fill='', outline=style['glow'],
                                    width=3, tags='button')
            if style['outline'] or style['glow']:
                self.create_polygon(*points, smooth=True, fill='', outline=outline,
                                    width=style['outlinewidth'], tags='button')
        else:
            self.create_polygon(*points, smooth=True,
                                fill=style['activebackground' if hover else 'bg'],
                                outline=outline, width=style['outlinewidth'], tags='button')
        self.create_text(self._padx if self._anchor == 'w' else w/2, h/2,
                         text=style['text'], anchor=self._anchor, font=self._font,
                         fill=MUTED if disabled else style['activeforeground' if hover else 'fg'],
                         tags='button')


def _enable_system_dpi():
    if os.name == 'nt':
        import ctypes
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


class VideoParallelApp(tk.Tk):
    def __init__(self):
        super().__init__()
        system_scaling = float(self.tk.call('tk', 'scaling'))
        self.tk.call('tk', 'scaling', system_scaling * 1.15)
        self.title('Muse Video Parallel Studio v1.3.40 · Thêm TK khi đang chạy')
        screen_width, screen_height = self.winfo_screenwidth(), self.winfo_screenheight()
        width = min(1480, max(1, screen_width - 48))
        height = min(900, max(1, screen_height - 100))
        self.geometry(f'{width}x{height}+{max(0,(screen_width-width)//2)}+24')
        self.minsize(min(1060,width), min(700,height))
        self.configure(bg=BG)
        self.data_root = app_data_root()
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.diagnostics = DiagnosticLog(self.data_root)
        self.account_phases: dict[str, str] = {}
        self.config_data = get_settings(self.data_root)
        migrate_timeout = not self.config_data.get('video_timeout_migrated')
        if migrate_timeout:
            if self.config_data.get('video_timeout') == 1800:
                self.config_data['video_timeout'] = 600
            self.config_data['video_timeout_migrated'] = True
        if renumber_accounts(self.config_data['accounts']) or migrate_timeout:
            save_settings(self.config_data, self.data_root)
        self.scheduler: FileScheduler | None = None
        self.lanes: dict[str, BrowserWorker] = {}
        self.manual_reopen_lanes: dict[str, BrowserWorker] = {}
        self.events: queue.Queue[tuple[str,str,object]] = queue.Queue()
        self.account_status: dict[str,str] = {}
        self.lane_errors: dict[str,str] = {}
        self.account_hazard: set[str] = set()
        self.account_picker = AccountPicker()
        self.account_usage = {
            account['id']: account['usage_snapshot']
            for account in self.config_data['accounts']
            if isinstance(account.get('usage_snapshot'), str) and account['usage_snapshot']
        }
        self.usage_due = {}
        self.account_notes = self._load_account_notes()
        self.usage_pending = set()
        self.usage_manual = set()
        self.mobile = None
        self.mobile_url = None
        self.tab_account_boxes: dict[str, RoundedButton] = {}
        self.tab_chain_vars = {}
        self.tab_account_limits = {}
        self.tab_open_batch_sizes = {}
        self.auto_runs = set()
        self.auto_limits = {}
        self.auto_slots = {}
        self.auto_closing = {}
        self.auto_tried = {}
        self.auto_failed_accounts = set()
        self.auto_blocked = set()
        self.tab_mode_controls = {}
        self.parallel_dialog = None
        self.parallel_runs = {}
        self.backup_runs: dict[str, BackupRun] = {}
        self.tab_pause_buttons: dict[str, RoundedButton] = {}
        self.pause_requested: dict[str, str] = {}  # account id -> tab key
        self.mobile_closing_accounts: set[str] = set()
        self.paused_tabs: set[str] = set()
        self.pause_resume_tabs: set[str] = set()
        self.running: dict[str,str] = {}  # account id => file key
        self.reset_pending: dict[str,str] = {}  # account id => exactly one tab to reset
        self.reset_restart_tabs: set[str] = set()  # next assigned Chrome must start a fresh chat
        self.waiting_reset_tabs: set[str] = set()  # priority queue when all Chrome are busy
        self.tab_frames: dict[str,tk.Frame] = {}
        self.tab_details: dict[str,tk.Label] = {}
        self.tab_stats: dict[str,list[tk.Label]] = {}
        self.tab_progress = {}
        self.tab_status: dict[str,tk.Label] = {}
        self.tab_galleries: dict[str,tk.Frame] = {}
        self.tab_pictures: dict[str,list[ImageTk.PhotoImage]] = {}
        self.tab_render_signatures: dict[str,tuple] = {}
        self.tab_gallery_refresh_at: dict[str,float] = {}
        self.tab_pages: dict[str,int] = {}
        self.tab_page_labels: dict[str,tk.Label] = {}
        self.cached_prompts: dict[str,list[str]] = {}
        self.tab_updated: set[str] = set()
        self.selected_key: str | None = None
        self.run_all_requested = False
        self.followup_tabs = []
        self.manual_stop = False
        self.last_frame_poll = 0
        self.last_summary_poll = 0.0
        self._file_tab_signature = None

        self.source_var = tk.StringVar(value=self.config_data.get('source_root',''))
        self.url_var = tk.StringVar(value=self.config_data.get('url','https://muse.ai/'))
        self.prompt_var = tk.StringVar(value=self.config_data['selectors']['prompt'])
        self.send_var = tk.StringVar(value=self.config_data['selectors']['generate'])
        self.new_chat_var = tk.StringVar(value=self.config_data['selectors'].get('new_chat',''))
        self.first_ref_var = tk.StringVar(value=self.config_data.get('first_reference',''))
        self.timeout_var = tk.IntVar(value=int(self.config_data.get('video_timeout',600)))
        self.pause_var = tk.IntVar(value=int(self.config_data.get('pause_seconds',15)))
        self.default_max_accounts_var = tk.IntVar(value=int(self.config_data.get('default_max_accounts',10)))
        self.default_open_batch_size_var = tk.IntVar(value=int(self.config_data.get('default_open_batch_size',20)))
        # Changing a default in Settings updates every tab immediately and is saved.
        self._defaults_save_job = None
        self.default_max_accounts_var.trace_add('write', lambda *_: self._apply_default_count(
            'default_max_accounts', self.default_max_accounts_var, self.tab_account_limits))
        self.default_open_batch_size_var.trace_add('write', lambda *_: self._apply_default_count(
            'default_open_batch_size', self.default_open_batch_size_var, self.tab_open_batch_sizes))
        self.summary_var = tk.StringVar(value='Chưa chọn thư mục. Chọn thư mục có promt_video/*.txt.')
        self.notice_var = tk.StringVar(value='Sẵn sàng · mỗi TXT = một tab = một Chrome')
        self.account_choice_var = tk.StringVar()
        self._style()
        self._draw()
        self.bind('<MouseWheel>', self._scroll_video_gallery, add='+')
        default_workspace=Path.home()/'MuseVideoParallelProjects'/'Batch_01'
        if Path(self.source_var.get()).expanduser()==default_workspace:
            default_workspace.mkdir(parents=True,exist_ok=True)
        if self.source_var.get() and Path(self.source_var.get()).is_dir():
            self._scan(silent=True)
        self.after(0, self._start_mobile)
        self.after(180, self._poll)
        self.protocol('WM_DELETE_WINDOW', self._exit)

    def _style(self):
        sty = ttk.Style(self)
        sty.theme_use('clam')
        tab_background = '#0b1020'
        sty.configure('File.TNotebook', background=tab_background, borderwidth=0,
                      bordercolor=tab_background, lightcolor=tab_background,
                      darkcolor=tab_background, tabmargins=(5, 5, 5, 3))
        sty.configure('File.TNotebook.Tab', background=tab_background, foreground=MUTED,
                      padding=(20,9), font=(UI_FONT,10,'bold'), borderwidth=1,
                      relief='solid', focuscolor=tab_background)
        sty.layout('File.TNotebook.Tab', [])
        sty.map('File.TNotebook.Tab',
                background=[('selected', '#7b2ed1'), ('active', '#172036')],
                foreground=[('selected', 'white'), ('active', FG)],
                lightcolor=[('selected', '#7b2ed1'), ('!selected', '#26314a')],
                bordercolor=[('selected', '#7b2ed1'), ('!selected', '#26314a')],
                darkcolor=[('selected', '#7b2ed1'), ('!selected', '#26314a')])
        sty.configure('Dark.Treeview', background=PANEL, fieldbackground=PANEL, foreground=FG,
                      rowheight=77, bordercolor=BORDER, font=(UI_FONT,10))
        sty.configure('Dark.Treeview.Heading', background=PANEL2, foreground=FG,
                      relief='flat', font=(UI_FONT,9,'bold'))
        sty.map('Dark.Treeview', background=[('selected', '#45405a')], foreground=[('selected',FG)])
        sty.configure('Horizontal.TProgressbar', background=CYAN, troughcolor=PANEL2, borderwidth=0)
        sty.configure('Vertical.TScrollbar', background=PANEL2, troughcolor=BG,
                      bordercolor=BG, arrowcolor=MUTED)
        sty.configure('Horizontal.TScrollbar', background=PANEL2, troughcolor=BG,
                      bordercolor=BG, arrowcolor=MUTED)
        sty.configure('Account.TCombobox', fieldbackground=SIDEBAR, background=PANEL2,
                      foreground=FG, arrowcolor=CYAN, padding=(10,9),
                      font=(UI_FONT,10,'bold'))
        sty.map('Account.TCombobox', fieldbackground=[('readonly',SIDEBAR)],
                foreground=[('readonly',FG)], selectforeground=[('readonly',FG)],
                selectbackground=[('readonly',SIDEBAR)])

    def _lbl(self, parent, text='', *, size=10, color=FG, bold=False, **kwargs):
        return tk.Label(parent,text=text,bg=parent.cget('bg') if 'bg' in parent.keys() else BG,
                        fg=color, font=(UI_FONT,size,'bold' if bold else 'normal'), **kwargs)

    def _button(self, parent, text, command, primary=False, warn=False, **kwargs):
        # Darker primary orange keeps white text crisp on Windows displays.
        bg = '#c94d1c' if primary else ('#69334a' if warn else PANEL2)
        return RoundedButton(parent,text=text,command=command, bg=bg,fg='white',
                         activebackground='#dc5b25' if primary else '#39374c', activeforeground='white',
                         relief='flat',font=(UI_FONT,11 if primary else 9,'bold'),bd=0,
                         padx=14,pady=10, cursor='hand2',**kwargs)

    def _entry(self, parent, variable, width=30):
        return tk.Entry(parent,textvariable=variable,bg=SIDEBAR,fg=FG,insertbackground='white',
                        relief='flat',highlightbackground=BORDER,highlightcolor=CYAN,highlightthickness=1,
                        font=(UI_FONT,10),width=width)

    def _panel(self, parent, pady=13):
        f = tk.Frame(parent,bg=PANEL,padx=16,pady=pady,
                     highlightbackground=BORDER,highlightthickness=1)
        return f

    def _show_main_page(self, page):
        self.queue_page.tkraise() if page == 'queue' else self.settings_page.tkraise()
        title = 'TỔNG QUAN VIDEO' if page == 'queue' else 'CÀI ĐẶT & TÀI KHOẢN'
        self.main_title_var.set(title)
        for key, button in self.main_nav_buttons.items():
            active = key == page
            button.configure(bg='#2c293d' if active else SIDEBAR,
                             fg=ACCENT if active else MUTED,
                             activebackground='#2c293d', activeforeground=ACCENT if active else FG)
            self.main_nav_marks[key].configure(bg=ACCENT if active else SIDEBAR)

    def _draw(self):
        shell=tk.Frame(self,bg=BG)
        shell.pack(fill='both',expand=True)
        sidebar=tk.Frame(shell,bg=SIDEBAR,highlightbackground=BORDER,highlightthickness=1)
        sidebar.pack(side='left',fill='y')
        brand=tk.Frame(sidebar,bg=SIDEBAR,padx=18,pady=24)
        brand.pack(fill='x')
        mark=tk.Label(brand,text='M',bg=ACCENT,fg='white',font=(UI_FONT,15,'bold'),
                      width=2,height=1,relief='flat')
        mark.pack(side='left')
        brand_text=tk.Frame(brand,bg=SIDEBAR)
        brand_text.pack(side='left',padx=10)
        self._lbl(brand_text,'MuseVideo',size=14,bold=True).pack(anchor='w')
        self._lbl(brand_text,'PARALLEL STUDIO',size=7,color=MUTED,bold=True).pack(anchor='w',pady=(2,0))
        self._lbl(sidebar,'WORKSPACE',size=8,color='#77738e',bold=True).pack(anchor='w',padx=20,pady=(24,9))
        self.main_nav_buttons={}
        self.main_nav_marks={}
        for key,label,icon in [('queue','Tổng quan video','▦'),('settings','Cài đặt & tài khoản','⚙')]:
            row=tk.Frame(sidebar,bg=SIDEBAR)
            row.pack(fill='x',padx=(10,0),pady=3)
            indicator=tk.Frame(row,bg=SIDEBAR,width=3)
            indicator.pack(side='left',fill='y')
            button=RoundedButton(row,text=f'{icon}   {label}',anchor='w',
                command=lambda k=key:self._show_main_page(k),bg=SIDEBAR,fg=MUTED,
                activebackground='#2c293d',activeforeground=FG,relief='flat',bd=0,
                padx=14,pady=13,font=(UI_FONT,10,'bold'),cursor='hand2')
            button.pack(side='left',fill='x',expand=True)
            self.main_nav_buttons[key]=button
            self.main_nav_marks[key]=indicator
        spacer=tk.Frame(sidebar,bg=SIDEBAR)
        spacer.pack(fill='both',expand=True)
        tk.Frame(sidebar,bg=BORDER,height=1).pack(fill='x',padx=18,pady=(4,12))
        tk.Label(sidebar,text='●  MAC DESKTOP' if IS_MAC else '●  WINDOWS DESKTOP',bg=SIDEBAR,fg=CYAN,
                 font=(UI_FONT,8,'bold'),anchor='w').pack(fill='x',padx=20,pady=(0,7))
        tk.Label(sidebar,text='v1.3.40  ·  MP4 WORKFLOW',bg=SIDEBAR,fg='#77738e',
                 font=(UI_FONT,8),anchor='w').pack(fill='x',padx=20,pady=(0,18))

        main=tk.Frame(shell,bg=BG)
        main.pack(side='left',fill='both',expand=True)
        header=tk.Frame(main,bg=BG,padx=24,pady=16)
        header.pack(fill='x')
        header_left=tk.Frame(header,bg=BG)
        header_left.pack(side='left',fill='x',expand=True)
        self.main_title_var=tk.StringVar(value='TỔNG QUAN VIDEO')
        tk.Label(header_left,textvariable=self.main_title_var,bg=BG,fg=FG,
                 font=(UI_FONT,17,'bold'),anchor='w').pack(anchor='w')
        tk.Label(header_left,text='Quản lý tác vụ video, tài khoản và trạng thái Chrome',
                 bg=BG,fg=MUTED,font=(UI_FONT,9),anchor='w').pack(anchor='w',pady=(4,0))
        status_chip=tk.Frame(header,bg=PANEL,padx=12,pady=8,
                             highlightbackground=BORDER,highlightthickness=1)
        status_chip.pack(side='right')
        tk.Label(status_chip,text='●',bg=PANEL,fg=CYAN,font=(UI_FONT,9,'bold')).pack(side='left')
        tk.Label(status_chip,textvariable=self.notice_var,bg=PANEL,fg=MUTED,
                 font=(UI_FONT,8),wraplength=280,justify='left').pack(side='left',padx=(7,0))
        self.page_host=tk.Frame(main,bg=BG)
        self.page_host.pack(fill='both',expand=True,padx=14,pady=(0,10))
        self.queue_page=tk.Frame(self.page_host,bg=BG)
        self.settings_page=tk.Frame(self.page_host,bg=BG)
        for page in (self.queue_page,self.settings_page):
            page.place(x=0,y=0,relwidth=1,relheight=1)
        self._draw_queue()
        self._draw_settings()
        self._show_main_page('queue')

    def _draw_queue(self):
        top=self._panel(self.queue_page)
        top.pack(fill='x',padx=8,pady=(4,8))
        row=tk.Frame(top,bg=PANEL);row.pack(fill='x')
        self._lbl(row,'THƯ MỤC NGUỒN',size=9,color=MUTED,bold=True).pack(side='left',padx=(0,14))
        self._entry(row,self.source_var,width=12).pack(side='left',fill='x',expand=True,ipady=9)
        self._button(row,'Chọn thư mục',self._choose_folder,roundness=6).pack(side='left',padx=(9,0))
        run_actions=tk.Frame(top,bg=PANEL);run_actions.pack(fill='x',pady=(10,0))
        self._button(run_actions,'Chạy tất cả các tab',lambda:self._vpn_gate(self._run_all),
                     primary=True,roundness=6).pack(side='left')
        RoundedButton(run_actions,text='■  Dừng tất cả',command=self._stop_all,
                      bg='#69334a',fg='white',gradient=('#69334a','#69334a'),
                      roundness=6).pack(side='left',padx=(7,0))
        folder_button_style = dict(bg=run_actions.cget('bg'), fg='white',
                                   activebackground=PANEL2, activeforeground='white',
                                   outline='#777482', outlinewidth=2, roundness=6)
        RoundedButton(run_actions,text='Mở thư mục video',command=self._open_video_folder,
                      **folder_button_style).pack(side='left',padx=(18,0))
        RoundedButton(run_actions,text='Mở thư mục prompt',command=self._open_prompt_folder,
                      **folder_button_style).pack(side='left',padx=(7,0))
        RoundedButton(run_actions,text='Quét TXT',command=self._scan,
                      bg='#5548e8',fg='white',activebackground='#7566ff',activeforeground='white',
                      gradient=('#5140f4','#9518df'),roundness=6).pack(side='left',padx=(7,0))
        self.file_tab_bar = tk.Frame(self.queue_page, bg=PANEL,
                                     highlightbackground=BORDER, highlightthickness=1)
        self.file_tab_bar.pack(fill='x', padx=8, pady=(16, 6), ipady=0)
        self.file_tab_buttons = {}
        self.file_notebook=ttk.Notebook(self.queue_page,style='File.TNotebook')
        self.file_notebook.pack(fill='both',expand=True,padx=8,pady=(0,8))
        self.file_notebook.bind('<<NotebookTabChanged>>',self._select_file_tab)
        placeholder=self._panel(self.file_notebook)
        self._lbl(placeholder,'Chọn thư mục → phần mềm tự tạo promt_video/ và video/',size=13,color=MUTED).pack(pady=26)
        self.file_notebook.add(placeholder,text='Hướng dẫn')
        self.placeholder=placeholder
        self._sync_file_tab_buttons()

    def _draw_settings(self):
        settings_canvas=tk.Canvas(self.settings_page,bg=BG,highlightthickness=0)
        self.settings_canvas = settings_canvas
        self.bind('<MouseWheel>', self._scroll_settings, add='+')
        settings_scroll=ttk.Scrollbar(self.settings_page,orient='vertical',command=settings_canvas.yview)
        settings_canvas.configure(yscrollcommand=settings_scroll.set)
        settings_canvas.pack(side='left',fill='both',expand=True)
        settings_scroll.pack(side='right',fill='y')
        settings_content=tk.Frame(settings_canvas,bg=BG)
        window=settings_canvas.create_window((0,0),window=settings_content,anchor='nw')
        settings_content.bind('<Configure>',lambda _e: settings_canvas.configure(scrollregion=settings_canvas.bbox('all')))
        settings_canvas.bind('<Configure>',lambda e:settings_canvas.itemconfigure(window,width=e.width))
        p=self._panel(settings_content)
        p.pack(fill='x',padx=10,pady=10)
        self._lbl(p,'CÀI ĐẶT CHUNG — áp dụng cho tất cả các tab video',size=14,bold=True).pack(anchor='w')
        self._lbl(p,'Cài thư viện Python một lần duy nhất; mọi Chrome có profile tách biệt.',color=MUTED).pack(anchor='w',pady=(4,10))
        opt=tk.Frame(p,bg=PANEL);opt.pack(fill='x')
        self._lbl(opt,'Mặc định tối đa TK',color=MUTED).grid(row=1,column=0,sticky='w',pady=8)
        tk.Spinbox(opt,from_=1,to=999,textvariable=self.default_max_accounts_var,bg=SIDEBAR,fg=FG,
                   width=9,buttonbackground=PANEL2,insertbackground=FG,relief='flat',
                   highlightbackground=BORDER,highlightthickness=1).grid(row=1,column=1,sticky='w',padx=8)
        self._lbl(opt,'Mặc định TK mở cùng lúc',color=MUTED).grid(row=1,column=2,sticky='e',padx=12)
        tk.Spinbox(opt,from_=1,to=999,textvariable=self.default_open_batch_size_var,bg=SIDEBAR,fg=FG,
                   width=9,buttonbackground=PANEL2,insertbackground=FG,relief='flat',
                   highlightbackground=BORDER,highlightthickness=1).grid(row=1,column=3,sticky='w',padx=8)
        self._lbl(opt,'Chờ video (giây)',color=MUTED).grid(row=2,column=0,sticky='w',pady=8)
        tk.Spinbox(opt,from_=180,to=3600,textvariable=self.timeout_var,bg=SIDEBAR,fg=FG,
                   width=9,buttonbackground=PANEL2,insertbackground=FG,relief='flat',
                   highlightbackground=BORDER,highlightthickness=1).grid(row=2,column=1,sticky='w',padx=8)
        self._lbl(opt,'Nghỉ / Chrome (giây)',color=MUTED).grid(row=2,column=2,sticky='e',padx=12)
        tk.Spinbox(opt,from_=0,to=300,textvariable=self.pause_var,bg=SIDEBAR,fg=FG,
                   width=9,buttonbackground=PANEL2,insertbackground=FG,relief='flat',
                   highlightbackground=BORDER,highlightthickness=1).grid(row=2,column=3,sticky='w',padx=8)
        self._lbl(p,'Chế độ nối cảnh: A.txt và B.txt xử lý song song trên hai Chrome; trong A là A1 → A2, trong B là B1 → B2. KHÔNG truyền frame giữa các tab.',color=MUTED,size=9).pack(anchor='w',pady=(10,0))
        account_actions = tk.Frame(settings_content, bg=BG)
        account_actions.pack(fill='x', padx=10, pady=(7, 0))
        account_action_shape = {'roundness': 6}
        self._button(account_actions,'+ Thêm TK & mở Chrome',self._add_account,**account_action_shape).pack(side='left',padx=(0,6))
        self._button(account_actions,'Xóa tất cả TK',self._delete_all_accounts,warn=True,**account_action_shape).pack(side='left',padx=(0,6))
        self._button(account_actions,'Mở tất cả Chrome',self._open_all_chrome,**account_action_shape).pack(side='left',padx=(0,6))
        self._button(account_actions,'Đóng tất cả Chrome',self._close_all_chrome,warn=True,**account_action_shape).pack(side='left',padx=(0,6))
        self._button(account_actions,'Nhập cookie từ TXT',self._import_muse_sessions,**account_action_shape).pack(side='left',padx=(0,6))
        RoundedButton(account_actions,text='Gửi prompt cho tài khoản',
                      command=self._show_broadcast_prompt,bg=CYAN,fg='#102431',
                      activebackground='#58e0e9',activeforeground='#102431',
                      **account_action_shape).pack(side='left')
        sep=self._panel(settings_content)
        sep.pack(fill='x',padx=10,pady=7)
        acc_head=tk.Frame(sep,bg=PANEL);acc_head.pack(fill='x',pady=(0,8))
        self._lbl(acc_head,'TÀI KHOẢN MUSE (một tài khoản = một Chrome = một tab đang chạy)',size=12,bold=True).pack(side='left')
        account_table=tk.Frame(sep,bg=PANEL)
        account_table.pack(fill='x')
        self.account_tree=ttk.Treeview(account_table,columns=('enabled','label','quota','status','action'),show='headings',height=20,style='Dark.Treeview')
        for col,title,width in [('enabled','DÙNG',65),('label','TÀI KHOẢN',145),('quota','USAGE',390),('status','CHROME',300),('action','THAO TÁC',170)]:
            anchor = 'center' if col == 'enabled' else 'w'
            if col == 'action':
                anchor = 'center'
            self.account_tree.heading(col,text=title,anchor=anchor)
            self.account_tree.column(col,width=width,minwidth=width if col in ('quota','action') else 100,
                                     anchor=anchor,stretch=col in ('quota','status'))
        self.usage_bars = {}
        self.account_row_dividers = {}
        self.chrome_open_buttons = {}
        self.delete_account_buttons = {}
        self.usage_redraw_pending = False
        account_scroll=ttk.Scrollbar(account_table,orient='vertical',command=self.account_tree.yview)
        def account_scroll_changed(first, last):
            account_scroll.set(first, last)
            self._schedule_usage_redraw()
        self.account_tree.configure(yscrollcommand=account_scroll_changed)
        self.account_tree.bind('<MouseWheel>', self._scroll_muse_accounts)
        account_scroll.bind('<MouseWheel>', self._scroll_muse_accounts)
        self.account_tree.bind('<Configure>', lambda _: self._schedule_usage_redraw(), add='+')
        self.account_tree.bind('<<TreeviewSelect>>', self._on_account_selection, add='+')
        self.account_tree.bind('<ButtonRelease-1>', lambda _: self._schedule_usage_redraw(), add='+')
        account_scroll.pack(side='right',fill='y')
        self.account_tree.pack(side='left',fill='x',expand=True)
        phone_panel=self._panel(settings_content)
        phone_panel.pack(fill='x',padx=10,pady=7)
        self._lbl(phone_panel,'ĐIỀU KHIỂN ĐIỆN THOẠI',size=8,color=MUTED,bold=True).pack(side='left',padx=(0,10))
        self.mobile_button=self._button(phone_panel,'Máy chủ điện thoại: tự khởi động',self._copy_mobile_link)
        self.mobile_button.configure(state='disabled')
        self.mobile_button.pack(side='left')
        self.mobile_copy_button=self._button(phone_panel,'Sao chép liên kết',self._copy_mobile_link)
        self.mobile_copy_button.configure(state='disabled')
        self.mobile_copy_button.pack(side='left',padx=(6,0))
        opts=self._panel(settings_content)
        opts.pack(fill='x',padx=10,pady=7)
        self._lbl(opts,'MUSE – MỘT BỘ SELECTOR DÙNG CHUNG',size=12,bold=True).pack(anchor='w')
        for label,var in [('URL Muse',self.url_var),('Ô nhập prompt',self.prompt_var),('Nút Send',self.send_var)]:
            r=tk.Frame(opts,bg=PANEL);r.pack(fill='x',pady=5)
            self._lbl(r,label,color=MUTED,width=17,anchor='w').pack(side='left')
            self._entry(r,var,width=85).pack(side='left',fill='x',expand=True,ipady=7)
            if label in ('Ô nhập prompt','Nút Send'):
                kind='prompt' if label=='Ô nhập prompt' else 'generate'
                self._button(r,'Chọn trên trang',lambda k=kind:self._capture_selector(k)).pack(side='left',padx=7)
        self._lbl(opts,'TIẾP TỤC / RESET: dùng chat đang mở, không cần chọn New Chat. Ảnh/video cũ chỉ dùng làm mốc; MP4 mới phải thuộc prompt vừa gửi.',color=MUTED,size=9).pack(anchor='w',pady=(7,0))
        line=tk.Frame(opts,bg=PANEL);line.pack(fill='x',pady=(7,0))
        self._button(line,'LƯU CÀI ĐẶT CHUNG',self._save_config,primary=True).pack(side='left')
        self._button(line,'Mở thư mục data RIÊNG',lambda:reveal(self.data_root)).pack(side='left',padx=8)
        self._lbl(opts,f'Dữ liệu: {self.data_root}',color=MUTED,size=8).pack(anchor='w',pady=(8,0))
        logp=self._panel(settings_content)
        logp.pack(fill='both',expand=True,padx=10,pady=(7,12))
        log_buttons=tk.Frame(logp,bg=PANEL)
        log_buttons.pack(fill='x')
        self._lbl(log_buttons,'NHẬT KÝ CHẠY VIDEO',bold=True).pack(side='left')
        self._button(log_buttons,'MỞ THƯ MỤC LOG',lambda:reveal(self.diagnostics.directory)).pack(side='right')
        self._button(log_buttons,'XUẤT LOG LỖI',self._export_error_log).pack(side='right',padx=6)
        self.log_widget=tk.Text(logp,bg=SIDEBAR,fg=FG,height=7,
                                font=(MONO_FONT,9),wrap='word',relief='flat',
                                insertbackground=CYAN,selectbackground='#45405a')
        self.log_widget.pack(fill='both',expand=True,pady=(5,0))
        self._refresh_accounts()

    def _choose_folder(self):
        val=filedialog.askdirectory(title='Chọn thư mục NGUỒN video',initialdir=self.source_var.get() or str(Path.home()))
        if val:
            self.source_var.set(val)
            self._scan()

    def _choose_ref(self):
        val=filedialog.askopenfilename(title='Ảnh tham chiếu ban đầu (không bắt buộc)',filetypes=[('Ảnh','*.png *.jpg *.jpeg *.webp')])
        if val:
            self.first_ref_var.set(val)

    def _save_config(self,quiet=False):
        if self.running and not quiet:
            messagebox.showwarning('Đang chạy','Chỉ thay đổi cài đặt khi không có Chrome nào đang tạo video.')
            return False
        try:
            opts={**self.config_data,
                  'source_root':self.source_var.get().strip(), 'url':self.url_var.get().strip(),
                  'chain_last_frame':True, 'first_reference':self.first_ref_var.get().strip(),
                  'video_timeout':int(self.timeout_var.get()), 'pause_seconds':int(self.pause_var.get()),
                  'default_max_accounts':int(self.default_max_accounts_var.get()),
                  'default_open_batch_size':int(self.default_open_batch_size_var.get()),
                  'selectors':{'prompt':self.prompt_var.get().strip(),'generate':self.send_var.get().strip(),
                               'image':self.config_data['selectors'].get('image','button > img'),
                               'new_chat':self.new_chat_var.get().strip()}}
            if (not 180 <= opts['video_timeout'] <= 3600 or not 0 <= opts['pause_seconds'] <= 300
                    or not 1 <= opts['default_max_accounts'] <= 999
                    or not 1 <= opts['default_open_batch_size'] <= 999):
                raise ValueError('Chờ video: 180–3600 giây; nghỉ: 0–300 giây; hai mặc định số tài khoản: 1–999.')
            if not opts['selectors']['prompt'] or not opts['selectors']['generate']:
                raise ValueError('Cần có selector ô nhập và nút Send.')
            if opts['first_reference']:
                from engine.video_reference import validate_reference_image
                validate_reference_image(opts['first_reference'])
            save_settings(opts,self.data_root)
            self.config_data=opts
            if not quiet:
                self.notice_var.set('Đã lưu cài đặt chung cho TẤT CẢ tab.')
            return True
        except Exception as exc:
            if not quiet: messagebox.showerror('Cài đặt',str(exc))
            return False

    def _scan(self,silent=False):
        try:
            if not self.source_var.get().strip():
                raise ValueError('Hãy chọn thư mục nguồn video trước.')
            source=Path(self.source_var.get()).expanduser()
            marker=source/'.MuseVideoParallelStudio.project.json'
            if not marker.exists():
                old_outputs=(source/'video')
                if old_outputs.is_dir() and (list(old_outputs.glob('*/jobs.json')) or list(old_outputs.glob('*/jobs.recovery.json')) or list(old_outputs.glob('*/batch_result.json'))):
                    raise ValueError('Thư mục nguồn chứa jobs.json của ứng dụng cũ. Để tránh dùng nhầm cache/lịch sử, hãy chọn thư mục nguồn MỚI cho Muse Video Parallel Studio rồi copy các TXT sang promt_video/.')
                marker.write_text(json.dumps({'application':'MuseVideoParallelStudio','version':1},ensure_ascii=False),encoding='utf-8')
            else:
                identity=json.loads(marker.read_text(encoding='utf-8'))
                if identity.get('application')!='MuseVideoParallelStudio':
                    raise ValueError('Đây không phải thư mục của phần mềm video độc lập.')
            prepare_source_folders(source,'video')
            if self.scheduler is None or self.scheduler.root != source.resolve():
                if self.running or self.backup_runs:
                    raise ValueError('Không đổi thư mục nguồn trong lúc đang chạy.')
                self._remove_file_tabs()
                self.scheduler=FileScheduler(source)
                added=sorted(self.scheduler.items)
            else:
                added=self.scheduler.refresh()
            for key in added:
                self._add_file_tab(key)
            removed, deferred = self._cleanup_missing_file_tabs()
            visible_keys = set(self.tab_frames)
            count=len(visible_keys)
            total=sum(self.scheduler.items[key].total for key in visible_keys
                      if key in self.scheduler.items)
            self.summary_var.set(f'{count} TXT · {total} prompt video · {len(self.running)} Chrome đang chạy · '
                                 f'Đầu ra: {self.scheduler.root / "video"}')
            if not silent:
                if deferred:
                    self.notice_var.set(f'Đã quét TXT; {removed} tab cũ đã xóa, {deferred} tab đang chạy sẽ được xóa khi an toàn.')
                elif removed:
                    self.notice_var.set(f'Đã quét TXT và xóa {removed} tab không còn prompt trong thư mục.')
                else:
                    self.notice_var.set('Đã quét TXT. Mỗi file có tab riêng; ấn Chạy các tab song song để bắt đầu.')
                self._save_config(quiet=True)
        except Exception as exc:
            if not silent: messagebox.showerror('Quét TXT',str(exc))

    def _remove_file_tabs(self):
        for f in list(self.tab_frames.values()):
            self.file_notebook.forget(f)
            f.destroy()
        self.tab_frames.clear();self.tab_details.clear();self.tab_stats.clear();self.tab_status.clear()
        self.tab_progress.clear()
        self.tab_galleries.clear()
        self.cached_prompts.clear()
        self.tab_render_signatures.clear()
        self.tab_gallery_refresh_at.clear()
        self.tab_pages.clear()
        self.tab_pictures.clear()
        self._file_tab_signature = None
        self.tab_account_boxes.clear();self.tab_pause_buttons.clear()
        self.tab_chain_vars.clear();self.tab_mode_controls.clear()
        self.tab_account_limits.clear()
        self.tab_open_batch_sizes.clear()
        self.account_picker.clear_tabs()
        self.paused_tabs.clear();self.pause_requested.clear()
        self.pause_resume_tabs.clear()
        self.selected_key=None

    def _cleanup_missing_file_tabs(self):
        """Remove idle UI tabs whose TXT disappeared from the scanned folder."""
        if not self.scheduler:
            return 0, 0
        missing = set(self.tab_frames) - self.scheduler.current_keys
        busy = set(self.scheduler.claimed)
        busy.update(self.running.values())
        busy.update(self.pause_requested.values())
        busy.update(self.backup_runs)
        removable = sorted(missing - busy)
        for key in removable:
            self._remove_file_tab(key)
        if not self.tab_frames and self.placeholder is None:
            placeholder = self._panel(self.file_notebook)
            self._lbl(placeholder, 'Chọn thư mục → phần mềm tự tạo promt_video/ và video/',
                      size=13, color=MUTED).pack(pady=26)
            self.file_notebook.add(placeholder, text='Hướng dẫn')
            self.placeholder = placeholder
            self._sync_file_tab_buttons()
        if removable:
            self._refresh_tab_account_choices()
        return len(removable), len(missing - set(removable))

    def _remove_file_tab(self, key):
        frame = self.tab_frames.pop(key, None)
        if frame is not None:
            try:
                self.file_notebook.forget(frame)
            except tk.TclError:
                pass
            try:
                frame.destroy()
            except tk.TclError:
                pass
        self._sync_file_tab_buttons()
        for mapping in (self.tab_details, self.tab_stats, self.tab_progress, self.tab_status, self.tab_galleries,
                        self.tab_pictures, self.tab_render_signatures, self.tab_gallery_refresh_at, self.tab_pages,
                        self.tab_page_labels, self.cached_prompts, self.tab_account_boxes,
                        self.tab_pause_buttons, self.tab_chain_vars, self.tab_account_limits,
                        self.tab_open_batch_sizes,
                        self.tab_mode_controls):
            mapping.pop(key, None)
        self.tab_updated.discard(key)
        self.account_picker.selected.pop(key, None)
        self.account_picker.backups.pop(key, None)
        self.account_picker.held_primary.pop(key, None)
        self.account_picker.parallel.pop(key, None)
        self.paused_tabs.discard(key)
        self.pause_resume_tabs.discard(key)
        self.reset_restart_tabs.discard(key)
        self.waiting_reset_tabs.discard(key)
        for account, owner in list(self.pause_requested.items()):
            if owner == key:
                self.pause_requested.pop(account, None)
        for account, owner in list(self.reset_pending.items()):
            if owner == key:
                self.reset_pending.pop(account, None)
        if self.selected_key == key:
            self.selected_key = None

    def _add_file_tab(self,key):
        if key in self.tab_frames: return
        if self.placeholder is not None:
            try: self.file_notebook.forget(self.placeholder);self.placeholder.destroy()
            except tk.TclError: pass
            self.placeholder=None
        item=self.scheduler.items[key]
        outer=tk.Frame(self.file_notebook,bg=BG,padx=12,pady=14)
        self.file_notebook.add(outer,text=item.source.stem)
        self._sync_file_tab_buttons()
        self.tab_frames[key]=outer
        self.tab_pages[key]=0
        try: self.cached_prompts[key]=load_prompts(item.source)
        except Exception: self.cached_prompts[key]=[]
        top=tk.Frame(outer,bg=BG);top.pack(fill='x')
        self._lbl(top,item.source.name,size=15,bold=True).pack(side='left')
        stat=self._lbl(top,'Đang chờ',color=MUTED)
        stat.pack(side='right')
        self.tab_status[key]=stat
        # Group account controls into a clear assignment card.
        account_card=tk.Frame(outer,bg=PANEL,padx=14,pady=11,
                              highlightbackground=BORDER,highlightthickness=1)
        account_card.pack(fill='x',pady=(13,0))
        account_head=tk.Frame(account_card,bg=PANEL);account_head.pack(fill='x')
        self._lbl(account_head,'PHÂN CÔNG TÀI KHOẢN',size=10,bold=True,color=FG).pack(side='left')
        self._lbl(account_head,'Tài khoản được chọn đầu tiên sẽ làm tài khoản chính.',size=9,color=MUTED).pack(side='left',padx=(10,0))
        account_row=tk.Frame(account_card,bg=PANEL);account_row.pack(fill='x',pady=(9,0))
        chain = tk.BooleanVar(value=False)
        self.tab_chain_vars[key] = chain
        mode = tk.Checkbutton(account_row, text='Nối cảnh', variable=chain, bg=PANEL, fg=FG,
                              selectcolor=SIDEBAR, activebackground=PANEL,
                              command=lambda k=key:self._change_tab_mode(k))
        RoundedButton(account_row,text='Chạy Tab',
                  command=lambda k=key:self._run_specific_tab(k),bg='#c94d1c',fg='#ffffff',
                  activebackground='#dc5b25',activeforeground='#ffffff',font=(UI_FONT,11,'bold'),
                  relief='flat',padx=17,pady=10,roundness=6,cursor='hand2').pack(side='left',padx=(0,7))
        group = RoundedButton(account_row,text='Chọn Tài Khoản',
            command=lambda k=key:self._choose_parallel_accounts(k),
            bg='#5548e8',fg='white',activebackground='#7566ff',activeforeground='white',
            gradient=('#5140f4','#9518df'),roundness=6)
        group.pack(side='left')
        mode.pack(side='left', padx=(12,6))
        limit = tk.StringVar(master=account_row, value=str(self.config_data.get('default_max_accounts',10)))
        self.tab_account_limits[key] = limit
        self._lbl(account_row,'Nhập Tối đa tk muốn chạy',size=10,color=MUTED).pack(side='left',padx=(8,8))
        limit_entry=self._entry(account_row,limit,width=6)
        limit_entry.configure(justify='center')
        limit_entry.pack(side='left',ipady=5)
        self.tab_account_boxes[key]=group
        self.tab_mode_controls[key] = (mode, group)
        batch_size = tk.StringVar(master=account_row, value=str(self.config_data.get('default_open_batch_size',20)))
        self.tab_open_batch_sizes[key] = batch_size
        self._lbl(account_row,'Số TK mở cùng lúc',size=10,color=MUTED).pack(side='left',padx=8)
        batch_entry = self._entry(account_row,batch_size,width=6)
        batch_entry.configure(justify='center')
        batch_entry.pack(side='left',ipady=5)
        pause=RoundedButton(account_row,text='⏸  TẠM DỪNG',command=lambda k=key:self._pause_tab(k),
                        bg='#68413a',fg='white',activebackground='#805044',
                        relief='flat',font=(UI_FONT,9,'bold'),bd=0,
                        padx=13,pady=9,roundness=6,cursor='hand2',state='disabled')
        pause.pack(side='right')
        self.tab_pause_buttons[key]=pause
        self._refresh_tab_account_choices()
        stats=tk.Frame(outer,bg=BG,padx=8,pady=8,
                       highlightbackground=BORDER,highlightthickness=1)
        stats.pack(fill='x',pady=(8,8))
        metrics=tk.Frame(stats,bg=BG);metrics.pack(fill='x')
        stat_specs=(('TỔNG', 'total'),('ĐÃ LƯU', 'done'),('ĐANG CHẠY', 'running'),('CHỜ', 'pending'),('LỖI', 'failed'))
        stat_labels=[]
        for col,(caption,_field) in enumerate(stat_specs):
            tile=tk.Frame(metrics,bg=PANEL2,padx=10,pady=7)
            tile.grid(row=0,column=col,sticky='ew',padx=(0 if col==0 else 4,0))
            self._lbl(tile,caption,size=8,bold=True,color=MUTED).pack(anchor='w')
            value=tk.Label(tile,text='0',bg=PANEL2,fg=FG,font=(UI_FONT,13,'bold'),anchor='w')
            value.pack(anchor='w',pady=(2,0))
            stat_labels.append(value)
            metrics.columnconfigure(col,weight=1,uniform='tabstats')
        self.tab_stats[key]=stat_labels
        track=tk.Canvas(stats,bg=BG,highlightthickness=0,height=34)
        track.pack(fill='x',pady=(14,10))
        fill=track.create_image(0,0,anchor='nw')
        caption=track.create_text(0,0,text='0%',
                                  fill=FG,font=(UI_FONT,10,'bold'))
        self.tab_progress[key]=(track,fill,caption)
        track.bind('<Configure>',lambda event,k=key:self._draw_tab_progress(k))
        details=tk.Label(stats,bg=PANEL,fg=MUTED,font=(UI_FONT,9),
                         anchor='w',justify='left',padx=12,pady=7,wraplength=800)
        stats.bind('<Configure>',lambda e: details.configure(wraplength=max(1,e.width-28)))
        self.tab_details[key]=details
        pager=tk.Frame(outer,bg=BG)
        pager.pack(fill='x',pady=(3,8))
        self._lbl(pager,'DANH SÁCH VIDEO THEO SỐ CẢNH',size=10,bold=True).pack(side='left')
        self._button(pager,'Sau →',lambda k=key:self._change_page(k,1),roundness=6).pack(side='right')
        self._button(pager,'← Trước',lambda k=key:self._change_page(k,-1),roundness=6).pack(side='right',padx=5)
        page_label=self._lbl(pager,'Trang 1/1',color=MUTED)
        page_label.pack(side='right',padx=10)
        self.tab_page_labels[key]=page_label
        area=tk.Frame(outer,bg=BG)
        area.pack(fill='both',expand=True)
        canvas=tk.Canvas(area,bg=BG,highlightthickness=0)
        area.video_scroll_canvas=canvas
        scroll=ttk.Scrollbar(area,orient='vertical',command=canvas.yview)
        gallery=tk.Frame(canvas,bg=BG)
        self.tab_galleries[key]=gallery
        window=canvas.create_window((0,0),window=gallery,anchor='nw')
        canvas.configure(yscrollcommand=scroll.set)
        gallery.bind('<Configure>',lambda _e,c=canvas:c.configure(scrollregion=c.bbox('all')))
        def resize_gallery(event,k=key,c=canvas,w=window):
            c.itemconfigure(w,width=event.width)
            self.after_idle(lambda:self._render_gallery(k))
        canvas.bind('<Configure>',resize_gallery)
        canvas.pack(side='left',fill='both',expand=True)
        scroll.pack(side='right',fill='y')
        self._update_file_status(key,render=(self.selected_key in (None,key)))
        if self.selected_key is None:
            self.selected_key=key
            self.file_notebook.select(outer)

    def _selected_file(self):
        widget=self.file_notebook.nametowidget(self.file_notebook.select()) if self.file_notebook.select() else None
        return next((k for k,f in self.tab_frames.items() if f==widget),None)

    def _sync_file_tab_buttons(self):
        if not hasattr(self, 'file_tab_buttons'):
            return
        tabs = self.file_notebook.tabs()
        selected = self.file_notebook.select()
        signature = (selected, tuple((tab_id, self.file_notebook.tab(tab_id, 'text'))
                                     for tab_id in tabs))
        if signature == self._file_tab_signature:
            return
        self._file_tab_signature = signature
        for tab_id in set(self.file_tab_buttons) - set(tabs):
            self.file_tab_buttons.pop(tab_id).destroy()
        for index, tab_id in enumerate(tabs):
            label = self.file_notebook.tab(tab_id, 'text')
            button = self.file_tab_buttons.get(tab_id)
            if button is None:
                button = RoundedButton(
                    self.file_tab_bar, text=label,
                    command=lambda target=tab_id: self.file_notebook.select(target),
                    bg=PANEL, fg=MUTED, activebackground='#303044', activeforeground=FG,
                    outline='#41415a', outlinewidth=4, roundness=6,
                    font=(UI_FONT, 10, 'bold'), padx=16, pady=8)
                self.file_tab_buttons[tab_id] = button
                button.pack(side='left')
            button.pack_configure(padx=(16 if index == 0 else 0, 8), pady=16)
            button.configure(text=label,
                             bg='#7b2ed1' if tab_id == selected else PANEL,
                             fg='white' if tab_id == selected else MUTED,
                             outline='#a354ff' if tab_id == selected else '#41415a',
                             activebackground='#8d42e8' if tab_id == selected else '#303044')

    def _select_file_tab(self,_event=None):
        self._sync_file_tab_buttons()
        key=self._selected_file()
        if key and self.scheduler:
            self.selected_key=key
            self._update_file_status(key,render=True)

    def _update_file_status(self,key,*,render=False):
        if not self.scheduler or key not in self.scheduler.items:return
        item=self.scheduler.items[key]
        try: st=status_for(item)
        except Exception as exc:
            self.tab_status[key].configure(text=str(exc)[:85],fg=RED)
            return
        acct=self.scheduler.account_for(key)
        label=next((a['label'] for a in self.config_data['accounts'] if a['id']==acct),'-')
        backup_run = self.backup_runs.get(key)
        backup_status = {'waiting':'CHỜ CHUYỂN TÀI KHOẢN', 'stopping':'ĐANG DỪNG CHROME',
                         'closing':'ĐANG ĐÓNG CHROME'}.get(backup_run.phase) if backup_run else None
        missing_link = None
        if self._chain_enabled(key) and st['done'] > 0 and st['done'] < st['total']:
            # A finished MP4 with no final frame is a distinct, recoverable
            # local state; it is NOT an account quota or a failed video.
            try:
                snapshot = read_jobs_snapshot(item.output)
                jobs = snapshot.get('jobs', []) if snapshot else []
                next_job = next((i for i,j in enumerate(jobs) if j.get('state') != 'done'), None)
                if next_job and jobs[next_job-1].get('state') == 'done':
                    width = max(3, len(str(len(jobs))))
                    missing = item.output / '_frames' / f'{next_job:0{width}d}_last.png'
                    if not missing.is_file():
                        missing_link = next_job
            except Exception:
                pass
        self.tab_status[key].configure(text=backup_status or ('ĐANG CHẠY · '+label if acct else
             ('TẠM DỪNG · CÓ THỂ ĐỔI TK' if key in self.paused_tabs and st['done'] < st['total'] else 'HOÀN THÀNH' if st['done']==st['total'] else ('CẦN KIỂM TRA' if key in self.scheduler.blocked else 'CHỜ'))),
            fg=ACCENT if acct else GREEN if st['done']==st['total'] else AMBER if key in self.scheduler.blocked else MUTED)
        counts=(st['total'],st['done'],st['running'],st['pending'],st['failed'])
        for value,count in zip(self.tab_stats.get(key,()),counts):
            value.configure(text=str(count))
        self._draw_tab_progress(key)
        detail=''
        if missing_link:
            detail+=f'CẦN FRAME CUỐI của {missing_link:03d}.mp4 để nối sang cảnh #{missing_link+1:03d}. MP4 cũ được giữ nguyên.'
        if acct: detail+=(' · ' if detail else '')+'Chrome: '+label
        if backup_run:
            detail += f' · Cảnh #{backup_run.scene:03d} · đã chuyển {backup_run.switches}/2 lần'
        if st.get('conflict'): detail+=(' · ' if detail else '')+'CẢNH BÁO: '+st['conflict']
        details=self.tab_details[key]
        details.configure(text=detail)
        if detail:
            details.pack(fill='x',pady=(7,0))
        else:
            details.pack_forget()
        try:
            self.file_notebook.tab(self.tab_frames[key],text=f'{item.name} · {st["done"]}/{st["total"]}')
            self._sync_file_tab_buttons()
        except tk.TclError:pass
        if render: self._render_gallery(key)

    def _draw_tab_progress(self,key):
        if key not in self.tab_progress:
            return
        track,fill,caption=self.tab_progress[key]
        total,done=(int(label.cget('text')) for label in self.tab_stats[key][:2])
        fraction=min(1,done/total) if total else 0
        width,height=track.winfo_width(),track.winfo_height()
        filled_width=round(width*fraction)
        gradient_size=(width,height,filled_width)
        if getattr(track,'progress_gradient_size',None)!=gradient_size:
            track.progress_gradient_size=gradient_size
            surface=Image.new('RGB',(width,height),PANEL)
            if filled_width>0:
                start=ImageColor.getrgb('#5140f4')
                end=ImageColor.getrgb('#9518df')
                strip=Image.new('RGB',(filled_width,1))
                strip.putdata([tuple(round(a+(b-a)*x/max(1,filled_width-1))
                                     for a,b in zip(start,end)) for x in range(filled_width)])
                surface.paste(strip.resize((filled_width,height)),(0,0))
            mask=Image.new('L',(width,height))
            ImageDraw.Draw(mask).rounded_rectangle((0,0,width-1,height-1),
                                                    radius=height//2,fill=255)
            surface.putalpha(mask)
            track.progress_gradient=ImageTk.PhotoImage(surface,master=track)
            track.itemconfigure(fill,image=track.progress_gradient)
        track.coords(caption,width/2,height/2)
        percent=f'{100*fraction:.1f}'.removesuffix('.0')
        track.itemconfigure(caption,text=f'{percent}%')

    def _scroll_video_gallery(self, event):
        if not event.delta:
            return
        widget = self.winfo_containing(event.x_root, event.y_root)
        while widget is not None:
            canvas = getattr(widget, 'video_scroll_canvas', None)
            if canvas is not None:
                steps = max(1, abs(event.delta) // 120) if os.name == 'nt' else max(1, abs(event.delta))
                canvas.yview_scroll(-steps if event.delta > 0 else steps, 'units')
                return 'break'
            widget = widget.master

    def _change_page(self,key,delta):
        if not self.scheduler:return
        total=self.scheduler.items[key].total
        last=max(0,(total-1)//24)
        self.tab_pages[key]=min(last,max(0,self.tab_pages.get(key,0)+delta))
        self.tab_render_signatures.pop(key,None)
        self._render_gallery(key)

    def _render_gallery(self,key):
        if not self.scheduler or key not in self.tab_galleries:return
        parent=self.tab_galleries[key]
        item=self.scheduler.items[key]
        try:
            data=read_jobs_snapshot(item.output)
            prompts=self.cached_prompts.get(key) or (load_prompts(item.source) if item.source.exists() else [])
            defaults={'state':'pending', 'error':'', 'account':''}
            states=data['jobs'] if data is not None else [dict(defaults) for _ in prompts]
            width=max(3,len(str(len(prompts))))
        except Exception as exc:
            for child in parent.winfo_children():
                child.destroy()
            self.tab_render_signatures.pop(key,None)
            self.tab_pictures[key]=[]
            self._lbl(parent,f'Không đọc được trạng thái: {exc}',color=RED).grid(row=0,column=0,sticky='w')
            return
        page=self.tab_pages.get(key,0)
        frame_dir=item.output/'_frames'
        sig=(int(data.get('revision',0)) if data else 0,
             frame_dir.stat().st_mtime_ns if frame_dir.is_dir() else 0,
             page,len(states))
        if self.tab_render_signatures.get(key)==sig:
            return
        self.tab_render_signatures[key]=sig
        for w in parent.winfo_children(): w.destroy()
        self.tab_pictures[key]=[]
        total_pages=max(1,(len(states)+23)//24)
        self.tab_page_labels[key].configure(text=f'Trang {page+1}/{total_pages}')
        parent.columnconfigure(0,weight=1)
        account_names={a['id']:a['label'] for a in self.config_data['accounts']}
        column_sizes=(224, 0, 102, 145, 152)

        def configure_columns(row):
            for col, size in enumerate(column_sizes):
                row.columnconfigure(col,minsize=size,weight=int(col==1))

        header=tk.Frame(parent,bg=PANEL2,padx=10,pady=6)
        header.grid(row=0,column=0,sticky='ew',padx=4,pady=(0,4))
        configure_columns(header)
        for col, title in enumerate(('XEM VIDEO','TÊN & PROMPT','LOẠI','TÀI KHOẢN','TRẠNG THÁI')):
            self._lbl(header,title,size=8,bold=True,color=MUTED).grid(row=0,column=col,sticky='w')

        for offset,idx in enumerate(range(page*24,min((page+1)*24,len(states))),1):
            st=states[idx]
            tile=tk.Frame(parent,bg=CARD,highlightbackground=BORDER,
                          highlightthickness=1,padx=9,pady=19)
            tile.grid(row=offset,column=0,padx=4,pady=(0,4),sticky='ew')
            configure_columns(tile)
            code=f'{idx+1:0{width}d}'
            state=st.get('state','pending')
            video=item.output/f'{code}.mp4'
            playable=state=='done' and video.is_file()
            preview=tk.Frame(tile,bg='#1c2332',width=204,height=116)
            preview.grid(row=0,column=0,sticky='w')
            preview.pack_propagate(False)
            icon=tk.Label(preview,text='▶' if playable else '—',bg='#1c2332',fg=FG)
            icon.place(relwidth=1,relheight=1)
            frame=frame_dir/f'{code}_last.png'
            if playable and frame.is_file():
                try:
                    with Image.open(frame) as im:
                        prev=im.convert('RGB');prev.thumbnail((204,116))
                        thumb=ImageTk.PhotoImage(prev)
                    self.tab_pictures[key].append(thumb)
                    icon.configure(image=thumb,compound='center')
                except OSError:
                    pass
            if playable:
                icon.configure(cursor='hand2')
                icon.bind('<Button-1>',lambda _, path=video:self._play_scene_video(path))
            prompt=' '.join(prompts[idx].split()) if idx < len(prompts) else ''
            info=tk.Frame(tile,bg=CARD,width=1,height=1)
            info.grid(row=0,column=1,sticky='ew',padx=(0,8))
            info.configure(height=92)
            info.pack_propagate(False)
            title=self._lbl(info,video.name if playable else f'Cảnh #{code}',size=13,bold=True,anchor='w')
            title.pack(fill='x',pady=(2,9))
            excerpt=self._lbl(info,'',color=MUTED,size=11,anchor='w')
            excerpt.pack(fill='x')
            font=tkfont.Font(root=excerpt,font=excerpt.cget('font'))

            def fit_prompt(event, label=excerpt, content=prompt, metrics=font):
                available=max(0,event.width-8)
                end=min(len(content),155)
                while end and metrics.measure(content[:end]+('...' if end<len(content) else ''))>available:
                    end-=1
                label.configure(text=(content[:end].rstrip()+('...' if end<len(content) else ''))
                                if end or metrics.measure('...')<=available else '')

            info.bind('<Configure>',fit_prompt)
            ratio=re.search(r'(?<!:)\b(?:16:9|9:16|4:3|3:4|1:1|21:9)\b(?!:)',prompt)
            video_type='Video'
            if ratio:
                video_type+=f'\n{ratio[0]}'
            self._lbl(tile,video_type,color=GREEN,size=9).grid(row=0,column=2,sticky='w')
            aid=st.get('account') or ''
            self._lbl(tile,account_names.get(aid,aid)[:17] or '—',color=MUTED,size=9).grid(row=0,column=3,sticky='w')
            caption,color={'done':('Hoàn thành',GREEN),'running':('Đang tạo',ACCENT),
                           'failed':('Có lỗi',RED)}.get(state,('Chờ',MUTED))
            self._lbl(tile,'●  '+caption,color=color,bold=True,size=9).grid(row=0,column=4,sticky='w')

    def _play_scene_video(self, path):
        try:
            if os.name == 'nt':
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                import subprocess
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(path)])
        except OSError as exc:
            messagebox.showerror('Mở video', str(exc), parent=self)

    @staticmethod
    def _account_display(account):
        return f'{account["label"]}  ({account["id"]})'

    def _chain_enabled(self, key):
        choice = self.tab_chain_vars.get(key)
        return bool(choice.get() if choice is not None else True)

    def _change_tab_mode(self, key):
        if not self._chain_enabled(key):
            self.reset_restart_tabs.discard(key)
            self.pause_resume_tabs.discard(key)
            self.account_picker.backups.pop(key, None)
        self._refresh_tab_account_choices()
        self._update_file_status(key, render=True)

    def _show_account_dialog(self, dialog):
        dialog.update_idletasks()
        width = max(dialog.winfo_reqwidth(), self.winfo_pixels('3.2i'))
        x = self.winfo_rootx() + (self.winfo_width() - width) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry(f'{width}x{dialog.winfo_reqheight()}+{x}+{y}')
        dialog.bind('<Escape>', lambda _: dialog.destroy())
        dialog.deiconify()
        if not dialog.winfo_viewable():
            dialog.wait_visibility()
        dialog.grab_set()
        dialog.focus_set()

    def _tab_is_running(self,key):
        return key in self.running.values()

    def _add_accounts_to_running_tab(self,key,requested):
        """Open the newly ticked accounts and let them take the remaining prompts."""
        owner = next((o for o in self.parallel_runs if self.running.get(o)==key), None)
        owner = owner or next((aid for aid,tab in self.running.items() if tab==key), None)
        lane = self.lanes.get(owner)
        admissions = getattr(lane,'admission_requests',None)
        if admissions is None or key in self.pause_requested.values() or self.manual_stop:
            return False
        blocked = self.account_hazard | self.mobile_closing_accounts
        accounts = {a['id']:a for a in self.config_data['accounts']
                    if a.get('enabled',True) and not account_limit_active(a)}
        wanted = [aid for aid in dict.fromkeys(requested) if aid not in self.running]
        added = [aid for aid in wanted if aid in accounts and aid not in blocked]
        members = list(self.parallel_runs.get(owner,(owner,)))
        for aid in added:
            old_lane = self.lanes.get(aid)
            worker = None
            if old_lane is not None and old_lane is not lane:
                old_lane.send('quit')
                worker = old_lane.worker
            self.lanes[aid] = lane
            self.running[aid] = key
            self.account_picker.opened.add(aid)
            self.account_status[aid] = 'Đang chuẩn bị tham gia'
            if aid not in members:
                members.append(aid)
            if key in self.auto_runs:
                self.auto_failed_accounts.discard(aid)
                self.auto_slots.setdefault(key,set()).add(aid)
                self.auto_tried.setdefault(key,set()).add(aid)
                self.auto_limits[key] = max(self.auto_limits.get(key,0), len(self.auto_slots[key]))
            admissions.put((accounts[aid],worker))
        if added:
            self.parallel_runs[owner] = tuple(members)
            if key not in self.auto_runs:
                current = self.account_picker.parallel.get(key,())
                self.account_picker.parallel[key] = tuple(dict.fromkeys(
                    (*current, *(a for a in added if a != self.account_picker.selected.get(key)))))
            self._log(f'[{key}] Thêm {len(added)} tài khoản vào lượt đang chạy.')
            self._refresh_accounts()
        skipped = len(wanted)-len(added)
        self.notice_var.set(f'Đang mở thêm {len(added)} tài khoản cho {key}.'
                            + (f' Bỏ qua {skipped} TK đang lỗi/hết lượt.' if skipped else ''))
        return True

    def _apply_parallel_selection(self,key,requested):
        if self._tab_is_running(key):
            return self._add_accounts_to_running_tab(key,requested)
        picker = self.account_picker
        requested = tuple(dict.fromkeys(requested))
        current_primary = self.scheduler.account_for(key) or picker.selected.get(key)
        current_parallel = picker.parallel.get(key, ())
        running_here = {aid for aid, tab in self.running.items() if tab == key}
        locked = {aid for aid in running_here
                  if aid != current_primary and self.account_status.get(aid) != 'Trống'}
        busy = (key in self.scheduler.claimed or key in self.backup_runs
                or key in self.pause_requested.values())
        primary_locked = bool(current_primary and (busy or current_primary in running_here))
        if primary_locked and (not requested or requested[0] != current_primary):
            return False
        if not locked.issubset(requested):
            return False
        available = {a['id']:a for a in picker.available(self.config_data['accounts'],key,
            running_accounts=self.running, include_opened=True,
            hazardous_accounts=self.account_hazard | self.mobile_closing_accounts)}
        retained = set(current_parallel) | set(locked)
        if current_primary:
            retained.add(current_primary)
        if any(aid not in available and aid not in retained for aid in requested):
            return False
        next_primary = requested[0] if requested else None
        next_parallel = tuple(aid for aid in requested if aid != next_primary)
        if next_primary != current_primary:
            try:
                picker.choose(key, next_primary, self.config_data['accounts'],
                    running_keys={key} if busy else set(), running_accounts=self.running,
                    hazardous_accounts=self.account_hazard | self.mobile_closing_accounts)
            except ValueError:
                return False
        added = [aid for aid in next_parallel if aid not in current_parallel and aid not in locked]
        if busy and next_primary and added:
            lane = self.lanes.get(next_primary)
            admissions = getattr(lane,'admission_requests',None)
            if admissions is None:
                return False
            members = list(self.parallel_runs.get(next_primary,(next_primary,)))
            for aid in added:
                old_lane = self.lanes.get(aid)
                worker = None
                if old_lane is not None and old_lane is not lane:
                    old_lane.send('quit')
                    worker = old_lane.worker
                self.lanes[aid] = lane
                self.running[aid] = key
                self.account_status[aid] = 'Đang chuẩn bị tham gia'
                members.append(aid)
                admissions.put((available[aid],worker))
            self.parallel_runs[next_primary] = tuple(members)
            self.notice_var.set(f'Đang chuẩn bị thêm {len(added)} tài khoản cho {key}.')
        picker.parallel[key] = next_parallel
        return True

    def _choose_parallel_accounts(self, key):
        if key in self.backup_runs or key in self.pause_requested.values():
            return
        if self._chain_enabled(key):
            self._choose_chain_backup_account(key)
            return
        picker = self.account_picker
        configured = picker.parallel.get(key, ())
        running_here = {aid for aid, tab in self.running.items() if tab == key}

        available = picker.available(self.config_data['accounts'], key, running_accounts=self.running,
                                     hazardous_accounts=self.account_hazard | self.mobile_closing_accounts,
                                     include_opened=True)
        primary = self.scheduler.account_for(key) or picker.selected.get(key)
        candidates = {a['id'] for a in available} | set(configured) | running_here | ({primary} if primary else set())
        available = [a for a in self.config_data['accounts'] if a['id'] in candidates]
        primary_locked = bool(primary and (key in self.scheduler.claimed or primary in running_here))
        live = self._tab_is_running(key)
        if self.parallel_dialog is not None and self.parallel_dialog.winfo_exists():
            self.parallel_dialog.lift()
            return
        dialog = tk.Toplevel(self)
        dialog.withdraw()
        self.parallel_dialog = dialog
        dialog.title('Chọn tài khoản cho tab')
        dialog.transient(self)
        dialog.configure(bg=BG)
        self._lbl(dialog,('Tab đang chạy: tích thêm tài khoản rồi bấm Áp dụng. Tài khoản đang chạy bị khóa.'
                          if live else
                          'Tài khoản chọn đầu tiên sẽ làm tài khoản chính; các tài khoản sau chạy song song.'),size=9,color=MUTED).pack(
            anchor='w',padx=16,pady=(14,8))
        choices = {}
        selection_order = [aid for aid in (primary, *configured) if aid]
        selectable = []
        locked_ids = set()
        select_all = tk.BooleanVar(master=dialog)

        def update_all():
            select_all.set(bool(selectable) and all(var.get() for var in selectable))

        def toggle_all():
            for var in selectable:
                var.set(select_all.get())
            if select_all.get():
                locked_order = [aid for aid in [primary] + [a['id'] for a in available]
                                if aid in locked_ids and choices.get(aid) and choices[aid].get()]
                selection_order[:] = locked_order + [a['id'] for a in available
                    if a['id'] not in locked_ids and choices.get(a['id']) and choices[a['id']].get()]
            else:
                selection_order[:] = [aid for aid in selection_order if choices.get(aid) and choices[aid].get()]

        def toggle_one(aid):
            if choices[aid].get():
                if aid not in selection_order:
                    selection_order.append(aid)
            elif aid in selection_order:
                selection_order.remove(aid)
            update_all()

        number_of = {}  # account id -> sequence number ('Muse 12' -> 12)
        for position, account in enumerate(self.config_data['accounts'], 1):
            found = re.search(r'(\d+)\s*$', str(account.get('label', '')))
            number_of[account['id']] = int(found.group(1)) if found else position
        by_number = {}

        # --- range picker: start / end account number -> auto tick ---
        range_row = tk.Frame(dialog,bg=BG)
        range_row.pack(fill='x',padx=16,pady=(0,6))
        start_var, end_var = tk.StringVar(master=dialog), tk.StringVar(master=dialog)
        range_info = tk.StringVar(master=dialog)

        def entry(var):
            return tk.Entry(range_row,textvariable=var,width=5,justify='center',bg=PANEL,fg=FG,
                            insertbackground=FG,relief='flat',highlightthickness=1,
                            highlightbackground=BORDER,highlightcolor=CYAN,font=(UI_FONT,11))

        self._lbl(range_row,'Từ TK số',size=9,color=MUTED).pack(side='left')
        entry(start_var).pack(side='left',padx=(6,8),ipady=3)
        self._lbl(range_row,'đến số',size=9,color=MUTED).pack(side='left')
        entry(end_var).pack(side='left',padx=(6,8),ipady=3)
        tk.Label(range_row,textvariable=range_info,bg=BG,fg=CYAN,font=(UI_FONT,9,'bold')).pack(side='left')

        def apply_range(*_):
            try:
                lo, hi = int(start_var.get().strip()), int(end_var.get().strip())
            except ValueError:
                range_info.set('')
                return
            if lo > hi:
                lo, hi = hi, lo
            picked = 0
            for number, (var, locked) in by_number.items():
                if locked:
                    continue
                var.set(lo <= number <= hi)
                picked += var.get()
            ordered_ids = [a['id'] for a in sorted(available,
                key=lambda item:number_of.get(item['id'],0))]
            locked_order = [aid for aid in [primary] + ordered_ids
                            if aid in locked_ids and choices.get(aid) and choices[aid].get()]
            selection_order[:] = locked_order + [aid for aid in ordered_ids
                if aid not in locked_ids and choices.get(aid) and choices[aid].get()]
            update_all()
            range_info.set(f'→ đã chọn {picked} TK (số {lo}–{hi})')

        start_var.trace_add('write',apply_range)
        end_var.trace_add('write',apply_range)

        all_box = tk.Checkbutton(dialog,text='Chọn tất cả',variable=select_all,command=toggle_all,
                                 bg=BG,fg=FG,selectcolor=PANEL,activebackground=BG,activeforeground=FG)
        all_box.pack(anchor='w',padx=16,pady=3)

        # --- scrollable list of accounts ---
        list_frame = tk.Frame(dialog,bg=BG)
        list_frame.pack(fill='both',expand=True,padx=(16,6))
        canvas = tk.Canvas(list_frame,bg=BG,highlightthickness=0,borderwidth=0,height=360,width=640)
        scroll = ttk.Scrollbar(list_frame,orient='vertical',command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        canvas.pack(side='left',fill='both',expand=True)
        inner = tk.Frame(canvas,bg=BG)
        window_id = canvas.create_window((0,0),window=inner,anchor='nw')
        inner.bind('<Configure>',lambda _:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',lambda e:canvas.itemconfigure(window_id,width=e.width))

        def on_wheel(event):
            if not event.delta or canvas.bbox('all') is None:
                return
            if canvas.bbox('all')[3] <= canvas.winfo_height():
                return
            steps = -event.delta if sys.platform == 'darwin' else -max(1,abs(event.delta)//120)*(1 if event.delta > 0 else -1)
            canvas.yview_scroll(int(steps),'units')
            return 'break'

        dialog.bind('<MouseWheel>',on_wheel)
        for account in available:
            aid = account['id']
            if live:
                # Only accounts already working are ticked + locked; the rest are free to add.
                locked = aid in self.running
                var = tk.BooleanVar(value=locked)
            else:
                var = tk.BooleanVar(value=(aid == primary or aid in configured or
                    (aid in running_here and self.account_status.get(aid) != 'Trống')))
                locked = ((aid == primary and primary_locked) or
                          (aid in running_here and self.account_status.get(aid) != 'Trống'))
            choices[aid] = var
            if locked:
                locked_ids.add(aid)
            by_number[number_of.get(aid,0)] = (var,locked)
            if not locked:
                selectable.append(var)
            row = tk.Frame(inner,bg=BG)
            row.pack(fill='x',anchor='w')
            tk.Checkbutton(row,text=account['label'],variable=var,bg=BG,fg=FG,
                           selectcolor=PANEL,activebackground=BG,activeforeground=FG,
                           command=lambda account_id=aid:toggle_one(account_id),
                           state='disabled' if locked else 'normal').pack(side='left',pady=3)
            note_text, note_color = (('● Đang chạy', GREEN) if live and locked
                                     else self._account_note(aid))
            if note_text:
                tk.Label(row,text=note_text,bg=BG,fg=note_color,font=(UI_FONT,9),
                         anchor='w').pack(side='left',padx=(10,0))
        all_box.configure(state='normal' if selectable else 'disabled')
        update_all()

        def apply():
            if (key not in self.tab_account_boxes or self._chain_enabled(key)
                    or key in self.backup_runs or key in self.pause_requested.values()):
                dialog.destroy()
                return
            requested = tuple(aid for aid in selection_order if aid in choices and choices[aid].get())
            requested += tuple(aid for aid, var in choices.items()
                               if var.get() and aid not in requested)
            if live and self._tab_is_running(key):
                # Same VPN rule as starting a run.
                dialog.destroy()
                def add_now():
                    if not self._apply_parallel_selection(key,requested):
                        messagebox.showwarning('Chọn tài khoản',
                            'Tab đang dừng/PAUSE nên chưa thêm được tài khoản.',parent=self)
                    self._refresh_tab_account_choices()
                self._vpn_gate(add_now)
                return
            if not self._apply_parallel_selection(key,requested):
                messagebox.showwarning('Chọn tài khoản','Có tài khoản vừa đổi trạng thái. Hãy mở lại danh sách.',parent=dialog)
            dialog.destroy()
            self._refresh_tab_account_choices()
        if not choices:
            self._lbl(dialog,'Chưa có tài khoản rảnh để chọn.',size=9,color=MUTED).pack(padx=16,pady=5)
        actions = tk.Frame(dialog,bg=BG)
        actions.pack(fill='x',padx=16,pady=12)
        self._button(actions,'Áp dụng',apply,primary=True).pack(side='left')
        self._button(actions,'Đóng',dialog.destroy).pack(side='right')
        self._show_account_dialog(dialog)

    def _choose_chain_backup_account(self, key):
        """Choose one failover account for a chained tab, using BackupRun logic."""
        if not self.scheduler or key in self.scheduler.claimed or key in self.backup_runs:
            return
        picker = self.account_picker
        accounts = self.config_data['accounts']
        current = picker.backups.get(key)
        choices = picker.available(accounts, key, running_accounts=self.running,
                                   hazardous_accounts=self.account_hazard | self.mobile_closing_accounts)
        primary = picker.selected.get(key)
        picking_primary = not primary
        choices = [a for a in choices if a['id'] != primary]
        current_account = next((a for a in accounts if a['id'] == current and a.get('enabled', True)), None)
        if current_account and all(a['id'] != current for a in choices):
            choices.append(current_account)
        if self.parallel_dialog is not None and self.parallel_dialog.winfo_exists():
            self.parallel_dialog.lift()
            return

        dialog = tk.Toplevel(self)
        dialog.withdraw()
        self.parallel_dialog = dialog
        dialog.title('Chọn tài khoản chính cho nối cảnh' if picking_primary
                     else 'Chọn tài khoản dự phòng cho nối cảnh')
        dialog.transient(self)
        dialog.configure(bg=BG)
        instruction = ('Chọn tài khoản chính cho tab này.' if picking_primary
                       else 'Tài khoản này sẽ thử cảnh bị treo/lỗi sau 20 phút.')
        tk.Label(dialog, text=instruction,
                 bg=BG, fg=MUTED, font=(UI_FONT, 9)).pack(anchor='w', padx=16, pady=(14, 8))
        selected = tk.StringVar(value=current or '')
        none_label = 'Không chọn tài khoản chính' if picking_primary else 'Không dùng tài khoản dự phòng'
        tk.Radiobutton(dialog, text=none_label, variable=selected, value='',
                       bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG,
                       activeforeground=FG).pack(anchor='w', padx=16, pady=3)
        for account in choices:
            tk.Radiobutton(dialog, text=account['label'], variable=selected, value=account['id'],
                           bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG,
                           activeforeground=FG).pack(anchor='w', padx=16, pady=3)

        def apply():
            if key not in self.tab_account_boxes or not self._chain_enabled(key):
                dialog.destroy()
                return
            if key in self.scheduler.claimed or key in self.backup_runs:
                messagebox.showwarning('Chọn tài khoản', 'Hãy dừng tab an toàn trước khi đổi tài khoản.', parent=dialog)
                dialog.destroy()
                return
            chosen = selected.get() or None
            if picking_primary and chosen:
                try:
                    self.account_picker.choose(key,chosen,accounts,
                        running_keys=(),running_accounts=self.running,
                        hazardous_accounts=self.account_hazard | self.mobile_closing_accounts)
                except ValueError as exc:
                    messagebox.showwarning('Chọn tài khoản',str(exc),parent=dialog)
            elif not picking_primary:
                self._set_backup_account(key,chosen)
            dialog.destroy()
            self._refresh_tab_account_choices()

        if not choices and not current_account:
            tk.Label(dialog, text='Chưa có tài khoản rảnh để thêm.', bg=BG, fg=MUTED,
                     font=(UI_FONT, 9)).pack(anchor='w', padx=16, pady=5)
        actions = tk.Frame(dialog, bg=BG)
        actions.pack(fill='x', padx=16, pady=12)
        self._button(actions, 'Áp dụng', apply, primary=True).pack(side='left')
        self._button(actions, 'Đóng', dialog.destroy).pack(side='right')
        self._show_account_dialog(dialog)

    def _refresh_tab_account_choices(self):
        """Refresh the shared account-selection button on every TXT tab."""
        accounts=self.config_data['accounts']
        for key, widget in self.tab_account_boxes.items():
            busy=(key in self.backup_runs or key in self.running.values() or key in self.pause_requested.values()
                  or (self.scheduler is not None and key in self.scheduler.claimed))
            widget.configure(state='disabled' if busy else 'normal')
            chain = self._chain_enabled(key)
            if chain and not busy:
                self.account_picker.parallel.pop(key, None)
            mode, group = self.tab_mode_controls[key]
            mode.configure(state='disabled' if busy else 'normal')
            group_text = 'Chọn Tài Khoản'
            # While a tab runs (not chain / not pausing) more accounts may still be added.
            can_add = (not chain and key in self.running.values() and key not in self.backup_runs
                       and key not in self.pause_requested.values())
            group.configure(state='disabled' if busy and not can_add else 'normal', text=group_text)
            button=self.tab_pause_buttons[key]
            if key in self.pause_requested.values():
                button.configure(text='⏸ ĐANG NGẮT',state='disabled',bg='#715b40')
            elif key in self.running.values() or key in self.backup_runs:
                button.configure(text='⏸ PAUSE',state='normal',bg='#8b6030')
            elif key in self.paused_tabs:
                button.configure(text='▶ TIẾP TỤC',state='normal',bg='#128a73')
            else:
                button.configure(text='⏸ PAUSE',state='disabled',bg='#6c4c24')

    def _set_backup_account(self, key, chosen):
        if not self._chain_enabled(key):
            return
        if key in self.backup_runs or key in self.scheduler.claimed:
            self.notice_var.set('Chỉ đổi tài khoản dự phòng khi tab đã dừng.')
            return
        if not chosen:
            self.account_picker.backups.pop(key, None)
        elif chosen != self.account_picker.backups.get(key):
            available = self.account_picker.available(self.config_data['accounts'], key, running_accounts=self.running,
                                                       hazardous_accounts=self.account_hazard)
            if chosen != self.account_picker.selected.get(key) and any(a['id']==chosen for a in available):
                self.account_picker.backups[key] = chosen
            else:
                self.notice_var.set('Tài khoản dự phòng phải khác tài khoản chính và đang rảnh.')

    def _pause_tab(self,key):
        if key in self.backup_runs or self.scheduler.account_for(key) in self.parallel_runs:
            self._pause_from_mobile(key)
            return
        if key in self.paused_tabs and key not in self.running.values():
            self._vpn_gate(lambda: self._resume_tab(key))
            return
        if not self.scheduler or key not in self.scheduler.claimed:
            return
        aid=self.scheduler.account_for(key)
        if not aid or aid not in self.running or aid in self.pause_requested:return
        self.pause_requested[aid]=key
        self.lanes[aid].send('pause_now')
        self.notice_var.set(f'[PAUSE {key}] Đã yêu cầu NGẮT NGAY, không đợi Muse render xong. '
                            'Sau khi luồng tự động dừng, hãy chọn Chrome CHƯA MỞ.')
        self.diagnostics.record('INFO','TAB_PAUSE_REQUEST',
            'Ngắt ngay luồng, không đợi video hiện tại',tab=key,account=aid)
        self._refresh_tab_account_choices()

    def _resume_tab(self,key):
        if not self.scheduler or key not in self.scheduler.items:return
        if key in self.scheduler.claimed:return
        aid=self.account_picker.selected.get(key)
        if not aid:
            if not self._chain_enabled(key):
                self._resume_automatic_tab(key)
                return
            messagebox.showwarning('Chưa chọn tài khoản',
                'Chế độ Nối cảnh: hãy chọn tài khoản trong nút Chọn Tài Khoản trước khi tiếp tục.')
            return
        if (aid in self.account_picker.opened or aid in self.running
                or aid in self.account_hazard or not any(a['id']==aid and a.get('enabled',True)
                     for a in self.config_data['accounts'])):
            messagebox.showwarning('Tài khoản đã mở hoặc không sẵn sàng',
                'Hãy chọn một tài khoản CHƯA MỞ, chưa chạy và đang bật.')
            return
        if any(other == aid and owner != key for owner,other in self.account_picker.selected.items()):
            messagebox.showwarning('Trùng tài khoản','Tài khoản đã thuộc tab khác.')
            return
        # Rebuild the journal only for incomplete clips. Verified MP4s stay intact.
        try:
            journal=journal_for(self.scheduler.items[key])
            pending=next((i for i,st in enumerate(journal.status) if st['state']!='done'),None)
            if pending is None:
                self.paused_tabs.discard(key)
                self.notice_var.set(f'{key}: Đã có đủ MP4, không cần tiếp tục.')
                self._refresh_tab_account_choices()
                return
            if journal.status[pending]['state'] == 'failed':
                # A failed download may still have a Muse video pending.
                # PAUSE must never silently re-submit that same prompt.
                if not messagebox.askyesno('KIỂM TRA VIDEO TRƯỚC KHI CHẠY LẠI',
                        f'Cảnh #{pending+1:03d} gặp lỗi; có thể Muse đã tạo video.\n\n'
                        'Bạn đã kiểm tra cuộc trò chuyện cũ và tải/gán MP4 nếu có?\n'
                        'Chỉ chọn CÓ nếu chấp nhận tạo lại cảnh còn thiếu.',
                        default='no'):
                    return
            rearm_unfinished_for_manual_resume(journal)
            self.scheduler.resume(key)
            if self._chain_enabled(key):
                self.pause_resume_tabs.add(key)
            self.paused_tabs.discard(key)
            self.manual_stop=False
            self._dispatch(only_key=key)
            if key not in self.scheduler.claimed:
                # The selected account may have become unavailable meanwhile.
                self.scheduler.blocked.add(key)
                self.paused_tabs.add(key)
        except Exception as exc:
            self.diagnostics.exception('PAUSE_RESUME_FAILED',exc,tab=key,account=aid)
            messagebox.showerror('Tiếp tục sau PAUSE',str(exc))
        finally:
            self._refresh_tab_account_choices()

    def _resume_automatic_tab(self,key):
        """Continue a paused tab that had no hand-picked account: allocate accounts again."""
        limit = self._automatic_account_limit(key)
        if not limit:
            messagebox.showwarning('Số tài khoản tối đa','Nhập số nguyên từ 1 đến 999.')
            return
        if key in self.auto_closing.values():
            self.notice_var.set(f'{key}: Chrome cũ đang đóng, bấm TIẾP TỤC lại sau vài giây.')
            return
        try:
            journal = journal_for(self.scheduler.items[key])
            unfinished = [st for st in journal.status if st['state'] != 'done']
            if not unfinished:
                self.paused_tabs.discard(key)
                self.notice_var.set(f'{key}: Đã có đủ MP4, không cần tiếp tục.')
                return
            failed = sum(st['state'] == 'failed' for st in unfinished)
            if failed and not messagebox.askyesno('KIỂM TRA VIDEO TRƯỚC KHI CHẠY LẠI',
                    f'Có {failed} cảnh bị lỗi; có thể Muse đã tạo video cho các cảnh này.\n\n'
                    'Chỉ chọn CÓ nếu chấp nhận tạo lại các cảnh còn thiếu.',
                    default='no', parent=self):
                return
            rearm_unfinished_for_manual_resume(journal)
            self.scheduler.resume(key)
            self.paused_tabs.discard(key)
            self.manual_stop = False
            if not self.auto_runs and not self.run_all_requested and not self.auto_closing:
                self.auto_failed_accounts.clear()
            self.auto_tried[key] = set()
            self.auto_blocked.discard(key)
            self.auto_limits[key] = limit
            self._dispatch(only_key=key, auto_single=True)
            if key not in self.scheduler.claimed:
                self.paused_tabs.add(key)   # nothing started: keep the TIẾP TỤC button
        except Exception as exc:
            self.diagnostics.exception('PAUSE_RESUME_FAILED',exc,tab=key)
            messagebox.showerror('Tiếp tục sau PAUSE',str(exc))
        finally:
            self._refresh_tab_account_choices()

    def _find_selected_prompt_controls(self):
        aid = self._selected_account_id()
        lane = self.lanes.get(aid)
        if lane is None:
            self.notice_var.set('Chọn tài khoản đang mở Chrome để tìm lại.')
            return
        lane.send('find_prompt_controls', aid)
        self.notice_var.set(f'Đã yêu cầu tìm lại trên Chrome {aid}. Xem kết quả trong nhật ký.')

    def _selected_account_id(self):
        selected=self.account_tree.selection()
        return selected[0] if selected else None

    def _refresh_selected_usage(self):
        aid = self._selected_account_id()
        if aid not in self.account_picker.opened or aid not in self.lanes:
            self.notice_var.set('Chọn tài khoản và mở Chrome đã đăng nhập Muse để đọc Usage.')
            return
        if aid in self.running:
            self.usage_due[aid] = 0
            self.notice_var.set('Usage sẽ được cập nhật khi tài khoản chạy xong.')
            return
        self.usage_manual.add(aid)
        self._queue_account_usage(aid)

    def _queue_account_usage(self, aid):
        if aid in self.usage_pending or aid in self.running:
            return
        self.usage_pending.add(aid)
        self.lanes[aid].send('read_usage', {'id': aid})

    def _refresh_accounts(self):
        selected=self._selected_account_id()
        accounts=self.config_data['accounts']
        account_ids={a['id'] for a in accounts}
        for aid in self.account_usage.keys() - account_ids:
            self.account_usage.pop(aid)
        tree=self.account_tree
        changed=False
        for aid in self.chrome_open_buttons.keys() - account_ids:
            self.chrome_open_buttons.pop(aid).destroy()
        for aid in self.delete_account_buttons.keys() - account_ids:
            self.delete_account_buttons.pop(aid).destroy()
        for iid in tree.get_children():
            if iid not in account_ids:
                tree.delete(iid)
                changed=True
        for index,a in enumerate(accounts):
            aid=a['id']
            usage = self.account_usage.get(aid, 'Đang đọc…' if aid in self.usage_pending else 'Chưa đọc')
            if '%' in usage and not self._additional_tokens_match(usage):
                usage = 'Chưa có số token bổ sung'
            if daily_limit_active(a):
                until = time.strftime('%d/%m %H:%M', time.localtime(a['daily_limit_until']))
                usage = f'Giới hạn ngày · kiểm tra lại sau {until}'
            values=('✓' if a.get('enabled',True) else '—',a['label'],usage,
                    self.account_status.get(aid,'Chưa mở'),'')
            if tree.exists(aid):
                if tuple(tree.item(aid,'values')) != values:
                    tree.item(aid,values=values)
                    changed=True
                if tree.index(aid)!=index:
                    tree.move(aid,'',index)
                    changed=True
            else:
                tree.insert('',index,iid=aid,values=values)
                changed=True
        if selected not in account_ids and accounts:
            tree.selection_set(accounts[0]['id'])
            selected=accounts[0]['id']
        if changed:
            self._schedule_usage_redraw()
        self._refresh_tab_account_choices()

    def _apply_default_count(self, name, variable, tab_fields):
        try:
            value = int(variable.get())
        except (tk.TclError, ValueError):
            return  # field is empty / still being typed
        if not 1 <= value <= 999:
            return
        for field in tab_fields.values():
            field.set(str(value))
        self.config_data[name] = value
        if self._defaults_save_job is not None:
            self.after_cancel(self._defaults_save_job)
        self._defaults_save_job = self.after(600, self._save_default_counts)

    def _save_default_counts(self):
        self._defaults_save_job = None
        try:
            save_settings(self.config_data, self.data_root)
        except OSError as exc:
            self._log(f'Không lưu được số tài khoản mặc định: {exc}')

    def _scroll_muse_accounts(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120) if os.name == 'nt' else abs(event.delta)
            self.account_tree.yview_scroll(-steps if event.delta > 0 else steps, 'units')
        return 'break'

    def _scroll_settings(self, event):
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except KeyError:  # Tk 'popdown' of an open combobox has no Python widget
            return None
        while widget is not None:
            if widget is self.settings_page and event.delta:
                steps = max(1, abs(event.delta) // 120) if os.name == 'nt' else abs(event.delta)
                self.settings_canvas.yview_scroll(-steps if event.delta > 0 else steps, 'units')
                return 'break'
            widget = widget.master

    def _on_account_selection(self, _event=None):
        self._schedule_usage_redraw()

    def _schedule_usage_redraw(self):
        if not self.usage_redraw_pending:
            self.usage_redraw_pending = True
            self.after_idle(self._draw_usage_bars)

    # ---- per-account problem notes (shown next to each account in the picker) ----
    def _notes_path(self):
        return self.data_root / 'account_notes.json'

    def _load_account_notes(self):
        try:
            data = json.loads(self._notes_path().read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_account_notes(self):
        try:
            path = self._notes_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix('.tmp')
            temp.write_text(json.dumps(self.account_notes, ensure_ascii=False, indent=1), encoding='utf-8')
            os.replace(temp, path)
        except OSError:
            pass

    def _record_account_error(self, aid, error):
        from datetime import datetime
        self.account_notes[aid] = {'kind': classify_account_error(error), 'error': str(error)[:300],
                                   'at': datetime.now().astimezone().isoformat(timespec='seconds')}
        self._save_account_notes()

    def _clear_account_note(self, aid):
        if self.account_notes.pop(aid, None) is not None:
            self._save_account_notes()

    NOTE_FRESH_MINUTES = 30  # Muse limits were seen to clear within minutes; older notes are only history

    def _account_note(self, aid):
        """(text, colour) shown to the right of an account; ('', MUTED) when nothing is known."""
        from datetime import datetime, date
        usage = self.account_usage.get(aid, '') or ''
        note = self.account_notes.get(aid)
        if note:
            kind = note.get('kind', 'other')
            when, ago, age = '', '', None
            try:
                moment = datetime.fromisoformat(note['at'])
                when = moment.strftime('%H:%M %d/%m')
                age = max(0, int((datetime.now().astimezone() - moment).total_seconds() // 60))
                ago = (f'{age} phút trước' if age < 60 else
                       f'{age // 60} giờ {age % 60:02d} phút trước' if age < 1440 else
                       f'{age // 1440} ngày trước')
            except (KeyError, ValueError):
                pass
            labels = {'limit': ('Muse báo giới hạn video', RED),
                      'timeout': ('Hết giờ chờ video (kiểm tra chat Muse)', AMBER),
                      'login': ('Mất đăng nhập', AMBER),
                      'blocked': ('Muse chặn / yêu cầu xác minh', RED),
                      'browser': ('Chrome bị đóng / lỗi trình duyệt', AMBER)}
            text, color = labels.get(kind, ('Lỗi: ' + str(note.get('error', ''))[:60], AMBER))
            stale = age is not None and age >= self.NOTE_FRESH_MINUTES
            parts = [('○ Từng: ' if stale else ('⛔ ' if color == RED else '⚠ ')) + text]
            parts += [x for x in (when, ago) if x]
            if kind == 'limit':
                parts.append('có thể đã hết, thử lại' if stale else
                             'Muse không báo giờ reset, thường tự hết sau ít phút')
            elif stale:
                parts.append('có thể đã ổn')
            return ' · '.join(parts), (MUTED if stale else color)
        if usage.startswith('ĐÃ CHẠM GIỚI HẠN'):
            reset = parse_usage_reset(usage)
            text = '⛔ Hết token bổ sung'
            if reset:
                text += f' · gói Usage đặt lại {reset.day:02d}/{reset.month:02d}'
            return text, RED
        return '', MUTED

    @staticmethod
    def _additional_tokens_match(usage):
        return re.search(r'Token bổ sung: (\d+(?:\.\d+)?)% đã dùng'
                         r'(?: \(([^()]+) token còn lại\))?', usage)

    def _draw_usage_bars(self):
        self.usage_redraw_pending = False
        tree = self.account_tree
        selected = tree.selection()
        visible = set()
        visible_chrome_buttons = set()
        visible_delete_buttons = set()
        selected_id = selected[0] if selected else None
        visible_dividers = set()
        for aid in tree.get_children():
            row_bounds = tree.bbox(aid)
            if row_bounds:
                x, y, width, height = row_bounds
                divider = self.account_row_dividers.get(aid)
                if divider is None:
                    divider = tk.Frame(tree, bg=BORDER, borderwidth=0)
                    divider.bind('<MouseWheel>', self._scroll_muse_accounts)
                    self.account_row_dividers[aid] = divider
                divider.place(x=x, y=y + height - 1, width=width, height=1)
                divider.lift()
                visible_dividers.add(aid)
            chrome_state = self.account_status.get(aid, 'Chưa mở')
            can_open = (aid == selected_id
                        and aid not in self.account_picker.opened
                        and aid not in self.mobile_closing_accounts
                        and chrome_state in ('Chưa mở', 'Trống', 'Không mở được Chrome'))
            action_bounds = tree.bbox(aid, 'action')
            if aid == selected_id and action_bounds:
                x, y, width, height = action_bounds
                if width >= 140:
                    button_height = max(18, height - 2)
                    button_width = (width - 21) // 2
                    if can_open:
                        button = self.chrome_open_buttons.get(aid)
                        if button is None:
                            button = RoundedButton(
                                tree, text='Bật', command=lambda key=aid: self._open_account_chrome(key),
                                bg='#168a55', fg='white', activebackground='#20a96b',
                                activeforeground='white', font=(UI_FONT, 8, 'bold'),
                                padx=3, pady=1, cursor='hand2')
                            self.chrome_open_buttons[aid] = button
                            button.bind('<MouseWheel>', self._scroll_muse_accounts)
                        button.place(x=x + 7, y=y + 1, width=button_width, height=button_height)
                        visible_chrome_buttons.add(aid)
                    delete_button = self.delete_account_buttons.get(aid)
                    if delete_button is None:
                        delete_button = RoundedButton(
                            tree, text='Xóa TK', command=self._delete_account,
                            bg='#a83d4b', fg='white', activebackground='#c94c5c',
                            activeforeground='white', font=(UI_FONT, 8, 'bold'),
                            padx=3, pady=1, cursor='hand2')
                        self.delete_account_buttons[aid] = delete_button
                        delete_button.bind('<MouseWheel>', self._scroll_muse_accounts)
                    delete_x = x + width - button_width - 7
                    delete_button.place(x=delete_x, y=y + 1,
                                        width=button_width, height=button_height)
                    visible_delete_buttons.add(aid)
            usage = self.account_usage.get(aid, '')
            match = self._additional_tokens_match(usage)
            bounds = tree.bbox(aid, 'quota')
            if not match or not bounds:
                continue
            x, y, width, height = bounds
            if width < 50:
                continue
            visible.add(aid)
            bar = self.usage_bars.get(aid)
            if bar is None:
                bar = tk.Canvas(tree, highlightthickness=0, bd=0)
                bar.bind('<Button-1>', lambda _, key=aid: self._select_usage_row(key))
                bar.bind('<MouseWheel>', self._scroll_muse_accounts)
                self.usage_bars[aid] = bar
            bar.configure(bg='#45405a' if aid in selected else PANEL)
            bar.place(x=x, y=y, width=width, height=height)
            bar.delete('all')
            percent = float(match[1])
            color = '#ba5d69' if percent >= 100 else '#b0834c' if percent >= 80 else '#448e73'
            left, right = 6, min(width - 6, 300)
            radius = min(12, (height - 10) / 2)
            center = height / 2
            bar.create_line(left + radius, center, right - radius, center,
                            fill=color, width=2 * radius, capstyle=tk.ROUND)
            bar.create_line(left + radius, center, right - radius, center,
                            fill=SIDEBAR, width=2 * radius - 4, capstyle=tk.ROUND)
            fill_end = left + (right - left) * min(percent, 100) / 100
            if fill_end > left + 3:
                inset = radius - 2
                start = min(left + radius, (left + 2 + fill_end) / 2)
                end = max(start, fill_end - inset)
                thickness = min(inset, (fill_end - left - 2) / 2)
                bar.create_line(start, center, max(start + 0.1, end), center,
                                fill=color, width=2 * thickness, capstyle=tk.ROUND)
            caption = f'{percent:g}%'
            if match[2]:
                caption += f' · Còn {match[2]} token'
            bar.create_text((left + right) / 2, center, text=caption,
                            fill='white', font=(UI_FONT, 9, 'bold'))
        for aid in self.usage_bars.keys() - visible:
            self.usage_bars.pop(aid).destroy()
        for aid in self.account_row_dividers.keys() - visible_dividers:
            self.account_row_dividers.pop(aid).destroy()
        for aid in self.chrome_open_buttons.keys() - visible_chrome_buttons:
            self.chrome_open_buttons[aid].place_forget()
        for aid in self.delete_account_buttons.keys() - visible_delete_buttons:
            self.delete_account_buttons[aid].place_forget()

    def _select_usage_row(self, aid):
        self.account_tree.selection_set(aid)
        self.account_tree.focus(aid)
        self.account_tree.focus_set()
        account = next(a for a in self.config_data['accounts'] if a['id'] == aid)
        checked_at = account.get('usage_checked_at')
        usage = self.account_usage[aid]
        self.notice_var.set(f'{usage} · Đã đọc: {checked_at}' if checked_at else usage)

    def _import_batch_accounts(self):
        try:
            added = import_batch_accounts(self.config_data, self.data_root)
        except (OSError, ValueError) as exc:
            messagebox.showerror('Nhập tài khoản MuseBatchStudio', str(exc), parent=self)
            return
        if not added:
            self.notice_var.set('Không có tài khoản đang bật, có hồ sơ Chrome và chưa được nhập.')
            return
        self._refresh_accounts()
        self.account_tree.selection_set(added[0]['id'])
        self.account_tree.see(added[0]['id'])
        self.notice_var.set(f'Đã nhập {len(added)} tài khoản. Đóng bản Batch và Chrome của bản Batch trước khi mở tài khoản ở đây.')

    def _import_muse_sessions(self):
        import re

        filename = filedialog.askopenfilename(parent=self,title='Chọn TXT tài khoản Muse',
                                               filetypes=[('Tệp TXT','*.txt')])
        if not filename:
            return
        try:
            rows = Path(filename).read_text(encoding='utf-8-sig').splitlines()
        except (OSError,UnicodeError):
            messagebox.showerror('Nhập cookie','Không đọc được tệp TXT UTF-8.',parent=self)
            return
        records = []
        errors = []
        seen = set()
        for number,row in enumerate(rows,1):
            if not row.strip():
                continue
            fields = row.split('|',3)
            if len(fields) != 4 or not re.fullmatch(r'[^\s@]+@[^\s@]+',fields[0].strip()):
                errors.append(number)
                continue
            email = fields[0].strip()
            cookies = {}
            for pair in fields[3].strip().split(';'):
                if not pair.strip():
                    continue
                name,sep,value = pair.strip().partition('=')
                if not sep or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+",name):
                    cookies.clear()
                    break
                cookies[name] = value.strip()
            if not cookies or email.casefold() in seen:
                errors.append(number)
                continue
            seen.add(email.casefold())
            # expires: persistent cookie, otherwise Chrome discards it when the
            # window closes (or the app crashes) and the account is logged out.
            expires = int(time.time()) + 365*24*3600
            records.append((email,[dict(name=name,value=value,url='https://muse.ai/',secure=True,
                                        expires=expires)
                                   for name,value in cookies.items()]))
        if errors or not records:
            lines = ', '.join(map(str,errors))
            messagebox.showerror('Nhập cookie',
                f'Dòng sai định dạng hoặc email trùng: {lines}.' if lines else 'Tệp không có tài khoản.',
                parent=self)
            return
        accounts = list(self.config_data['accounts'])
        imported = []
        for email,cookies in records:
            account = self._next_local_account(accounts)
            account['email'] = email
            accounts.append(account)
            imported.append((account,cookies))
        renumber_accounts(accounts)
        config = {**self.config_data,'accounts':accounts}
        try:
            save_settings(config,self.data_root)
        except OSError:
            messagebox.showerror('Nhập cookie','Không lưu được danh sách tài khoản.',parent=self)
            return
        self.config_data = config
        for account,cookies in imported:
            aid = account['id']
            self.account_status[aid] = 'Đang mở Chrome để nhập cookie…'
            self._ensure_lane(aid).send('import_muse_session',{'account':account,'cookies':cookies})
        self._refresh_accounts()
        self.notice_var.set(f'Đã nhập {len(imported)} tài khoản. Đang mở Chrome riêng cho từng tài khoản.')

    def _add_account(self):
        acc=self._next_local_account(self.config_data['accounts'])
        self.config_data['accounts'].append(acc)
        renumber_accounts(self.config_data['accounts'])
        save_settings(self.config_data,self.data_root)
        self._refresh_accounts()
        self.account_tree.selection_set(acc['id'])
        self._open_account_chrome(acc['id'])
        self.notice_var.set(f'Đã thêm {acc["label"]} và mở Chrome riêng. Đăng nhập Muse bằng tài khoản mới; có thể thêm khi tab khác đang chạy.')

    def _toggle_account(self):
        aid=self._selected_account_id()
        if not aid:return
        if aid in self.running or any(aid in (run.primary,run.backup) for run in self.backup_runs.values()):
            messagebox.showwarning('Đang dùng','Không thể tắt tài khoản khi đang tạo video.');return
        for a in self.config_data['accounts']:
            if a['id']==aid:a['enabled']=not a.get('enabled',True)
        save_settings(self.config_data,self.data_root)
        self._refresh_accounts()

    def _delete_account(self):
        aid = self._selected_account_id()
        if not aid:
            return
        if (aid in self.running or aid in self.mobile_closing_accounts
                or any(aid in (run.primary, run.backup) for run in self.backup_runs.values())):
            messagebox.showwarning('Đang dùng','Dừng tác vụ của tài khoản trước khi xóa.')
            return
        account = next(a for a in self.config_data['accounts'] if a['id'] == aid)
        shared = bool(account.get('batch_account_id'))
        detail = ('Hồ sơ dùng chung thuộc MuseBatchStudio.' if shared
                  else 'Hồ sơ Chrome riêng và cookie đăng nhập trên máy sẽ bị xóa vĩnh viễn.')
        if not messagebox.askyesno('Xóa tài khoản',
                f'Xóa {account["label"]} khỏi MuseVideo?\n\n{detail}',default='no',icon='warning'):
            return
        config = {**self.config_data,
                  'accounts':[dict(a) for a in self.config_data['accounts'] if a['id'] != aid],
                  'last_account_number':max(int(self.config_data.get('last_account_number',0)),
                                            int(aid.removeprefix('acc_')))}
        renumber_accounts(config['accounts'])
        save_settings(config,self.data_root)
        self.config_data = config
        self.account_picker.remove_account(aid)
        for key, backup in list(self.account_picker.backups.items()):
            if backup == aid:
                self.account_picker.backups.pop(key)
        for key, group in list(self.account_picker.parallel.items()):
            self.account_picker.parallel[key] = tuple(member for member in group if member != aid)
        self._ensure_lane(aid).send('purge_account',{'id':aid,'shared':shared})
        self._refresh_accounts()

    def _delete_all_accounts(self):
        accounts = list(self.config_data.get('accounts', []))
        if not accounts:
            messagebox.showinfo('Xóa tất cả', 'Không có tài khoản nào để xóa.')
            return
        busy = [a['id'] for a in accounts
                if a['id'] in self.running or a['id'] in self.mobile_closing_accounts
                or any(a['id'] in (run.primary, run.backup) for run in self.backup_runs.values())]
        if busy:
            messagebox.showwarning('Đang dùng', 'Có tài khoản đang chạy. Bấm "Dừng tất cả" trước khi xóa.')
            return
        if not messagebox.askyesno('Xóa TẤT CẢ tài khoản',
                f'Xóa toàn bộ {len(accounts)} tài khoản khỏi MuseVideo?\n\n'
                'Hồ sơ Chrome riêng và cookie đăng nhập trên máy sẽ bị xóa vĩnh viễn.\n'
                'Không thể hoàn tác.', default='no', icon='warning'):
            return
        numbers = [int(self.config_data.get('last_account_number', 0))]
        for a in accounts:
            suffix = a['id'].removeprefix('acc_')
            if suffix.isdecimal():
                numbers.append(int(suffix))
        config = {**self.config_data, 'accounts': [], 'last_account_number': max(numbers)}
        save_settings(config, self.data_root)
        self.config_data = config
        self.account_picker.backups.clear()
        for key in list(self.account_picker.parallel):
            self.account_picker.parallel[key] = ()
        for a in accounts:
            aid = a['id']
            self.account_picker.remove_account(aid)
            self._ensure_lane(aid).send('purge_account',
                                        {'id': aid, 'shared': bool(a.get('batch_account_id'))})
        self._refresh_accounts()
        self.notice_var.set(f'Đã xóa {len(accounts)} tài khoản.')

    def _next_local_account(self, accounts):
        profiles = self.data_root / 'profiles'
        numbers = [int(self.config_data.get('last_account_number',0))]
        for aid in [a['id'] for a in accounts] + [p.name for p in profiles.glob('acc_*')]:
            prefix, _, suffix = aid.partition('_')
            if prefix == 'acc' and suffix.isascii() and suffix.isdecimal():
                numbers.append(int(suffix))
        number = max(numbers) + 1
        return {'id':f'acc_{number:02d}','label':f'Muse {number}','enabled':True}

    def _ensure_lane(self,aid):
        if aid not in self.lanes:
            self.lanes[aid]=self._new_lane(aid)
        return self.lanes[aid]

    def _new_lane(self,aid):
        return BrowserWorker(self.data_root,
                {'url':self.url_var.get(),'selectors':{'prompt':self.prompt_var.get(),'generate':self.send_var.get(),
                                                        'image':self.config_data['selectors'].get('image','button > img'),
                               'new_chat':self.new_chat_var.get().strip()}},
                lambda event,payload,account=aid:self.events.put((account,event,payload)))

    def _capture_selector(self,kind):
        aid=self._selected_account_id()
        if not aid:return
        if self.running:
            messagebox.showwarning('Đang render','Chỉ thay đổi selector chung khi tất cả Chrome đã dừng.');return
        if aid not in self.lanes:
            messagebox.showinfo('Mở Chrome','Mở Chrome/Đăng nhập rồi chọn lại.');return
        self.lanes[aid].send('capture',{'id':aid,'kind':kind})
        self.notice_var.set('Chuyển sang Chrome, nhấp trực tiếp phần tử cần chọn; tối đa 60 giây.')

    def _accept_more_files(self):
        # Explicit action after manual login. Never silently reuse a Chrome
        # with a potentially delayed result from an earlier prompt.
        if not self.scheduler:return
        aid=self._selected_account_id()
        if aid in self.account_hazard:
            if not messagebox.askyesno('XÁC NHẬN KHÔI PHỤC CHROME',
                    'Chrome này từng có lỗi hoặc phản hồi Muse chưa rõ.\n'
                    'Bạn đã kiểm tra tài khoản, xử lý kết quả đến muộn và chuyển sang hội thoại MỚI sạch?\n\n'
                    'Chỉ nhận thêm TXT sau khi xác nhận.',default='no',icon='warning'):
                return
            self.account_hazard.discard(aid)
        self._scan(silent=True)
        if self.run_all_requested or self.running:
            self._dispatch()
        else:
            self.notice_var.set('Đã quét TXT mới. Nhấn Chạy các tab song song để bắt đầu.')

    def _open_selected_chrome(self):
        self._open_account_chrome(self._selected_account_id())

    def _close_all_chrome(self):
        if self.running:
            messagebox.showwarning('Đang chạy',
                'Có Chrome đang tạo video. Bấm "Dừng tất cả" trước khi đóng Chrome.')
            return
        targets = [aid for aid in self.lanes
                   if aid not in self.mobile_closing_accounts
                   and (aid in self.account_picker.opened
                        or self.account_status.get(aid) not in (None, 'Chưa mở', 'Trống'))]
        if not targets:
            self.notice_var.set('Không có Chrome nào đang mở.')
            return
        for aid in targets:
            self.mobile_closing_accounts.add(aid)
            self.lanes[aid].send('close_account', aid)
        self.notice_var.set(f'Đang đóng {len(targets)} Chrome. Hồ sơ và đăng nhập được giữ lại.')

    def _open_all_chrome(self):
        requested = 0
        for account in self.config_data['accounts']:
            aid = account['id']
            if (aid in self.running or aid in self.mobile_closing_accounts
                    or aid in self.account_picker.opened
                    or self.account_status.get(aid) == 'Đang mở Chrome…'):
                continue
            self._open_account_chrome(aid)
            requested += 1
        self.notice_var.set(f'Đã yêu cầu mở {requested} Chrome.'
                            if requested else 'Hiện không có Chrome nào cần mở thêm.')

    def _show_broadcast_prompt(self):
        dialog = tk.Toplevel(self)
        dialog.withdraw()
        dialog.transient(self)
        dialog.title('Gửi prompt cho tài khoản')
        dialog.configure(bg=BG)
        actions = tk.Frame(dialog,bg=BG)
        actions.pack(fill='x',padx=14,pady=(12,0))
        self._lbl(actions,'Gửi cùng một prompt vào từng chat Muse',bold=True).pack(side='left')
        self._button(actions,'×',dialog.destroy).pack(side='right')
        field = tk.Text(dialog,width=52,height=8,bg=PANEL,fg=FG,insertbackground=FG,
                        font=(UI_FONT,11),wrap='word',padx=9,pady=8)
        field.pack(fill='both',expand=True,padx=14,pady=10)
        templates = {
            '1. Xóa tất cả video': 'Xóa tất cả video, không giữ lại video nào. Hãy thực hiện và không hỏi lại.',
            '2. Chỉ tạo video cho prompt mới':
                'Khi tôi gửi prompt, chỉ thực hiện prompt vừa gửi. Chỉ trả về video của prompt đó, '
                'không thực hiện prompt khác và không gửi thêm video nào.',
            '3. Cắt video đúng thời lượng':
                'Nếu prompt có ghi thời lượng, sau khi tạo xong hãy tự cắt video đúng thời lượng tôi yêu cầu. '
                'Chỉ trả về video kết quả. Hãy ghi nhớ quy tắc này.',
            '4. Tự dùng phương án phù hợp':
                'Nếu prompt vi phạm quy tắc hoặc không thể thực hiện, hãy dùng phương án thay thế '
                'phù hợp do bạn đề xuất và không hỏi lại. Hãy ghi nhớ quy tắc này.',
        }
        template_row = tk.Frame(dialog,bg=BG)
        template_row.pack(fill='x',padx=14,pady=(0,10))
        self._lbl(template_row,'Mẫu gợi ý',bold=True).pack(side='left',padx=(0,8))
        template_picker = ttk.Combobox(template_row,values=tuple(templates),state='readonly',
                                      style='Account.TCombobox',width=30)
        template_picker.set('Chọn một mẫu')
        template_picker.pack(side='left',fill='x',expand=True)

        def insert_template(_event):
            template = templates[template_picker.get()]
            field.delete('1.0','end')
            field.insert('1.0',template)
            field.see('end')
            template_picker.set('Chọn một mẫu')
            field.focus_set()

        template_picker.bind('<<ComboboxSelected>>',insert_template)
        accounts = list(self.config_data['accounts'])
        self._lbl(dialog,'Chọn tài khoản nhận prompt',bold=True).pack(anchor='w',padx=14)
        select_all = tk.BooleanVar(master=dialog)

        def toggle_all():
            if select_all.get():
                choices.selection_set(0,'end')
            else:
                choices.selection_clear(0,'end')

        tk.Checkbutton(dialog,text='Chọn tất cả',variable=select_all,command=toggle_all,
                       bg=BG,fg=FG,selectcolor=PANEL,activebackground=BG,activeforeground=FG,
                       state='normal' if accounts else 'disabled').pack(anchor='w',padx=14)
        account_row = tk.Frame(dialog,bg=BG)
        account_row.pack(fill='x',padx=14,pady=(6,8))
        choices = tk.Listbox(account_row,selectmode='multiple',exportselection=False,
                             height=min(7,max(1,len(accounts))),bg=PANEL,fg=FG,
                             selectbackground='#087466',font=(UI_FONT,10))
        scrollbar = ttk.Scrollbar(account_row,orient='vertical',command=choices.yview)
        choices.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right',fill='y')
        choices.pack(side='left',fill='x',expand=True)
        for account in accounts:
            choices.insert('end',self._account_display(account))
        choices.bind('<<ListboxSelect>>',lambda _:select_all.set(
            bool(accounts) and len(choices.curselection()) == len(accounts)))
        footer = tk.Frame(dialog,bg=BG)
        footer.pack(fill='x',padx=14,pady=(0,12))

        def submit():
            message = field.get('1.0','end-1c').strip()
            if not message or len(message) > 12000:
                messagebox.showwarning('Gửi prompt','Nhập từ 1 đến 12.000 ký tự.',parent=dialog)
                return
            if getattr(self,'broadcast_pending',None):
                messagebox.showinfo('Gửi prompt','Lượt gửi trước vẫn đang xử lý.',parent=dialog)
                return
            recipients = [accounts[index] for index in choices.curselection()]
            if not recipients:
                messagebox.showinfo('Gửi prompt','Hãy chọn ít nhất một tài khoản.',parent=dialog)
                return
            selectors = {'prompt':self.prompt_var.get().strip(),'generate':self.send_var.get().strip()}
            if not all(selectors.values()):
                messagebox.showwarning('Gửi prompt','Hãy cấu hình ô prompt và nút gửi trong Cài đặt.',parent=dialog)
                return
            self.broadcast_pending = {a['id'] for a in recipients}
            self.broadcast_failures = []
            self.broadcast_total = len(recipients)
            for account in recipients:
                self._ensure_lane(account['id']).send('broadcast_prompt',{
                    'account':account,'text':message,'selectors':selectors})
            # Keep the dialog open and the account selection intact; only empty the text box.
            field.delete('1.0','end')
            field.focus_set()
            self.notice_var.set(f'Đã đưa prompt vào hàng gửi cho {len(recipients)} tài khoản.')

        self._button(footer,'➤ Gửi',submit,primary=True).pack(side='right')
        tk.Label(footer,textvariable=self.notice_var,bg=BG,fg=MUTED,anchor='w',justify='left',
                 wraplength=300,font=(UI_FONT,9)).pack(side='left',fill='x',expand=True,padx=(0,10))
        self._show_account_dialog(dialog)
        field.focus_set()

    def _open_account_chrome(self, aid):
        if not aid or aid in self.mobile_closing_accounts:return
        key=self.running.get(aid)
        slots=self.auto_slots.get(key)
        retired_owner=(slots is not None and aid not in slots and
                       self.scheduler.account_for(key)==aid)
        if key and not retired_owner:
            self.notice_var.set('Tài khoản vẫn thuộc lượt đang chạy. Hãy thử mở sau khi tool giải phóng tài khoản.')
            return
        account=next((a for a in self.config_data['accounts'] if a['id']==aid),None)
        if not account:return
        if retired_owner:
            if aid not in self.manual_reopen_lanes:
                self.manual_reopen_lanes[aid]=self._new_lane(aid)
            lane=self.manual_reopen_lanes[aid]
        else:
            lane=self._ensure_lane(aid)
        lane.send('open_account',account)
        self.account_status[aid]='Đang mở Chrome…'
        self._refresh_accounts()

    def _active_accounts(self):
        return [a for a in self.config_data['accounts'] if a.get('enabled',True) and a['id'] not in self.account_hazard]

    def _run_all(self):
        if self.run_all_requested or self.auto_runs or self.auto_closing:
            return
        if not self.running and not self._save_config():return
        self._scan(silent=True)
        if not self.scheduler:
            messagebox.showwarning('Chưa chọn nguồn','Chọn thư mục chứa promt_video/*.txt trước.');return
        if any(not self._automatic_account_limit(key) for key in self.scheduler.pending()):
            messagebox.showwarning('Số tài khoản tối đa','Nhập số nguyên từ 1 đến 999 cho mỗi tab.')
            return
        self.manual_stop=False;self.run_all_requested=True
        self.auto_tried.clear()
        self.auto_limits = {key: self._automatic_account_limit(key)
                            for key in self.scheduler.pending()}
        self.auto_failed_accounts.clear()
        self.auto_blocked.clear()
        self._dispatch()

    def _replace_automatic_account(self, owner, data):
        failed = data['id']
        self.auto_failed_accounts.add(failed)
        try:
            key = self.running.get(owner)
            lane = self.lanes.get(owner)
            slots = self.auto_slots.get(key)
            if slots is None or failed not in slots or not data['closed']:
                return
            slots.remove(failed)
            if failed != owner:
                self.running.pop(failed, None)
                self.lanes.pop(failed, None)
                self.parallel_runs[owner] = tuple(
                    member for member in self.parallel_runs[owner] if member != failed)
            if (not data.get('replace', True) or lane is None or self.manual_stop
                    or self.pause_requested.get(owner) or len(slots) >= self.auto_limits[key]):
                return
            if not self._fill_automatic_slots(key):
                self._log(f'[{key}] Hết tài khoản rảnh để thay {failed}.')
        finally:
            data['ack'].set()

    def _fill_automatic_slots(self, key):
        slots = self.auto_slots.get(key)
        owner = self.scheduler.account_for(key) if self.scheduler else None
        lane = self.lanes.get(owner)
        admissions = getattr(lane, 'admission_requests', None)
        if (slots is None or admissions is None or self.manual_stop
                or owner in self.pause_requested or key in self.auto_blocked):
            return 0
        missing = self.auto_limits.get(key, 0) - len(slots)
        if missing <= 0:
            return 0
        reserved = set(self.account_picker.selected.values())
        available = self.account_picker.available(
            self.config_data['accounts'], key, running_accounts=self.running,
            hazardous_accounts=self.account_hazard | self.mobile_closing_accounts |
                self.auto_failed_accounts)
        group = [a for a in available if a['id'] not in reserved
                 and a['id'] not in self.auto_tried[key]][:missing]
        for account in group:
            aid = account['id']
            old_lane = self.lanes.get(aid)
            worker = None
            if old_lane is not None and old_lane is not lane:
                old_lane.send('quit')
                worker = old_lane.worker
            self.auto_tried[key].add(aid)
            slots.add(aid)
            self.lanes[aid] = lane
            self.running[aid] = key
            self.account_picker.opened.add(aid)
            self.parallel_runs[owner] += (aid,)
            self.account_status[aid] = 'Đang chuẩn bị tham gia'
            admissions.put((account, worker))
            self._log(f'[{key}] Bổ sung {aid} · {len(slots)}/{self.auto_limits[key]} tài khoản.')
        return len(group)

    def _automatic_account_limit(self,key):
        try:
            value = int(self.tab_account_limits[key].get())
        except (KeyError, ValueError):
            return 0
        return value if 1 <= value <= 999 else 0

    def _dispatch(self, only_key=None, *, quiet=False, auto_single=False):
        if self.manual_stop or not self.scheduler:return
        added=self.scheduler.refresh()
        for k in added:self._add_file_tab(k)
        targets=([only_key] if only_key is not None else self.scheduler.pending())
        started=0
        for key in targets:
            if key not in self.scheduler.pending():continue
            if key in self.auto_closing.values():
                continue
            automatic = auto_single or (only_key is None and self.run_all_requested)
            group = None
            if automatic:
                if key in self.paused_tabs or self._chain_enabled(key):
                    continue
                available = self.account_picker.available(
                    self.config_data['accounts'], key, running_accounts=self.running,
                    hazardous_accounts=self.account_hazard | self.mobile_closing_accounts | self.auto_failed_accounts)
                reserved = set(self.account_picker.selected.values())
                group = [a for a in available if a['id'] not in reserved
                         and a['id'] not in self.auto_tried.get(key, ())][
                    :self.auto_limits.get(key, 0)]
            aid = (group[0]['id'] if group else None) if automatic else self.account_picker.selected.get(key)
            if not aid:
                if only_key is not None and not quiet:
                    messagebox.showwarning('Chưa có tài khoản',
                        'Không còn tài khoản rảnh để tự cấp cho tab.' if automatic else
                        'Tab chưa có tài khoản chính. Hãy chọn trong nút Chọn Tài Khoản của tab.')
                continue
            account=next((a for a in self.config_data['accounts'] if a['id']==aid),None)
            if (not account or not account.get('enabled',True) or account_limit_active(account)
                    or aid in self.account_hazard or aid in self.mobile_closing_accounts):
                if only_key is not None and not quiet:
                    messagebox.showwarning('Tài khoản không sẵn sàng',
                        'Tài khoản đã tắt hoặc Chrome cần kiểm tra; hãy chọn tài khoản khác.')
                continue
            if (aid in self.running or aid in self.scheduler.claimed.values()
                    or any(owner != key and other == aid
                           for owner,other in self.account_picker.selected.items())):
                if only_key is not None and not quiet:
                    messagebox.showwarning('Trùng tài khoản',
                        'Tài khoản này đang chạy hoặc đã được tab khác giữ. Không thể chạy trùng Chrome.')
                continue
            # Claim before calling the asynchronous worker. Never use automatic
            # zip(pending, free Chromes): every TXT has an explicit selection.
            self.scheduler.claimed[key]=aid
            self._start_job(key,aid,automatic_group=group)
            started+=1
        if not self.running and not started and not self.mobile_closing_accounts:
            self.run_all_requested=False
            if self.scheduler.pending():
                self.notice_var.set('Còn tab chưa chạy: kiểm tra tài khoản rảnh, số TK tối đa hoặc chế độ Nối cảnh.')
            else:
                self.notice_var.set('Không còn TXT mới cần xử lý. Các tab đã xong không tự reload.')
        self._refresh_accounts()
        self._update_summary()

    def _start_job(self,key,aid,*,automatic_group=None):
        if automatic_group is None and self.account_picker.selected.get(key) != aid:
            raise ValueError('Tài khoản chưa được chọn cho tab, không thể chạy sai Chrome.')
        if aid in self.running:
            raise ValueError('Tài khoản đang chạy một tab khác.')
        item=self.scheduler.items[key]
        acct=next(x for x in self.config_data['accounts'] if x['id']==aid)
        lane=self._ensure_lane(aid)
        lane.config={'url':self.url_var.get(),'selectors':{'prompt':self.prompt_var.get(),
                     'generate':self.send_var.get(), 'image':self.config_data['selectors'].get('image','button > img'),
                               'new_chat':self.new_chat_var.get().strip()}}
        # A PAUSE transfer always chains from the last VERIFIED MP4, even if
        # chain mode was disabled for the earlier clips. The migration marker
        # is persisted so a later restart still knows this is a chained tab.
        journal = journal_for(item)
        transferred = any(st.get('transfer_from_pause') for st in journal.status)
        pause_transfer = key in self.pause_resume_tabs
        chain = self._chain_enabled(key)
        backup = self.account_picker.backups.get(key) if chain else None
        backup_run = self.backup_runs.get(key)
        if backup_run is None and backup and backup != aid and any(
                a['id']==backup and a.get('enabled',True) for a in self.config_data['accounts']):
            scene = next((i for i, st in enumerate(journal.status, 1) if st['state']!='done'), 0)
            backup_run = BackupRun(aid, backup, aid, scene, time.monotonic() + BACKUP_WAIT_SECONDS)
            self.backup_runs[key] = backup_run
            self.account_picker.held_primary[key] = aid
        paired = backup_run is not None
        batch_field = self.tab_open_batch_sizes[key]
        try:
            batch_size = max(1, min(999, int(batch_field.get())))
        except ValueError:
            batch_size = int(self.config_data.get('default_open_batch_size',20))
        batch_field.set(str(batch_size))
        opts=RunOptions(file_path=item.source,output_root=item.output,direct_folder=True,media_type='video',
                        chain_last_frame=chain,
                        allow_previous_nonchain=bool(pause_transfer or transferred or paired or chain),
                        reference_image=self.first_ref_var.get().strip(),
                        reference_root=str(self.scheduler.root),timeout_seconds=int(self.timeout_var.get()),
                        pause_seconds=float(self.pause_var.get()),max_retries=0 if paired else 1,
                        allow_independent_after_chain=not chain, open_batch_size=batch_size)
        self.pause_resume_tabs.discard(key)
        # Only chain mode uses the chain-specific reset preparation.
        if key in self.reset_restart_tabs:
            if chain:
                lane.send('reset_active')
            self.reset_restart_tabs.discard(key)
        # A new run explicitly clears an earlier stop, before queuing its action.
        lane.stop_event.clear()
        lane.pause_now.clear()
        if not chain:
            lane.reset_event.clear()
            lane.reset_requires_fresh_chat = False
        self.account_picker.opened.add(aid)
        self.paused_tabs.discard(key)
        self.running[aid]=key
        self.account_status[aid]='Đang tạo video'
        self.account_phases[aid]='Chuẩn bị gửi prompt đầu tiên'
        self.diagnostics.record('INFO','TAB_RUN_START','Bắt đầu chạy tab',tab=key,account=aid)
        self.lane_errors.pop(aid,None)
        group = [acct]
        previous_workers = []
        if automatic_group is not None:
            group = automatic_group
        elif not chain:
            extra = set(self.account_picker.parallel.get(key, ()))
            group.extend(a for a in self.config_data['accounts'] if a['id'] in extra
                         and a['id'] != aid and a.get('enabled',True) and not account_limit_active(a)
                         and a['id'] not in self.running
                         and a['id'] not in self.account_hazard
                         and a['id'] not in self.mobile_closing_accounts)
        if len(group) > 1 or automatic_group is not None:
            self.parallel_runs[aid] = tuple(a['id'] for a in group)
            for account in group[1:]:
                member = account['id']
                old_lane = self.lanes.get(member)
                if old_lane is not None and old_lane is not lane:
                    old_lane.send('quit')
                    previous_workers.append(old_lane.worker)
                self.lanes[member] = lane
                self.running[member] = key
                self.account_picker.opened.add(member)
        lane.admission_requests = None if chain else queue.Queue()
        if automatic_group is not None:
            self.auto_runs.add(key)
            self.auto_slots[key] = {a['id'] for a in group}
            self.auto_tried.setdefault(key, set()).update(a['id'] for a in group)
        lane.send('run',{'options':opts,'accounts':group,'previous_workers':previous_workers,
                         'admissions':lane.admission_requests,'automatic':automatic_group is not None})
        self.notice_var.set(f'Đang chạy {item.source.name} · {len(group)} tài khoản Muse.')
        self._update_file_status(key,render=self._selected_file()==key)
        self._refresh_accounts()

    def _run_one(self):
        key=self._selected_file()
        if not key:
            messagebox.showinfo('Chọn tab','Hãy chọn tab TXT cần chạy.');return
        self._vpn_gate(lambda: self._run_one_checked(key))

    def _run_specific_tab(self, key):
        if not self.scheduler or key not in self.scheduler.items:
            messagebox.showwarning('Chạy tab', 'Không tìm thấy tab TXT tương ứng.')
            return
        self._vpn_gate(lambda: self._run_one_checked(key))

    def _vpn_gate(self, proceed):
        """Run `proceed` only if the public IP is in Canada; otherwise stop and tell the user."""
        if getattr(self,'_vpn_checking',False):
            return
        self._vpn_checking=True
        self.notice_var.set('Đang kiểm tra VPN (cần IP Canada / Mỹ / Nhật)…')
        box={}
        def work():
            try: box['result']=detect_public_country()
            except Exception as exc: box['error']=str(exc)
        threading.Thread(target=work,daemon=True).start()
        def wait():
            if not box:
                self.after(100,wait);return
            self._vpn_checking=False
            if 'result' in box:
                ip,country=box['result']
                if country in ALLOWED_COUNTRIES:
                    self.notice_var.set(f'VPN OK · {ALLOWED_COUNTRIES[country]} ({ip}). Đang chạy…')
                    proceed();return
                msg=(f'CHƯA BẬT VPN ĐÚNG QUỐC GIA — không chạy.\n\nIP hiện tại: {ip}\nQuốc gia: {country}\n\n'
                     'Hãy bật Proton VPN và chọn Canada, Mỹ hoặc Nhật, rồi bấm chạy lại.')
            else:
                msg=('Không kiểm tra được VPN nên không chạy.\n\n'
                     f'{box["error"]}\n\nKiểm tra kết nối mạng/VPN rồi bấm chạy lại.')
            self.notice_var.set('⚠ Chưa bật VPN Canada/Mỹ/Nhật — đã chặn chạy.')
            self._log('[VPN] '+msg.replace('\n',' '))
            messagebox.showerror('Chưa bật VPN',msg,parent=self)
        wait()

    def _run_one_checked(self,key,*,followup=False):
        if not self.running and not self._save_config():return
        if key in self.paused_tabs:
            self._resume_tab(key)
            if not followup and key in self.running.values():
                self._queue_followup_tabs(key)
            return
        if key in self.scheduler.blocked and key not in self.scheduler.claimed:
            self.scheduler.resume(key)
        auto_single = not self.account_picker.selected.get(key)
        if auto_single:
            if key not in self.scheduler.pending() or key in self.auto_closing.values():
                return
            if self._chain_enabled(key):
                messagebox.showwarning('Nối cảnh','Hãy chọn tài khoản hoặc tắt Nối cảnh để tự cấp tài khoản.')
                return
            limit = self._automatic_account_limit(key)
            if not limit:
                messagebox.showwarning('Số tài khoản tối đa','Nhập số nguyên từ 1 đến 999.')
                return
            if not self.auto_runs and not self.run_all_requested and not self.auto_closing:
                self.auto_failed_accounts.clear()
            self.auto_tried[key] = set()
            self.auto_blocked.discard(key)
            self.auto_limits[key] = limit
        self.manual_stop=False
        self._dispatch(only_key=key,auto_single=auto_single,quiet=followup)
        if not followup and key in self.running.values():
            self._queue_followup_tabs(key)

    def _queue_followup_tabs(self, key):
        pending = set(self.scheduler.pending()) - self.paused_tabs
        self.followup_tabs = [tab for tab in self.tab_frames if tab != key and tab in pending]

    def _poll_followup_tabs(self):
        if self.manual_stop or self.run_all_requested or not self.scheduler:
            self.followup_tabs.clear()
            return
        if self.running or self.scheduler.claimed or self.mobile_closing_accounts or self.auto_closing:
            return
        while self.followup_tabs:
            key = self.followup_tabs.pop(0)
            if key in self.paused_tabs or key not in self.scheduler.pending():
                continue
            if not self.account_picker.selected.get(key) and (
                    self._chain_enabled(key) or not self._automatic_account_limit(key)):
                self._log(f'[TAB {key}] Bỏ qua lượt chạy tiếp: kiểm tra cấu hình tài khoản.')
                continue
            self._run_one_checked(key, followup=True)
            if key in self.running.values():
                self.file_notebook.select(self.tab_frames[key])
                return
            self._log(f'[TAB {key}] Bỏ qua lượt chạy tiếp: không có tài khoản sẵn sàng.')

    def _reset_tab(self, key, *, confirm=True):
        """User-initiated reset of ONE TXT lane, not global batch state.

        During an active wait, signal the background thread immediately (no
        cross-thread Playwright access) and requeue only AFTER action_finished.
        """
        if not self.scheduler or key not in self.scheduler.items:
            messagebox.showwarning('RESET', 'Không tìm thấy tab TXT tương ứng.')
            return
        item = self.scheduler.items[key]
        try:
            st = status_for(item)
            if st['done'] == st['total']:
                self.notice_var.set('RESET: tất cả MP4 của tab đã lưu.')
                return
        except Exception as exc:
            self.notice_var.set(f'RESET: không đọc được trạng thái: {exc}')
            return
        aid = self.scheduler.account_for(key)
        if aid in self.reset_pending:
            self.notice_var.set('RESET đang thực hiện cho Chrome này.')
            return
        if confirm and not messagebox.askyesno('Xác nhận RESET tab ' + item.name,
                'Dừng chờ kết quả Muse hiện tại và tạo lại đúng prompt CHƯA hoàn thành?\n\n'
                'App giữ MP4 đã hoàn thành và chạy lại các cảnh chưa xong theo chế độ đang chọn.\n\n'
                'Video Muse cũ có thể vẫn tạo xong sau khi reset và sẽ KHÔNG được tự gán. Tiếp tục?',
                default='no'):
            return
        run = self._cancel_backup_run(key)
        if run:
            self.account_picker.selected[key] = run.primary
        if aid and aid in self.running:
            self.reset_pending[aid] = key
            self.account_hazard.add(aid)  # prevent dispatching another TXT into this Chrome
            self.notice_var.set(f'[RESET {item.name}] Đang NGẮT tác vụ cũ / cooldown; sau đó tự gửi lại prompt...')
            self.diagnostics.record('INFO','RESET_CLICK','Ngắt chờ cũ và chuẩn bị gửi lại',tab=key,account=aid,phase=self.account_phases.get(aid))
            self._log(f'[RESET TAB {item.name}] Yêu cầu ngắt Chrome {aid}; đợi action_finished rồi resume chính tab.')
            self.lanes[aid].send('reset_active' if self._chain_enabled(key) else 'pause_now')
        else:
            self._start_reset_resume(key)

    def _start_reset_resume(self, key, preferred_aid=None):
        """Resume only missing jobs; reserve the SAME Chrome after manual RESET.

        Calling the generic dispatcher could leave the reset tab pending behind
        other TXT claims and would show no visible resend to the operator.
        """
        if not self.scheduler or key not in self.scheduler.items:
            return
        try:
            journal = journal_for(self.scheduler.items[key])
            remaining = rearm_unfinished_for_manual_resume(journal)
            if remaining == 0:
                self.notice_var.set('RESET: tab đã hoàn thành, không tạo lại video.')
                return
            self.scheduler.resume(key)
            if self._chain_enabled(key):
                self.reset_restart_tabs.add(key)
            self.manual_stop = False
            self.notice_var.set(f'[RESET {key}] Đã mở lại {remaining} cảnh; đang chuẩn bị Chrome gửi lại prompt.')
            if getattr(self, 'diagnostics', None):
                self.diagnostics.record('INFO','RESET_REQUEUE','Đưa prompt chưa hoàn thành vào hàng chờ reset',tab=key,account=preferred_aid,remaining=remaining)
            self._log(f'[RESET TAB {key}] Chạy lại {remaining} cảnh chưa xong theo chế độ đang chọn.')
            if preferred_aid and (not hasattr(self,'account_picker') or
                    self.account_picker.selected.get(key)==preferred_aid) and preferred_aid not in self.running and preferred_aid not in self.mobile_closing_accounts and any(
                    a.get('enabled', True) and a['id'] == preferred_aid
                    for a in self.config_data['accounts']):
                # This Chrome JUST became idle after the interrupted action.
                # Reserve the tab before any normal scheduler dispatch.
                self.scheduler.claimed[key] = preferred_aid
                self.waiting_reset_tabs.discard(key)
                self._log(f'[RESET TAB {key}] Đã giữ Chrome {preferred_aid} để chạy lại cảnh còn thiếu.')
                self._start_job(key, preferred_aid)
            else:
                self.waiting_reset_tabs.add(key)
                self._log(f'[RESET TAB {key}] Chưa có Chrome rảnh; tự chạy khi một Chrome sẵn sàng.')
                self._try_pending_resets()
        except Exception as exc:
            if getattr(self, 'diagnostics', None):
                self.diagnostics.exception('RESET_RESUME_FAILED',exc,tab=key,account=preferred_aid)
            self._log(f'[RESET TAB {key}] Không thể tiếp tục an toàn: {exc}')
            self.notice_var.set(f'Không thể RESET: {exc}')

    def _try_pending_resets(self):
        """Give manually reset TXT priority as soon as a Chrome becomes free."""
        if not self.scheduler or self.manual_stop:
            return
        for key in list(self.waiting_reset_tabs):
            group = set(self.account_picker.parallel.get(key, ()))
            group.add(self.account_picker.selected.get(key))
            if group & self.mobile_closing_accounts:
                continue
            if key in self.scheduler.claimed:
                self.waiting_reset_tabs.discard(key)
                continue
            if not self._active_accounts():
                # A previous timeout may have marked an account hazardous.
                # Explicit user RESET authorizes one new readiness probe,
                # never a login/quota bypass, always a fresh conversation.
                for account in self.config_data['accounts']:
                    aid = account['id']
                    if account.get('enabled', True) and aid not in self.running:
                        self.account_hazard.discard(aid)
                        break
            self._dispatch(only_key=key, quiet=True)
            if key in self.scheduler.claimed:
                self.waiting_reset_tabs.discard(key)
            else:
                self.notice_var.set(f'RESET {key}: chờ một Chrome rảnh và sẵn sàng.')

    def _stop_all(self):
        for key in list(self.backup_runs):
            run = self._cancel_backup_run(key)
            self.account_picker.selected[key] = run.primary
        self.reset_pending.clear()
        self.pause_requested.clear()
        self.reset_restart_tabs.clear()
        self.waiting_reset_tabs.clear()
        self.manual_stop=True;self.run_all_requested=False
        for lane in {self.lanes[aid] for aid in self.running if aid in self.lanes}:
            lane.send('stop')
        self.notice_var.set('Đã yêu cầu dừng; mỗi Chrome sẽ dừng an toàn sau thao tác hiện tại.')

    def _open_video_folder(self):
        if not self.scheduler:return
        reveal(self.scheduler.root/'video')

    def _open_prompt_folder(self):
        source_text = self.source_var.get().strip()
        source = self.scheduler.root if self.scheduler else Path(source_text).expanduser()
        if (not self.scheduler and not source_text) or not source.is_dir():
            messagebox.showwarning('Chưa chọn thư mục nguồn',
                                   'Hãy chọn thư mục nguồn trước khi mở thư mục prompt.')
            return
        reveal(source/'promt_video')

    def _update_summary(self):
        if not self.scheduler:return
        try:
            visible = [self.scheduler.items[key] for key in self.tab_frames
                       if key in self.scheduler.items]
            total=sum(item.total for item in visible)
            done=sum(status_for(item)['done'] for item in visible)
            self.summary_var.set(f'{len(self.tab_frames)} TXT · {done}/{total} MP4 đã lưu · '
                                 f'{len(self.running)} Chrome đang chạy · '
                                 f'{len(self.scheduler.pending())} tab đang chờ')
        except Exception:pass

    def _diagnostic_snapshot(self):
        snap = {
            'source': self.source_var.get(),
            'chain_last_frame': True,
            'running_lanes': ', '.join(f'{k}:{v}' for k,v in self.running.items()) or 'không',
            'pending_resets': ', '.join(f'{k}:{v}' for k,v in self.reset_pending.items()) or 'không',
            'manual_stop': self.manual_stop,
            'notice': self.notice_var.get(),
        }
        for account, phase in self.account_phases.items():
            snap[f'Chrome {account} · phase'] = phase
        if self.scheduler:
            for key, item in self.scheduler.items.items():
                try:
                    st=status_for(item)
                    snap[f'Tab {key}'] = (f'total={st["total"]}, done={st["done"]}, '
                                          f'waiting={st.get("pending", "?")}, failed={st.get("failed", "?")}')
                except Exception as exc:
                    snap[f'Tab {key}'] = f'Không đọc được: {exc}'
        return snap

    def _export_error_log(self):
        name = f'MuseVideo_ErrorReport_{self.diagnostics.session_id}.txt'
        target = filedialog.asksaveasfilename(title='Lưu báo cáo để gửi phân tích',
                     initialfile=name, defaultextension='.txt',
                     filetypes=[('Báo cáo TXT', '*.txt')],
                     initialdir=str(self.diagnostics.directory))
        if not target:
            return
        try:
            self.diagnostics.report(Path(target), snapshot=self._diagnostic_snapshot())
            self._log(f'Đã xuất báo cáo lỗi: {target}')
            messagebox.showinfo('Đã xuất log',
                'File báo cáo đã lưu. Hãy xem nội dung rồi gửi file TXT này để phân tích.\n'
                'Không gửi thư mục profiles hoặc cookie Chrome.')
        except Exception as exc:
            self.diagnostics.exception('EXPORT_ERROR_REPORT_FAILED', exc)
            messagebox.showerror('Xuất log thất bại', str(exc))

    def report_callback_exception(self, exc_type, exc_value, exc_tb):
        self.diagnostics.record('ERROR','UI_CALLBACK_CRASH',
             ''.join(__import__('traceback').format_exception(exc_type, exc_value, exc_tb)))
        # Never let the error popup itself kill the app; show at most one at a time.
        if getattr(self, '_error_popup_open', False):
            return
        self._error_popup_open = True
        try:
            messagebox.showerror('Lỗi giao diện',
                'Ứng dụng gặp lỗi. Đã ghi file log; nhấn XUẤT LOG LỖI để gửi phân tích.')
        except Exception:
            pass
        finally:
            self._error_popup_open = False

    def _log(self,text):
        if hasattr(self, 'diagnostics'):
            self.diagnostics.record('INFO','UI_LOG', text)
        self.log_widget.insert('end',str(text)+'\n')
        self.log_widget.see('end')
        if float(self.log_widget.index('end-1c').split('.')[0])>400:
            self.log_widget.delete('1.0','150.0')

    def _poll(self):
        event_deadline = time.monotonic() + .035
        try:
            for _ in range(140):
                if time.monotonic() >= event_deadline:
                    break
                try:aid,event,data=self.events.get_nowait()
                except queue.Empty:break
                if event in ('account','account_closed','job_phase','batch_job_phase') and isinstance(data,dict):
                    aid = data.get('id') or data.get('account') or aid
                if event=='log':
                    self._log(f'[{aid}] {data}')
                    if 'TẠM NGƯNG' in str(data) or 'Chưa mở lại an toàn' in str(data):
                        self.account_hazard.add(aid)
                elif event == 'account_error' and isinstance(data, dict):
                    self._record_account_error(data.get('id', aid), data.get('error', ''))
                elif event == 'account_ok' and isinstance(data, dict):
                    self._clear_account_note(data.get('id', aid))
                elif event == 'daily_limit':
                    member = data['id']
                    account = next((a for a in self.config_data['accounts'] if a['id']==member), None)
                    if account is not None:
                        account['daily_limit_until'] = data['until']
                        until = time.strftime('%d/%m/%Y %H:%M', time.localtime(data['until']))
                        self._log(f'[{member}] Giới hạn ngày · bỏ qua khi chạy đến {until}.')
                        try:
                            save_settings(self.config_data, self.data_root)
                        except OSError as exc:
                            self._log(f'[{member}] Không lưu được hạn chờ: {exc}')
                elif event == 'account_usage':
                    member = data['id']
                    manual = member in self.usage_manual
                    self.usage_manual.discard(member)
                    self.usage_pending.discard(member)
                    self.usage_due[member] = time.monotonic() + (300 if data['usage'] else 60)
                    if self.account_tree.exists(member) and member in self.account_picker.opened:
                        usage = data['usage']
                        if usage:
                            percent = self._additional_tokens_match(usage)
                            if percent and float(percent[1]) >= 80:
                                prefix = 'ĐÃ CHẠM GIỚI HẠN' if float(percent[1]) >= 100 else 'GẦN GIỚI HẠN'
                                usage = f'{prefix} · {usage}'
                            self.account_usage[member] = usage
                            account = next(a for a in self.config_data['accounts'] if a['id'] == member)
                            account['usage_snapshot'] = usage
                            account['usage_checked_at'] = time.strftime('%d/%m/%Y %H:%M')
                            try:
                                save_settings(self.config_data, self.data_root)
                            except OSError as exc:
                                self._log(f'[{member}] Không lưu được Usage: {exc}')
                        elif '%' not in self.account_usage.get(member, ''):
                            self.account_usage[member] = data.get('error') or 'Không đọc được Usage'
                        if manual:
                            self.notice_var.set(usage or
                                'Trong Chrome của tài khoản, mở Settings → General để xem Usage.')
                elif event=='mobile_screenshot':
                    key = data['tab']
                    request_id = data['request_id']
                    if (self.mobile is not None
                            and self.mobile.screenshots.get(key) == (request_id, None)):
                        self.mobile.screenshots[key] = (request_id, data['result'])
                elif event=='broadcast_prompt':
                    member = data['id']
                    if member in getattr(self,'broadcast_pending',()):
                        self.broadcast_pending.remove(member)
                        if not data['ok']:
                            self.broadcast_failures.append(member)
                            self._log(f"[Gửi prompt · {member}] {data['message']}")
                        completed = self.broadcast_total - len(self.broadcast_pending)
                        sent = completed - len(self.broadcast_failures)
                        failures = ', '.join(self.broadcast_failures)
                        self.notice_var.set(f'Đã gửi {sent}/{self.broadcast_total} tài khoản'
                            + (f' · Cần kiểm tra: {failures}' if failures else '')
                            + (f' · Còn chờ: {len(self.broadcast_pending)}' if self.broadcast_pending else ''))
                elif event=='purge_account':
                    self.notice_var.set(f'{aid} · {data}')
                elif event=='import_muse_session':
                    self.account_status[aid] = data
                elif event=='mobile_send_text':
                    if self.mobile is not None:
                        self.mobile.command_results[data['request_id']] = {
                            'ok': bool(data.get('ok')),
                            'message': str(data.get('message', ''))[:500]}
                    if data.get('ok'):
                        self.notice_var.set(f"[{data.get('tab', '')}] Đã gửi nội dung từ điện thoại vào Muse.")
                    else:
                        self.notice_var.set(f"[{data.get('tab', '')}] Không gửi được nội dung từ điện thoại: {data.get('message', '')}")
                elif event=='account':
                    self.account_status[aid]=data.get('state','Đã mở')
                    self.account_picker.opened.add(aid)
                    run = self.backup_runs.get(self.running.get(aid))
                    job = str(data.get('job', ''))
                    if run and job.isdecimal():
                        run.observe_scene(int(job), time.monotonic())
                elif event=='account_closed':
                    self.auto_closing.pop(aid, None)
                    self._on_account_closed(aid)
                    for key in self.tab_frames:
                        if key in self.auto_runs:
                            self._fill_automatic_slots(key)
                    if self.run_all_requested and not self.manual_stop:
                        self._dispatch(quiet=True)
                elif event in ('automatic_site_blocked','retry_exhausted'):
                    key = self.running.get(aid)
                    if key in self.auto_runs:
                        self.auto_blocked.add(key)
                elif event=='automatic_replace':
                    self._replace_automatic_account(aid, data)
                elif event=='captured':
                    if data.get('kind')=='prompt': self.prompt_var.set(data['selector'])
                    elif data.get('kind')=='generate': self.send_var.set(data['selector'])
                    elif data.get('kind')=='new_chat': self.new_chat_var.set(data['selector'])
                    self._log(f'[{aid}] Đã chọn selector {data.get("kind")}: {data.get("selector")}')
                    self._save_config(quiet=True)
                elif (event=='action_finished' and isinstance(data,dict)
                      and data.get('action')=='open_account'
                      and self.account_status.get(aid)=='Đang mở Chrome…'):
                    self.account_status[aid]='Không mở được Chrome'
                elif event=='error':
                    self.lane_errors[aid]=str(data)
                    self.diagnostics.record('ERROR','CHROME_ERROR',data,account=aid,tab=self.running.get(aid),phase=self.account_phases.get(aid))
                    self._log(f'[{aid}] LỖI: {data}')
                    if aid in self.running:
                        self.notice_var.set(f'Chrome {aid}: {str(data)[:180]}')
                elif event=='error_detail':
                    self.diagnostics.record('ERROR','CHROME_EXCEPTION_DETAIL',data,account=aid,tab=self.running.get(aid),phase=self.account_phases.get(aid))
                elif event in ('job_phase','batch_job_phase'):
                    phase = str(data.get('phase','Đang xử lý'))
                    if event == 'batch_job_phase' and self.account_phases.get(aid) == phase:
                        continue
                    self.account_phases[aid]=phase
                    self.diagnostics.record('INFO','JOB_PHASE',self.account_phases[aid],account=aid,tab=self.running.get(aid),job_id=data.get('job_id'))
                    if aid in self.running:
                        run = self.backup_runs.get(self.running[aid])
                        if run and isinstance(data.get('job_id'), int):
                            run.observe_scene(data['job_id'], time.monotonic())
                        self.notice_var.set(f'{self.running[aid]} · {aid}: {data.get("phase", "Đang xử lý")[:110]}')
                elif event=='action_finished' and isinstance(data,dict) and data.get('action')=='run' and aid in self.running:
                    key = self.running[aid]
                    members = self.parallel_runs.pop(aid, ())
                    if members:
                        lane = self.lanes[aid]
                        for member in members:
                            manual_lane=self.manual_reopen_lanes.pop(member,None)
                            if manual_lane is not None:
                                self.lanes[member]=manual_lane
                                continue
                            if member != aid:
                                self.running.pop(member, None)
                                self.pause_requested.pop(member, None)
                            self.mobile_closing_accounts.add(member)
                            if member in self.auto_slots.get(key, ()):
                                self.auto_closing[member] = key
                            lane.send('close_account', member)
                            self.lanes.pop(member, None)
                        lane.send('quit')
                    if key in self.backup_runs:
                        self._finish_backup_attempt(key, aid)
                        continue
                    requested_key = self.reset_pending.pop(aid, None)
                    paused_key = self.pause_requested.pop(aid, None)
                    # Keep the Chrome claimed until the run has truly finished,
                    # including any MP4 download and final-frame extraction.
                    self._finish_job(aid, defer_dispatch=bool(requested_key or paused_key),
                                     paused=bool(paused_key))
                    if paused_key and paused_key not in self.scheduler.finished:
                        self.paused_tabs.add(paused_key)
                        if aid not in self.mobile_closing_accounts:
                            self.account_picker.selected.pop(paused_key, None)
                        self.notice_var.set(f'[PAUSE {paused_key}] Đã ngắt. Chọn tài khoản rồi bấm Tiếp tục.')
                        self.diagnostics.record('INFO','TAB_PAUSE_IMMEDIATE',
                            'Đã ngắt luồng và giải phóng đặt chỗ',
                            tab=paused_key,account=aid)
                    if requested_key and members:
                        self.account_hazard.discard(aid)
                        self.lane_errors.pop(aid, None)
                        self._start_reset_resume(requested_key)
                    elif requested_key:
                        self.account_hazard.discard(aid)
                        self.lane_errors.pop(aid, None)
                        self._start_reset_resume(requested_key, preferred_aid=aid)
                    elif paused_key and self.run_all_requested and not self.manual_stop:
                        self._dispatch()
                elif event=='completed' and aid in self.running:
                    pass  # wait for idle after the WHOLE action, not first retry/progress
                elif (event=='action_finished' and isinstance(data,dict)
                      and data.get('action')=='close_account'
                      and data.get('account',aid) in self.mobile_closing_accounts):
                    aid = data.get('account',aid)
                    self.mobile_closing_accounts.discard(aid)
                    closing_key = self.auto_closing.pop(aid, None)
                    if closing_key is not None and self.scheduler is not None:
                        self.scheduler.blocked.add(closing_key)
                    self.account_hazard.add(aid)
                    self.notice_var.set(f'Không đóng được Chrome {aid}. Bấm Tạm dừng để thử lại.')
                    for key, run in list(self.backup_runs.items()):
                        if run.account == aid and run.phase == 'closing':
                            self._end_backup_run(key, 'Không đóng được Chrome trước khi đổi tài khoản.')
                    if self.run_all_requested and not self.manual_stop:
                        self._dispatch(quiet=True)
            if self.scheduler:
                self._cleanup_missing_file_tabs()
                key=self._selected_file()
                if key and self.running and key in self.running.values():
                    self._update_file_status(key,render=False)
                    now = time.monotonic()
                    if now - self.tab_gallery_refresh_at.get(key, 0.0) >= 4.5:
                        self.tab_gallery_refresh_at[key] = now
                        self._render_gallery(key)
                elif key:
                    self._update_file_status(key,render=False)
                if time.monotonic()-self.last_summary_poll>=5:
                    self._update_summary()
                    self.last_summary_poll=time.monotonic()
            self._refresh_accounts()
            self._poll_mobile()
            self._poll_backup_runs()
            self._poll_followup_tabs()
        except Exception as exc:
            try:
                self.diagnostics.exception('UI_POLL_ERROR',exc)
                self._log('Lỗi UI poll: '+str(exc))
            except Exception:pass
        now = time.monotonic()
        for aid in sorted(self.account_picker.opened):
            if (aid in self.lanes and aid not in self.running
                    and now >= self.usage_due.get(aid, 0) and aid not in self.usage_pending):
                self._queue_account_usage(aid)
                break
        self.after(1750,self._poll)

    def _on_account_closed(self, aid):
        self.usage_manual.discard(aid)
        self.usage_pending.discard(aid)
        self.usage_due.pop(aid, None)
        if '%' not in self.account_usage.get(aid, ''):
            self.account_usage.pop(aid, None)
        was_closing = aid in self.mobile_closing_accounts
        self.mobile_closing_accounts.discard(aid)
        keep_primary = next((key for key in self.waiting_reset_tabs
                             if self.account_picker.selected.get(key) == aid), None)
        self.account_picker.remove_account(aid)
        if keep_primary is not None:
            self.account_picker.selected[keep_primary] = aid
        self.account_status[aid] = 'Trống'
        self.account_hazard.discard(aid)
        self.account_phases.pop(aid, None)
        self.lane_errors.pop(aid, None)
        self.reset_pending.pop(aid, None)
        key = self.running.get(aid)
        if key and not any(aid in members for members in self.parallel_runs.values()):
            self.pause_requested[aid] = key
        for tab, run in list(self.backup_runs.items()):
            if run.account == aid and run.phase == 'closing':
                self._switch_backup_account(tab, run)
        if was_closing and not self.mobile_closing_accounts and self.waiting_reset_tabs:
            self._try_pending_resets()
        if was_closing:
            for tab, group in list(self.account_picker.parallel.items()):
                if tab in self.paused_tabs:
                    self.account_picker.parallel[tab] = tuple(member for member in group if member != aid)

    def _cancel_backup_run(self, key):
        run = self.backup_runs.pop(key, None)
        self.account_picker.held_primary.pop(key, None)
        return run

    def _end_backup_run(self, key, reason=None):
        run = self._cancel_backup_run(key)
        if run and (not reason or run.account not in self.account_picker.opened):
            self.account_picker.selected[key] = run.primary
        if reason:
            self.scheduler.release(key, completed=False, blocked=True)
            self.notice_var.set(f'[{key}] CẦN KIỂM TRA · {reason}')
            self._log(f'[DỰ PHÒNG {key}] {reason}')
        self._update_file_status(key)

    def _finish_backup_attempt(self, key, aid):
        run = self.backup_runs[key]
        self.pause_requested.pop(aid, None)
        self._finish_job(aid, defer_dispatch=True, paused=True)
        if key in self.scheduler.finished:
            self._end_backup_run(key)
            if self.run_all_requested:
                self._dispatch()
            return
        run.phase = 'waiting'
        self._update_file_status(key)
        if time.monotonic() < run.deadline:
            self.notice_var.set(f'[{key}] Cảnh chưa xong · chờ đủ {BACKUP_WAIT_SECONDS // 60} phút trước khi xử lý dự phòng.')

    def _poll_backup_runs(self):
        now = time.monotonic()
        for key, run in list(self.backup_runs.items()):
            if now < run.deadline:
                continue
            aid = run.account
            if run.phase == 'running':
                run.phase = 'stopping'
                self.lanes[aid].send('pause_now')
                self._update_file_status(key)
                self.notice_var.set(f'[{key}] Quá {BACKUP_WAIT_SECONDS // 60} phút · đang dừng tài khoản hiện tại.')
            elif run.phase == 'waiting':
                run.phase = 'closing'
                self.mobile_closing_accounts.add(aid)
                self.lanes[aid].send('close_account', aid)
                self._update_file_status(key)

    def _switch_backup_account(self, key, run):
        target = run.next_account()
        if target is None:
            self._end_backup_run(key, f'Cảnh #{run.scene:03d} chưa xong sau một lượt chuyển đi và quay lại.')
            return
        if (target in self.running or target in self.mobile_closing_accounts or not any(
                a['id']==target and a.get('enabled',True) for a in self.config_data['accounts'])):
            self._end_backup_run(key, 'Tài khoản tiếp theo không sẵn sàng.')
            return
        try:
            journal = journal_for(self.scheduler.items[key])
            if not rearm_unfinished_for_manual_resume(journal):
                self.scheduler.release(key, completed=True)
                self._end_backup_run(key)
                return
            self.scheduler.resume(key)
            self.account_picker.selected[key] = target
            self.account_hazard.discard(target)
            self.scheduler.claimed[key] = target
            run.account = target
            run.switches += 1
            run.phase = 'running'
            run.deadline = time.monotonic() + BACKUP_WAIT_SECONDS
            self._start_job(key, target)
            self._log(f'[DỰ PHÒNG {key}] Chuyển cảnh #{run.scene:03d} từ Chrome cũ sang {target}.')
        except Exception as exc:
            self._end_backup_run(key, f'Không thể chuyển tài khoản: {exc}')

    def _pause_from_mobile(self, key):
        run = self._cancel_backup_run(key)
        aid = self.scheduler.account_for(key) or (run.account if run else self.account_picker.selected.get(key))
        self.waiting_reset_tabs.discard(key)
        self.reset_restart_tabs.discard(key)
        if key not in self.scheduler.finished:
            self.paused_tabs.add(key)
            if key not in self.scheduler.claimed:
                self.scheduler.release(key, completed=False, blocked=True)
        if aid in self.mobile_closing_accounts:
            self.notice_var.set(f'[{key}] Đang tạm dừng và đóng Chrome Muse.')
        elif aid in self.lanes:
            self.mobile_closing_accounts.add(aid)
            if self.running.get(aid) == key:
                self.reset_pending.pop(aid, None)
                self.pause_requested[aid] = key
                self.lanes[aid].send('pause_now')
            if aid not in self.parallel_runs:
                self.lanes[aid].send('close_account', aid)
            self.notice_var.set(f'[{key}] Đang tạm dừng và đóng Chrome Muse.')
        else:
            self.account_picker.selected.pop(key, None)
            self.notice_var.set(f'[{key}] Đã tạm dừng.')
        self._refresh_tab_account_choices()

    def _finish_job(self,aid, *, defer_dispatch=False, paused=False):
        key=self.running.pop(aid,None)
        if not key or not self.scheduler:return
        if paused:
            self.followup_tabs.clear()
        item=self.scheduler.items[key]
        danger=aid in self.account_hazard
        err=self.lane_errors.pop(aid,None)
        if err:
            self.account_hazard.add(aid)
        try:
            st=status_for(item)
            completed=st['done']==st['total']
            automatic = key in self.auto_runs
            self.auto_runs.discard(key)
            self.auto_slots.pop(key, None)
            if automatic and not completed and not paused:
                blocked = self.manual_stop or key in self.auto_blocked
                self.scheduler.release(key, completed=False, blocked=blocked)
            # Chain mode must stop on a missing link, NEVER skip a failed clip.
            elif paused and not completed:
                self.scheduler.release(key,completed=False,blocked=True)
                self._log(f'[PAUSE TAB {key}] Ngắt tự động ngay, không đợi cảnh hiện tại. '
                          'Không xóa MP4 đã xác nhận; cảnh chưa lưu sẽ chạy lại khi TIẾP TỤC.')
            elif self._chain_enabled(key) and not completed:
                self.scheduler.release(key,completed=False,blocked=True)
                self._log(f'[TAB {key}] CHUỖI DỪNG tại {st["done"]}/{st["total"]}; cần Tiếp tục/kiểm tra, không nhảy cảnh.')
                self.diagnostics.record('ERROR','CHAIN_STOPPED','Chuỗi còn thiếu video/frame cuối',tab=key,account=aid,phase=self.account_phases.get(aid),done=st['done'],total=st['total'])
                if err: self.account_hazard.add(aid)
            elif danger or err or self.manual_stop:
                self.scheduler.release(key,completed=False,blocked=True)
                self._log(f'[TAB {key}] Giữ nguyên tiến độ; chưa chuyển Chrome sang TXT khác.')
            elif not completed:
                self.scheduler.release(key,completed=False,blocked=True)
                self._log(f'[TAB {key}] CẦN KIỂM TRA · còn {st["total"]-st["done"]} cảnh chưa có MP4 hợp lệ.')
            else:
                journal=journal_for(item)
                summary=write_batch_result(journal,sum(s.get('attempts',0)>1 for s in journal.status))
                self.scheduler.release(key,completed=True)
                self._log(f'[TAB {key}] Xong: {summary["done"]}/{summary["total"]}, lỗi cuối: {summary["failed"]}.')
        except Exception as exc:
            self.scheduler.release(key,completed=False,blocked=True)
            self.diagnostics.exception('VERIFY_STATE_FAILED',exc,tab=key,account=aid)
            self._log(f'[TAB {key}] Không thể xác minh trạng thái: {exc}')
        if aid in self.account_picker.opened:
            self.account_status[aid]='Đã mở · tạm dừng' if paused else 'Sẵn sàng'
        else:
            self.account_hazard.discard(aid)
        self._update_file_status(key,render=self._selected_file()==key)
        if not defer_dispatch:
            if self.waiting_reset_tabs and not self.manual_stop:
                self._try_pending_resets()
            if self.run_all_requested and not self.manual_stop:
                self._dispatch()

    def _start_mobile(self):
        if self.mobile is not None:
            return
        try:
            self.mobile = MobileControl(self.data_root)
            url = self.mobile.url()
        except OSError as exc:
            if self.mobile is not None:
                self.mobile.close()
                self.mobile = None
            self.notice_var.set(f'Không bật được máy chủ điện thoại: {exc}')
            self.mobile_button.configure(text='Lỗi máy chủ điện thoại')
            return
        self.mobile_button.configure(text='Máy chủ điện thoại: đang chạy')
        self.mobile_url = url
        self.mobile_copy_button.configure(state='normal')

    def _toggle_mobile(self):
        # Starting and stopping are automatic now; retain a safe copy action.
        self._copy_mobile_link()

    def _copy_mobile_link(self):
        if self.mobile_url is None:
            return
        self.clipboard_clear()
        self.clipboard_append(self.mobile_url)
        self.notice_var.set('Đã sao chép liên kết ghép nối điện thoại.')

    def _mobile_prompt_accounts(self, key):
        picker = self.account_picker
        assigned = {picker.selected.get(key), picker.backups.get(key), *picker.parallel.get(key, ())}
        assigned.update(aid for aid, tab in self.running.items() if tab == key)
        return [dict(id=aid, label=account['label'])
                for account in self.config_data['accounts']
                if (aid := account['id']) in assigned and aid in picker.opened
                and aid in self.lanes and self.running.get(aid, key) == key
                and aid not in self.mobile_closing_accounts]

    def _poll_mobile(self):
        remote = self.mobile
        if remote is None:
            return
        for _ in range(4):
            try:
                command = remote.commands.get_nowait()
            except queue.Empty:
                break
            action = command['action']
            key = command.get('tab')
            if action == 'stop':
                self._stop_all()
            elif action == 'open_all_chrome':
                self._open_all_chrome()
            elif action == 'send_text':
                request_id = command['request_id']
                aid = command.get('account')
                error = None
                if not self.scheduler or key not in self.scheduler.items or key not in self.tab_frames:
                    error = 'Hãy quét thư mục TXT trên PC trước khi gửi prompt.'
                elif not any(account['id'] == aid for account in self._mobile_prompt_accounts(key)):
                    error = 'Tài khoản đã đổi hoặc Chrome đã đóng. Hãy mở lại hộp gửi prompt.'
                if error:
                    remote.command_results[request_id] = {'ok': False, 'message': error}
                else:
                    self.lanes[aid].send('mobile_send_text', {
                        'id': aid, 'tab': key, 'request_id': request_id,
                        'text': command['text']})
            elif self.scheduler and key in self.scheduler.items and key in self.tab_frames:
                if action == 'pause':
                    self._pause_from_mobile(key)
                elif action == 'select_tab':
                    self.file_notebook.select(self.tab_frames[key])
                elif action == 'screenshot':
                    primary = self.account_picker.selected.get(key)
                    aid = command.get('account') or primary
                    request_id = command['request_id']
                    if aid in self.lanes and (aid == primary or self.running.get(aid) == key):
                        remote.screenshots[key] = (request_id, None)
                        self.lanes[aid].send('mobile_screenshot',
                            {'id': aid, 'tab': key, 'request_id': request_id})
                    else:
                        remote.screenshots[key] = (
                            request_id, 'Chọn tài khoản và mở Chrome trên PC trước khi chụp.')
                elif action == 'open_chrome' and key not in self.scheduler.claimed:
                    aid = self.account_picker.selected.get(key)
                    if aid not in self.running and any(
                        a['id'] == aid and a.get('enabled', True)
                        for a in self.config_data['accounts']
                    ):
                        self._open_account_chrome(aid)
                elif action == 'account':
                    try:
                        self.account_picker.choose(key, command.get('account'),
                            self.config_data['accounts'], running_keys=set(self.scheduler.claimed) | self.backup_runs.keys(),
                            running_accounts=self.running, hazardous_accounts=self.account_hazard)
                    except ValueError as exc:
                        self.notice_var.set(str(exc))
                elif action == 'backup_account':
                    self._set_backup_account(key, command.get('account'))
                    self._refresh_tab_account_choices()
                elif action in ('toggle_chain','toggle_parallel'):
                    if (key in self.scheduler.claimed or key in self.backup_runs
                            or key in self.running.values() or key in self.pause_requested.values()):
                        continue
                    if action == 'toggle_chain':
                        self.tab_chain_vars[key].set(not self._chain_enabled(key))
                        self._change_tab_mode(key)
                    elif not self._chain_enabled(key):
                        aid = command.get('account')
                        picker = self.account_picker
                        group = picker.parallel.get(key, ())
                        available = picker.available(self.config_data['accounts'],key,
                            running_accounts=self.running, include_opened=True,
                            hazardous_accounts=self.account_hazard | self.mobile_closing_accounts)
                        if aid in group:
                            picker.parallel[key] = tuple(member for member in group if member != aid)
                        elif aid != picker.selected.get(key) and any(a['id'] == aid for a in available):
                            picker.parallel[key] = (*group, aid)
                        self._refresh_tab_account_choices()
                elif action == 'run' and key not in self.scheduler.claimed and self.account_picker.selected.get(key):
                    self.file_notebook.select(self.tab_frames[key])
                    self._run_one()
                elif action == 'reset':
                    self.file_notebook.select(self.tab_frames[key])
                    self._reset_tab(key, confirm=False)
        accounts = self.config_data['accounts']
        tabs = []
        if self.scheduler:
            for key, item in self.scheduler.items.items():
                if key not in self.tab_details:
                    continue
                if key in self.running.values() and key != self._selected_file():
                    self._update_file_status(key)
                selected = self.account_picker.selected.get(key)
                backup = self.account_picker.backups.get(key)
                paired = self.backup_runs.get(key)
                choices = self.account_picker.available(accounts, key,
                    running_accounts=self.running, hazardous_accounts=self.account_hazard)
                backup_choices = [a for a in choices if a['id'] != selected or a['id'] == backup]
                if backup and all(a['id'] != backup for a in backup_choices):
                    backup_choices.extend(a for a in accounts if a['id'] == backup and a.get('enabled',True))
                if selected and all(a['id'] != selected for a in choices):
                    choices.extend(a for a in accounts if a['id'] == selected)
                tabs.append(dict(key=key, name=item.name, selected=selected,
                    prompt_accounts=self._mobile_prompt_accounts(key),
                    chain=self._chain_enabled(key),
                    parallel=list(self.account_picker.parallel.get(key, ())),
                    parallel_choices=[dict(id=a['id'],label=a['label']) for a in
                        self.account_picker.available(accounts,key,running_accounts=self.running,
                            include_opened=True,hazardous_accounts=self.account_hazard | self.mobile_closing_accounts)
                        if a['id'] != selected],
                    active_accounts=[dict(id=a['id'],label=a['label'],
                        state=self.account_status.get(a['id'],'Đang chuẩn bị'))
                        for a in accounts if self.running.get(a['id']) == key],
                    active=key == self._selected_file(),
                    running=key in self.scheduler.claimed or paired is not None, paused=key in self.paused_tabs,
                    backup=backup, backup_accounts=[dict(id=a['id'], label=a['label']) for a in backup_choices],
                    state=self.tab_status[key].cget('text'),
                    phase=self.account_phases.get(selected, '') if self.running.get(selected) == key else '',
                    details=' · '.join((f'Tổng {self.tab_stats[key][0].cget("text")}',
                        f'Đã lưu {self.tab_stats[key][1].cget("text")}',
                        f'Đang chạy {self.tab_stats[key][2].cget("text")}',
                        f'Chờ {self.tab_stats[key][3].cget("text")}',
                        f'Lỗi {self.tab_stats[key][4].cget("text")}',
                        self.tab_details[key].cget('text'))).strip(' ·'),
                    accounts=[dict(id=a['id'], label=a['label']) for a in choices]))
        account_overview = [dict(label=a['label'],state=self.account_status.get(a['id'],'Chưa mở'))
                            for a in accounts]
        remote.snapshot = json.dumps(dict(tabs=tabs, accounts=account_overview, running=bool(self.running),
            notice=self.notice_var.get()), ensure_ascii=False).encode('utf-8')

    def _exit(self):
        if self.running and not messagebox.askyesno('Đóng ứng dụng','Có Chrome đang tạo video. Dừng và đóng ứng dụng?\nẢnh và dữ liệu đã lưu được giữ nguyên.',default='no'):
            return
        self.manual_stop=True
        if self.mobile is not None:
            self.mobile.close()
        self.diagnostics.record('INFO','APP_CLOSE','Đóng ứng dụng')
        for lane in set(self.lanes.values()) | set(self.manual_reopen_lanes.values()):
            lane.send('stop');lane.send('quit')
        self.destroy()


if __name__=='__main__':
    try:
        _enable_system_dpi()
        VideoParallelApp().mainloop()
    except Exception as exc:
        # A startup error must be preserved even if Tk cannot show a dialog.
        try:
            DiagnosticLog(app_data_root()).exception('FATAL_APP_ERROR', exc)
        except Exception:
            pass
        raise
