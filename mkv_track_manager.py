"""MKV Track Manager 1.6 — Windows GUI, with optional tkinterdnd2 drag and drop."""
import json
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
import soft_theme
from tkinter import ttk, filedialog, messagebox, font as tkfont
import math
import traceback
import time
import shutil
import faulthandler
from datetime import datetime
from helpers import collect_paths, language_selection, match_tracks, apply_edit, effective_props
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    Root = TkinterDnD.Tk
except ImportError:
    Root = tk.Tk
    DND_FILES = None
from engine import (identify, stamp, process, find_executable, find_propedit, Cancelled,
                    analyze_many, clean_edits, valid_language)

TYPES = {'video': '映像', 'audio': '音声', 'subtitles': '字幕', 'buttons': 'ボタン'}
WORKER_CHOICES = ('1', '2', '3', '4')
FLAG_CHOICES = ('変更しない', 'オン', 'オフ')
SCOPES = (('this', 'このファイルの選択トラックだけ'),
          ('position', '選択行の同じ種類・同じ番号のトラック'),
          ('language', '選択行の同じ種類・同じ言語のトラック'),
          ('all', '選択行の同じ種類の全トラック'))
CONFIG = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'MKVTrackManager' / 'settings.json'


class App(Root):
    def __init__(self):
        self.dnd_error = ''
        try:
            super().__init__()
        except RuntimeError as e:
            # TkinterDnD creates the Tk root before loading its extension.
            if not hasattr(self, 'tk'):
                raise
            self.dnd_error = str(e)
        # Theme once, right after the Tk root exists and before any widget is created.
        soft_theme.apply(self)
        self.title('MKV トラック管理 v1.6 — 再エンコードなし')
        self.geometry(f'{min(1160, self.winfo_screenwidth()-40)}x{min(900, self.winfo_screenheight()-90)}')
        # Tall enough that both folds can be open with nothing cut off (log shrinks to 2 lines).
        self.minsize(960, min(790, self.winfo_screenheight() - 90))
        self.busy = False
        self.started_at = None
        self.elapsed_seconds = 0.0
        self.drop_folder_display = None
        self.drop_folders = []
        self.rows = {}
        self.log_window = None
        self.log_view = None
        self.session_log = CONFIG.parent / 'logs' / (datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.log')
        self.fault_log = self.session_log.with_name(self.session_log.stem + '_errors.log')
        self._fault_handle = None
        try:
            self.fault_log.parent.mkdir(parents=True, exist_ok=True)
            self._fault_handle = self.fault_log.open('a', encoding='utf-8')
            faulthandler.enable(file=self._fault_handle)
        except (OSError, RuntimeError):
            pass
        threading.excepthook = lambda args: self.write_fault(args.exc_type, args.exc_value, args.exc_traceback)
        self.events = queue.Queue(maxsize=256)
        self.cancel = threading.Event()
        self.controls = []
        self.exe = tk.StringVar(value=find_executable())
        self.folder = tk.StringVar()
        self.recursive = tk.BooleanVar(value=True)
        self.backup = tk.BooleanVar(value=False)
        self.language = tk.StringVar(value='ja')
        self.elapsed = tk.StringVar(value='経過時間 00:00:00')
        self.status = tk.StringVar(value='フォルダを選択して「読み込み」を押してください。')
        self.workers = tk.StringVar(value='3')
        self.use_propedit = tk.BooleanVar(value=True)
        self.edit_name_on = tk.BooleanVar(value=False)
        self.edit_name = tk.StringVar()
        self.edit_lang_on = tk.BooleanVar(value=False)
        self.edit_lang = tk.StringVar()
        self.edit_default = tk.StringVar(value=FLAG_CHOICES[0])
        self.edit_forced = tk.StringVar(value=FLAG_CHOICES[0])
        self.edit_exclusive = tk.BooleanVar(value=True)
        self.edit_scope = tk.StringVar(value=SCOPES[0][1])
        try:
            cfg = json.loads(CONFIG.read_text(encoding='utf-8'))
            if Path(cfg.get('exe', '')).is_file():
                self.exe.set(cfg['exe'])
            self.folder.set(cfg.get('folder', ''))
            if str(cfg.get('workers', '')) in WORKER_CHOICES:
                self.workers.set(str(cfg['workers']))
            self.use_propedit.set(bool(cfg.get('use_propedit', True)))
        except (OSError, ValueError):
            pass
        self.build()
        self.setup_drop()
        self.after(100, self.poll)
        self.protocol('WM_DELETE_WINDOW', self.close)

    def button(self, frame, text, command):
        b = ttk.Button(frame, text=text, command=command)
        b.pack(side='left', padx=3, pady=3)
        self.controls.append(b)
        return b

    def build(self):
        # The footer (run button, status, log) is packed first so that it keeps its
        # space even when both folds are open in a small window; the body shrinks instead.
        footer = self.footer = ttk.Frame(self, padding=(14, 4, 14, 0))
        footer.pack(side='bottom', fill='x')
        body = self.body = ttk.Frame(self, padding=(14, 14, 14, 0))
        body.pack(side='top', fill='both', expand=True)
        head = soft_theme.header(body, 'MKV トラック管理', '不要な字幕・音声・映像を、画質を変えずに MKV から取り除きます。')
        head.configure(padding=(10, 0))
        head.pack(fill='x')
        top = ttk.Frame(body, padding=(10, 10, 10, 6))
        top.pack(fill='x')
        def path_row(parent, label, var, cmd):
            line = ttk.Frame(parent)
            line.pack(fill='x')
            ttk.Label(line, text=label).pack(side='left')
            entry = ttk.Entry(line, textvariable=var)
            entry.pack(side='left', fill='x', expand=True, padx=8)
            self.controls.append(entry)
            self.button(line, '参照…', cmd)
            return line
        line = path_row(top, 'フォルダ', self.folder, self.choose_folder)
        self.button(line, '読み込む', self.scan)
        self.button(line, 'ファイルを追加…', self.choose_files)
        line = ttk.Frame(top)
        line.pack(fill='x')
        c = ttk.Checkbutton(line, text='サブフォルダも含める', variable=self.recursive)
        c.pack(side='left')
        self.controls.append(c)
        ttk.Label(line, text='フォルダや MKV は、ここへドロップしても読み込めます。', style='Muted.TLabel').pack(side='left', padx=14)
        self.files = self.tree(body, [('target', '対象', 45), ('file', 'ファイル名', 410),
                               ('tracks', '映像 / 音声 / 字幕', 150), ('plan', '削除予定', 130), ('state', '状態', 250)], 1)
        self.files.bind('<<TreeviewSelect>>', lambda e: self.show_tracks())
        self.files.bind('<Button-1>', self.file_click)
        self.files.bind('<space>', self.file_space)
        self.files.bind('<Button-3>', self.file_menu)
        self.files.bind('<Double-1>', self.file_error)
        self.bind('<Control-a>', self.select_all_files)
        self.bind('<Control-A>', self.select_all_files)
        line = ttk.Frame(body, padding=(10, 5))
        line.pack(fill='x')
        self.button(line, 'すべて選択', self.select_all_files)
        ttk.Label(line, text='選択したファイルの', style='Muted.TLabel').pack(side='left', padx=(12, 2))
        self.button(line, '字幕をすべて削除', lambda: self.preset('subtitles'))
        self.button(line, '日本語以外の音声を削除', lambda: self.preset('japanese_audio'))
        ttk.Label(line, text='この言語だけ残す', style='Muted.TLabel').pack(side='left', padx=(16, 6))
        entry = ttk.Entry(line, textvariable=self.language, width=5)
        entry.pack(side='left')
        self.controls.append(entry)
        self.button(line, '音声', lambda: self.preset('language'))
        self.button(line, '字幕', lambda: self.preset('subtitle_language'))
        self.button(line, '元に戻す', lambda: self.preset('reset')).configure(style='Quiet.TButton')
        self.detail = ttk.Label(body, text='ファイルを1つ選ぶとトラックを表示します。', padding=(12, 6))
        self.detail.pack(fill='x')
        self.tracks = self.tree(body, [('keep', '残す', 50), ('id', 'ID', 45), ('type', '種類', 70),
                                ('codec', '形式', 210), ('lang', '言語', 80), ('name', 'トラック名', 250),
                                ('default', '既定', 50), ('forced', '強制', 50)], 1)
        self.tracks.bind('<Button-1>', self.track_click)
        self.tracks.bind('<space>', self.track_space)
        self.tracks.bind('<<TreeviewSelect>>', lambda e: self.fill_editor())
        ttk.Label(body, text='「残す」の ✓ を外したトラックを削除します。チャプターと添付ファイルは残ります。＊は変更予定の印です。', style='Muted.TLabel', padding=(12, 5)).pack(fill='x')
        fold = self.fold_edit = soft_theme.Fold(body, 'トラック名・言語・既定の設定を変更')
        fold.pack(fill='x')
        edit = fold.body
        line = ttk.Frame(edit)
        line.pack(fill='x')
        for text, on, var, width in (('名前', self.edit_name_on, self.edit_name, 18), ('言語', self.edit_lang_on, self.edit_lang, 8)):
            c = ttk.Checkbutton(line, text=text, variable=on)
            c.pack(side='left')
            self.controls.append(c)
            e = ttk.Entry(line, textvariable=var, width=width)
            e.pack(side='left', padx=(0, 8))
            self.controls.append(e)
        for text, var in (('既定', self.edit_default), ('強制', self.edit_forced)):
            ttk.Label(line, text=text).pack(side='left')
            c = ttk.Combobox(line, textvariable=var, values=FLAG_CHOICES, width=9, state='readonly')
            c.pack(side='left', padx=(2, 8))
            self.controls.append(c)
        c = ttk.Checkbutton(line, text='既定にしたら、同じ種類のほかのトラックは外す', variable=self.edit_exclusive)
        c.pack(side='left')
        self.controls.append(c)
        line = ttk.Frame(edit)
        line.pack(fill='x')
        ttk.Label(line, text='適用先').pack(side='left')
        c = ttk.Combobox(line, textvariable=self.edit_scope, values=[x[1] for x in SCOPES], width=34, state='readonly')
        c.pack(side='left', padx=4)
        self.controls.append(c)
        self.button(line, '変更予定に加える', self.apply_track_edit)
        self.button(line, '選択したトラックの変更を取り消す', self.clear_track_edits)
        fold = self.fold_settings = soft_theme.Fold(body, '詳細設定')
        fold.pack(fill='x')
        path_row(fold.body, 'mkvmerge', self.exe, self.choose_exe)
        line = ttk.Frame(fold.body)
        line.pack(fill='x', pady=(4, 0))
        ttk.Label(line, text='同時に読み込む数').pack(side='left')
        c = ttk.Combobox(line, textvariable=self.workers, values=WORKER_CHOICES, width=3, state='readonly')
        c.pack(side='left', padx=(6, 18))
        self.controls.append(c)
        c = ttk.Checkbutton(line, text='トラック名などの変更だけなら、mkvpropedit で直接書き換える（高速）', variable=self.use_propedit)
        c.pack(side='left')
        self.controls.append(c)
        bottom = ttk.Frame(footer, padding=(10, 4))
        bottom.pack(fill='x')
        c = ttk.Checkbutton(bottom, text='元のファイルを .bak として残す', variable=self.backup)
        c.pack(side='left')
        self.controls.append(c)
        run = ttk.Button(bottom, text='内容を確認して実行', style='Accent.TButton', command=self.start)
        run.pack(side='right')
        self.controls.append(run)
        self.stop = ttk.Button(bottom, text='中止', command=self.cancel.set, state='disabled')
        self.stop.pack(side='right', padx=8)
        self.progress = ttk.Progressbar(bottom, mode='indeterminate')
        self.progress.pack(side='left', fill='x', expand=True, padx=16)
        info = ttk.Frame(footer, padding=(10, 2))
        info.pack(fill='x')
        ttk.Label(info, textvariable=self.status).pack(side='left')
        soft_theme.menu(info, 'ログ', [('別ウィンドウで開く', self.open_log), ('コピー', self.copy_log),
                                      ('保存…', self.save_log), ('ログフォルダを開く', self.open_log_folder)]).pack(side='right')
        ttk.Label(info, textvariable=self.elapsed, style='Muted.TLabel').pack(side='right', padx=12)
        self.log = self.log_text(footer, height=5, state='disabled')
        self.log.master.pack(fill='both', expand=False, padx=10, pady=(3, 10))

        self.layout_body()
        # In a short window with both folds open, give the log fewer lines rather than
        # cutting off the bottom of the body. Folds change size without resizing the window.
        self._fit_pending = False
        for widget in (self, self.fold_edit, self.fold_settings):
            widget.bind('<Configure>', self.schedule_fit_log, add='+')

    LOG_LINES = (2, 5)
    LIST_RESERVE = 120

    def schedule_fit_log(self, event=None):
        # The toplevel binding also receives every child's <Configure>; only react to
        # the window itself and the two folds.
        if event is not None and event.widget not in (self, self.fold_edit, self.fold_settings):
            return
        if not self._fit_pending:
            self._fit_pending = True
            self.after_idle(self.fit_log)

    def fit_log(self):
        """Choose the log height from requested sizes only (not from current heights,
        which lag one layout pass behind and made the log oscillate)."""
        self._fit_pending = False
        try:
            line = tkfont.Font(root=self, font=self.log.cget('font')).metrics('linespace')
            lines = int(self.log.cget('height'))
            log_req = self.log.master.winfo_reqheight()
            overhead = log_req - lines * line
            others = self.footer.winfo_reqheight() - log_req + self.body.winfo_reqheight()
            free = self.winfo_height() - others - overhead - self.LIST_RESERVE
        except (tk.TclError, ValueError):
            return
        low, high = self.LOG_LINES
        target = max(low, min(high, free // line))
        if target != lines:
            self.log.configure(height=target)

    def layout_body(self):
        self.body.columnconfigure(0, weight=1)
        children = list(self.body.pack_slaves())
        for child in children:
            child.pack_forget()
        for i, child in enumerate(children):
            child.grid(row=i, column=0, sticky='nsew')
            weight = 3 if child is self.files.master else 2 if child is self.tracks.master else 0
            self.body.rowconfigure(i, weight=weight, minsize=50 if weight else 0)

    @staticmethod
    def log_text(parent, **kw):
        """Text with a themed ttk scrollbar (ScrolledText uses an unthemed tk.Scrollbar)."""
        frame = ttk.Frame(parent)
        text = tk.Text(frame, wrap='word', **kw)
        scroll = ttk.Scrollbar(frame, orient='vertical', command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        text.pack(side='left', fill='both', expand=True)
        return text

    def tree(self, parent, cols, height):
        frame = ttk.Frame(parent, padding=(10, 0))
        frame.pack(fill='both', expand=True)
        t = ttk.Treeview(frame, columns=[x[0] for x in cols], show='headings', height=height)
        for key, title, width in cols:
            t.heading(key, text=title, anchor='w')
            t.column(key, width=width, minwidth=40, stretch=key in ('file', 'name', 'state', 'codec'))
        scroll = ttk.Scrollbar(frame, orient='vertical', command=t.yview)
        t.configure(yscrollcommand=scroll.set)
        t.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        return t

    def choose_exe(self):
        p = filedialog.askopenfilename(title='MKVToolNix の mkvmerge.exe', filetypes=[('mkvmerge', 'mkvmerge.exe'), ('すべて', '*')])
        if p:
            self.exe.set(p)

    def choose_folder(self):
        p = filedialog.askdirectory()
        if p:
            self.folder.set(p)

    def append_log_view(self, widget, text):
        widget.configure(state='normal')
        widget.insert('end', text[-100000:] + '\n')
        # Both log windows have the same bound; the disk log keeps all messages.
        lines = int(widget.index('end-1c').split('.')[0])
        if lines > 2000:
            widget.delete('1.0', f'{lines - 2000 + 1}.0')
        chars = int(widget.count('1.0', 'end-1c', 'chars')[0])
        if chars > 500000:
            widget.delete('1.0', f'1.0 + {chars - 500000} chars')
        widget.see('end')
        widget.configure(state='disabled')

    def add_log(self, text):
        text = f'[{datetime.now():%H:%M:%S} / 経過 {self.elapsed_text()}] {text}'
        try:
            self.session_log.parent.mkdir(parents=True, exist_ok=True)
            with self.session_log.open('a', encoding='utf-8') as f:
                f.write(text + '\n')
        except OSError:
            pass
        self.append_log_view(self.log, text)
        if self.log_view is not None and self.log_view.winfo_exists():
            self.append_log_view(self.log_view, text)

    def write_fault(self, exc_type, exc_value, exc_tb):
        # May run on a worker thread: never touch Tk here.
        try:
            with self.fault_log.open('a', encoding='utf-8') as f:
                f.write(f'\n[{datetime.now().isoformat()}] v1.6\n')
                traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
        except OSError:
            pass

    def report_callback_exception(self, exc_type, exc_value, exc_tb):
        self.write_fault(exc_type, exc_value, exc_tb)
        self.cancel.set()
        try:
            self.status.set('画面更新エラー：処理を中止しています。ログフォルダの _errors.log を確認してください。')
        except tk.TclError:
            pass

    def set_busy(self, yes):
        self.busy = yes
        for c in self.controls:
            c.configure(state='disabled' if yes else 'normal')
        self.stop.configure(state='normal' if yes else 'disabled')
        if yes:
            self.started_at = time.monotonic()
            self.elapsed_seconds = 0.0
            self.update_elapsed()
            self.cancel.clear()
            self.progress.start(12)
        else:
            if self.started_at is not None:
                self.elapsed_seconds = time.monotonic() - self.started_at
            self.started_at = None
            self.update_elapsed()
            self.progress.stop()

    def elapsed_text(self):
        seconds = time.monotonic() - self.started_at if self.started_at is not None else self.elapsed_seconds
        seconds = max(0, int(seconds))
        return f'{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}'

    def update_elapsed(self):
        self.elapsed.set('経過時間 ' + self.elapsed_text())

    def scan(self):
        if self.drop_folder_display and self.folder.get() == self.drop_folder_display:
            self.load_paths(self.drop_folders, append=False)
            return
        root = Path(self.folder.get()).expanduser()
        if not root.is_dir():
            messagebox.showerror('設定', '対象フォルダを指定してください。')
            return
        self.load_paths([root], append=False)

    def choose_files(self):
        paths = filedialog.askopenfilenames(filetypes=[('MKV', '*.mkv'), ('すべて', '*')])
        if paths:
            self.load_paths(paths, append=True)

    def setup_drop(self):
        if DND_FILES is None or self.dnd_error:
            self.add_log('ドラッグ＆ドロップを利用できません。start.batで起動して依存ライブラリを導入してください。' + self.dnd_error)
            return
        label = self.detail
        label.configure(text='フォルダ／MKVのドロップで一覧を入れ替えます。1ファイル選択でトラックを表示。')
        for widget in (self, label, self.files, self.tracks):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind('<<Drop>>', self.on_drop)

    def on_drop(self, event):
        if self.busy:
            self.status.set('処理中は読み込めません。終了後にドロップしてください。')
            return 'none'
        paths = [Path(p).expanduser() for p in self.tk.splitlist(event.data)]
        paths = [p.resolve() for p in paths if not p.is_symlink() and
                 (p.is_dir() or (p.is_file() and p.suffix.lower() == '.mkv'))]
        if not paths:
            self.add_log('ドロップした項目にフォルダ／MKVがありません。一覧は変更していません。')
            return 'none'
        if self.load_paths(paths, append=False, confirm_replace=False):
            folders = list(dict.fromkeys(str(p if p.is_dir() else p.parent) for p in paths))
            self.drop_folders = folders
            self.drop_folder_display = ' | '.join(folders)
            self.folder.set(self.drop_folder_display)
            return 'copy'
        return 'none'

    def load_paths(self, sources, append=True, confirm_replace=True):
        if self.busy:
            return
        if not self.exe.get().strip():
            messagebox.showerror('設定', 'mkvmerge.exeを指定してください。')
            return
        if not append and confirm_replace and self.rows and not messagebox.askyesno('再読み込み', '現在のトラック選択を破棄して再読み込みしますか？'):
            return
        if not append:
            self.rows.clear()
            self.files.delete(*self.files.get_children())
            self.tracks.delete(*self.tracks.get_children())
            self.detail.configure(text='ファイルを1つ選ぶとトラックを表示します。')
        existing = {os.path.normcase(str(r['path'].resolve())) for r in self.rows.values()}
        self.set_busy(True)
        self.add_log(f'読み込み開始：指定 {len(sources)}項目。ファイルを検索しています。')
        exe, recursive = self.exe.get().strip(), self.recursive.get()
        workers = self.analysis_workers()
        def worker():
            added = 0
            try:
                paths, notices = collect_paths(sources, recursive, existing, self.cancel,
                    progress=lambda count: self.events.put(('status', f'検索中：MKV {count}件検出')))
                for note in notices:
                    self.events.put(('log', note))
                if paths:
                    self.events.put(('log', f'{len(paths)}件を同時{workers}件で解析します。'))
                # Results arrive in list order; up to `workers` mkvmerge processes run at once.
                for i, p, data, before, error in analyze_many(exe, paths, workers, self.cancel):
                    self.events.put(('status', f'解析中 {i + 1}/{len(paths)}件：{p.name}'))
                    row = dict(path=p, label=str(p), data=None, keep=set(), edits={}, target=False, state='', error='')
                    if error:
                        row.update(state='解析失敗（ダブルクリックで詳細）', error=error)
                        self.events.put(('log', f'{p}: {error}'))
                    else:
                        row.update(data=data, keep={t['id'] for t in data['tracks']}, stamp=before, target=True, state='解析済み')
                    self.events.put(('row', row))
                    added += 1
            except Exception as e:
                self.events.put(('log', str(e)))
            finally:
                self.events.put(('done', f'読み込み終了：{added}件読み込み。読み込んだファイルは全トラック保持です。'))
        threading.Thread(target=worker, daemon=True).start()
        return True

    def analysis_workers(self):
        try:
            return max(1, min(4, int(self.workers.get())))
        except (TypeError, ValueError, tk.TclError):
            return 1

    @staticmethod
    def pending_edits(r):
        if not r.get('data') or not r.get('edits'):
            return {}
        try:
            return clean_edits(r['data'], r['keep'], r['edits'])
        except ValueError:
            return {}

    def refresh(self, key):
        r = self.rows[key]
        ts = r['data']['tracks'] if r['data'] else []
        counts = ' / '.join(str(sum(t['type'] == kind for t in ts)) for kind in ('video', 'audio', 'subtitles'))
        removed = [t for t in ts if t['id'] not in r['keep']]
        plan = ' '.join(f'{TYPES[k]}{sum(t["type"] == k for t in removed)}' for k in TYPES if any(t['type'] == k for t in removed))
        edited = len(self.pending_edits(r))
        plan = ' '.join(x for x in (plan, f'属性{edited}' if edited else '') if x) or 'なし'
        self.files.item(key, values=('✓' if r['target'] else '', r['label'], counts, plan, r['state']))

    def select_all_files(self, event=None):
        if event is not None:
            if event.widget.winfo_toplevel() is not self:
                return
            if event.widget.winfo_class() in ('Entry', 'TEntry', 'Text', 'TCombobox', 'Spinbox', 'TSpinbox'):
                return
        if not self.busy:
            self.files.selection_set(self.files.get_children())
            self.files.focus_set()
        return 'break'

    def single(self):
        selection = self.files.selection()
        return selection[0] if len(selection) == 1 else None

    def reference_key(self):
        """The file whose tracks are shown: the single selection, or the focused row of a multi-selection."""
        key = self.single()
        if key is not None:
            return key
        selection = self.files.selection()
        focus = self.files.focus()
        if len(selection) > 1:
            return focus if focus in selection else selection[0]
        return None

    def show_tracks(self):
        selected_track = self.tracks.selection()
        self.tracks.delete(*self.tracks.get_children())
        key = self.reference_key()
        if key is None:
            self.detail.configure(text='トラック詳細はファイルを1つ選択すると表示されます。')
            return
        r = self.rows[key]
        many = len(self.files.selection()) > 1
        self.detail.configure(text=(f'【基準ファイル・選択{len(self.files.selection())}件】 ' if many else '') + r['label'] + ' のトラック')
        if not r['data']:
            return
        edits = self.pending_edits(r)
        for t in r['data']['tracks']:
            e = effective_props(t, edits)
            mark = lambda field: '＊' if field in edits.get(t['id'], {}) else ''
            self.tracks.insert('', 'end', iid=str(t['id']), values=('✓' if t['id'] in r['keep'] else '', t['id'], TYPES.get(t['type'], t['type']),
                t.get('codec', ''), mark('language') + e['language'], mark('name') + e['name'],
                mark('default') + ('✓' if e['default'] else ''), mark('forced') + ('✓' if e['forced'] else '')))
        keep_sel = [x for x in selected_track if self.tracks.exists(x)]
        if keep_sel:
            self.tracks.selection_set(keep_sel)

    def selected_reference_track(self):
        key = self.reference_key()
        sel = self.tracks.selection()
        if key is None or not sel or not self.rows[key]['data']:
            return None, None
        tid = int(sel[0])
        track = next((t for t in self.rows[key]['data']['tracks'] if t['id'] == tid), None)
        return key, track

    def fill_editor(self):
        key, track = self.selected_reference_track()
        if track is None:
            return
        e = effective_props(track, self.pending_edits(self.rows[key]))
        self.edit_name.set(e['name'])
        self.edit_lang.set(e['language'])

    def build_change(self):
        change = {}
        if self.edit_name_on.get():
            name = self.edit_name.get()
            if '\n' in name or '\r' in name:
                raise ValueError('トラック名に改行は使えません。')
            change['name'] = name
        if self.edit_lang_on.get():
            lang = self.edit_lang.get().strip()
            if not valid_language(lang):
                raise ValueError(f'言語コードが不正です：{lang!r}\n例：ja / jpn / en / eng / ja-JP / und')
            change['language'] = lang
        for field, var in (('default', self.edit_default), ('forced', self.edit_forced)):
            if var.get() != FLAG_CHOICES[0]:
                change[field] = var.get() == FLAG_CHOICES[1]
        return change

    def apply_track_edit(self):
        if self.busy:
            return
        ref_key, ref = self.selected_reference_track()
        if ref is None:
            messagebox.showinfo('トラック選択', '下のトラック一覧で基準にするトラックを選択してください。')
            return
        try:
            change = self.build_change()
        except ValueError as e:
            messagebox.showerror('入力エラー', str(e))
            return
        if not change:
            messagebox.showinfo('変更なし', '「名前」「言語」のチェック、または既定／強制の「オン／オフ」を指定してください。')
            return
        mode = next(k for k, text in SCOPES if text == self.edit_scope.get())
        ref_tracks = self.rows[ref_key]['data']['tracks']
        keys = [ref_key] if mode == 'this' else [k for k in self.files.selection() if self.rows[k]['data']]
        changed = skipped = 0
        for key in keys:
            r = self.rows[key]
            ts = r['data']['tracks']
            matched = match_tracks(ts, ref_tracks, ref, mode)
            if not matched:
                skipped += 1
                continue
            apply_edit(ts, r.setdefault('edits', {}), [t['id'] for t in matched], change, self.edit_exclusive.get())
            changed += 1
            self.refresh(key)
        self.show_tracks()
        self.add_log(f'属性の変更予定を設定：{changed}ファイル（該当トラックなし {skipped}件）')
        if skipped:
            messagebox.showinfo('属性の編集', f'{skipped}件は該当するトラックがないため変更していません。')

    def clear_track_edits(self):
        for key in self.files.selection():
            self.rows[key]['edits'] = {}
            self.refresh(key)
        self.show_tracks()

    def file_click(self, e):
        if not self.busy and self.files.identify_column(e.x) == '#1':
            key = self.files.identify_row(e.y)
            if key and self.rows[key]['data']:
                keys = self.files.selection() if key in self.files.selection() else (key,)
                enabled = not self.rows[key]['target']
                for rowkey in keys:
                    if self.rows[rowkey]['data']:
                        self.rows[rowkey]['target'] = enabled
                        self.refresh(rowkey)
                return 'break'

    def file_space(self, e):
        if not self.busy and self.files.selection():
            keys = [k for k in self.files.selection() if self.rows[k]['data']]
            if keys:
                self.target(not all(self.rows[k]['target'] for k in keys))
        return 'break'

    def file_menu(self, e):
        if self.busy:
            return
        key = self.files.identify_row(e.y)
        if not key:
            return
        if key not in self.files.selection():
            self.files.selection_set(key)
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label='選択行をまとめてチェック', command=lambda: self.target(True))
        menu.add_command(label='選択行のチェックを外す', command=lambda: self.target(False))
        menu.add_command(label='ログを開く', command=self.open_log)
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()

    def file_error(self, e):
        key = self.files.identify_row(e.y)
        if key and self.rows[key].get('error'):
            self.open_log()

    def open_log(self):
        if self.log_window is not None and self.log_window.winfo_exists():
            self.log_window.lift()
            return
        self.log_window = win = tk.Toplevel(self)
        win.title('処理ログ — コピーして原因の確認に使用できます')
        win.geometry('920x540')
        bar = ttk.Frame(win, padding=8)
        bar.pack(fill='x')
        ttk.Button(bar, text='表示中のログをコピー', command=self.copy_log).pack(side='left', padx=4)
        ttk.Button(bar, text='保存…', command=self.save_log).pack(side='left', padx=4)
        ttk.Label(win, text='自動保存先：' + str(self.session_log), wraplength=880, padding=8).pack(fill='x')
        self.log_view = self.log_text(win)
        self.log_view.master.pack(fill='both', expand=True, padx=8, pady=8)
        self.log_view.insert('end', self.log.get('1.0', 'end-1c'))
        self.log_view.configure(state='disabled')
        self.log_view.see('end')

    def open_log_folder(self):
        try:
            self.session_log.parent.mkdir(parents=True, exist_ok=True)
            if os.name == 'nt':
                os.startfile(str(self.session_log.parent))
            else:
                messagebox.showinfo('ログフォルダ', str(self.session_log.parent))
        except OSError as e:
            messagebox.showerror('フォルダを開けません', str(e))

    def copy_log(self):
        self.clipboard_clear()
        self.clipboard_append(self.log.get('1.0', 'end-1c'))
        self.status.set('画面内の最新ログをコピーしました。全履歴は「ログを保存…」で保存できます。')

    def save_log(self):
        name = filedialog.asksaveasfilename(defaultextension='.txt', initialfile='mkv_track_manager_log.txt', filetypes=[('テキスト', '*.txt')])
        if name:
            try:
                if self.session_log.exists():
                    if Path(name).resolve() != self.session_log.resolve():
                        shutil.copyfile(self.session_log, name)
                else:
                    Path(name).write_text(self.log.get('1.0', 'end-1c'), encoding='utf-8-sig')
            except OSError as e:
                messagebox.showerror('保存失敗', str(e))

    def toggle_track(self, track):
        key = self.single()
        if self.busy or key is None or not track:
            return
        keep = self.rows[key]['keep']
        tid = int(track)
        keep.remove(tid) if tid in keep else keep.add(tid)
        self.refresh(key)
        self.show_tracks()
        self.tracks.selection_set(track)

    def track_click(self, e):
        if self.tracks.identify_column(e.x) == '#1':
            self.toggle_track(self.tracks.identify_row(e.y))

    def track_space(self, e):
        if self.tracks.selection():
            self.toggle_track(self.tracks.selection()[0])
        return 'break'

    def target(self, enabled):
        if self.busy:
            return
        for key in self.files.selection():
            if self.rows[key]['data']:
                self.rows[key]['target'] = enabled
                self.refresh(key)

    def preset(self, mode):
        selected = self.files.selection()
        if not selected:
            messagebox.showinfo('ファイル選択', '一覧から変更するファイルを選択してください。')
            return
        lang = 'ja' if mode == 'japanese_audio' else self.language.get().strip().lower()
        skipped = 0
        for key in selected:
            r = self.rows[key]
            if not r['data']:
                continue
            ts = r['data']['tracks']
            if mode == 'reset':
                r['keep'] = {t['id'] for t in ts}
                r['edits'] = {}
            elif mode == 'subtitles':
                r['keep'] -= {t['id'] for t in ts if t['type'] == 'subtitles'}
            else:
                kind = 'subtitles' if mode == 'subtitle_language' else 'audio'
                audio = [t for t in ts if t['type'] == kind]
                chosen = audio[:1] if mode == 'first_audio' else language_selection(ts, kind, lang)
                if not chosen:
                    skipped += 1
                    continue
                r['keep'] -= {t['id'] for t in audio}
                r['keep'] |= {t['id'] for t in chosen}
            self.refresh(key)
        self.show_tracks()
        if skipped:
            messagebox.showinfo('言語の指定', f'{skipped}件は該当トラックがないため変更していません。')

    def start(self):
        jobs = [(key, dict(r, keep=set(r['keep']), edits=self.pending_edits(r))) for key, r in self.rows.items()
                if r['target'] and r['data']]
        jobs = [(key, r) for key, r in jobs if r['edits'] or r['keep'] != {t['id'] for t in r['data']['tracks']}]
        if not jobs:
            messagebox.showinfo('変更なし', '処理対象に削除予定のトラック・属性の変更がありません。')
            return
        if any(not r['keep'] for _, r in jobs):
            messagebox.showerror('選択エラー', '全トラック削除はできません。各ファイルで少なくとも1つ残してください。')
            return
        backup, exe = self.backup.get(), self.exe.get().strip()
        propedit = find_propedit(exe) if self.use_propedit.get() else ''
        header_only = [r for _, r in jobs if r['keep'] == {t['id'] for t in r['data']['tracks']}]
        dialog = tk.Toplevel(self)
        dialog.title('上書き内容の確認')
        dialog.geometry('820x470')
        dialog.transient(self)
        ttk.Label(dialog, text=f'{len(jobs)}ファイルを同じパスに上書きします。再エンコードなし。\n' +
                  ('元ファイルは .mkv.bak として残します。' if backup else 'バックアップなし：削除したトラックはこのツールでは戻せません。') +
                  (f'\n属性だけを変更する{len(header_only)}件はmkvpropeditでヘッダを直接書き換えます（再多重化なし・元ファイルを直接編集）。'
                   if propedit and header_only else
                   '\n属性だけの変更もmkvmergeで再多重化します（mkvpropeditを使わない設定／見つかりません）。' if header_only else ''),
                  padding=12, wraplength=790).pack(fill='x')
        # Buttons are packed first (at the bottom) so a long list can never push them out.
        buttons = ttk.Frame(dialog, padding=10)
        buttons.pack(side='bottom')
        box = tk.Text(dialog, wrap='word', height=10)
        box.pack(fill='both', expand=True, padx=12)
        for _, r in jobs:
            deleted = [f'{TYPES.get(t["type"], t["type"])} ID {t["id"]} ({t.get("properties", {}).get("language_ietf") or t.get("properties", {}).get("language", "und")})'
                       for t in r['data']['tracks'] if t['id'] not in r['keep']]
            box.insert('end', r['label'] + '\n')
            if deleted:
                box.insert('end', '  削除：' + ', '.join(deleted) + '\n')
            for t in r['data']['tracks']:
                e = r['edits'].get(t['id'])
                if e:
                    parts = []
                    if 'name' in e:
                        parts.append(f'名前→{e["name"]!r}' if e['name'] else '名前→（なし）')
                    if 'language' in e:
                        parts.append(f'言語→{e["language"]}')
                    for field, label in (('default', '既定'), ('forced', '強制')):
                        if field in e:
                            parts.append(f'{label}→{"オン" if e[field] else "オフ"}')
                    box.insert('end', f'  変更：{TYPES.get(t["type"], t["type"])} ID {t["id"]} ' + ' / '.join(parts) + '\n')
            box.insert('end', '\n')
        box.configure(state='disabled')
        def execute():
            dialog.destroy()
            self.set_busy(True)
            self.add_log(f'処理開始：0/{len(jobs)}件完了')
            def worker():
                success = errors = 0
                try:
                    for n, (key, r) in enumerate(jobs):
                        if self.cancel.is_set():
                            break
                        self.events.put(('state', (key, '処理中')))
                        self.events.put(('status', f'処理中 {n + 1}/{len(jobs)}件：{r["path"].name}'))
                        try:
                            state, data = process(exe, r['path'], r['data'], r['keep'], r['stamp'], backup, self.cancel,
                                                  edits=r['edits'], propedit=propedit)
                            success += 1
                            self.events.put(('result', (key, state, data, stamp(r['path']))))
                            self.events.put(('log', f'完了 {n + 1}/{len(jobs)}件：{r["path"].name}'))
                        except Cancelled:
                            self.events.put(('state', (key, '中止・元ファイル保持')))
                            break
                        except Exception as e:
                            errors += 1
                            self.events.put(('state', (key, '失敗・ログを確認')))
                            self.events.put(('error', (key, str(e))))
                            self.events.put(('log', f'失敗 {n + 1}/{len(jobs)}件：{r["label"]}: {e}'))
                finally:
                    self.events.put(('done', f'{"中止" if self.cancel.is_set() else "処理終了"}：完了 {success}件 / 失敗 {errors}件 / 未処理 {len(jobs) - success - errors}件'))
            threading.Thread(target=worker, daemon=True).start()
        ttk.Button(buttons, text='上書きを実行', style='Accent.TButton', command=execute).pack(side='left', padx=8)
        ttk.Button(buttons, text='戻る', command=dialog.destroy).pack(side='left', padx=8)
        dialog.grab_set()

    def poll(self):
        self.update_elapsed()
        deadline = time.monotonic() + 0.015
        try:
            for _ in range(64):
                if time.monotonic() >= deadline:
                    break
                kind, value = self.events.get_nowait()
                if kind == 'row':
                    key = str(len(self.rows))
                    self.rows[key] = value
                    self.files.insert('', 'end', iid=key)
                    self.refresh(key)
                elif kind == 'status':
                    self.status.set(value)
                    self.add_log(value)
                elif kind == 'log':
                    self.add_log(value)
                elif kind == 'error':
                    key, error = value
                    self.rows[key]['error'] = error
                    self.rows[key]['state'] = '失敗（ダブルクリックでログ）'
                    self.refresh(key)
                elif kind == 'state':
                    key, state = value
                    self.rows[key]['state'] = state
                    self.refresh(key)
                elif kind == 'result':
                    key, state, data, current = value
                    r = self.rows[key]
                    if data:
                        r.update(data=data, keep={t['id'] for t in data['tracks']}, edits={}, stamp=current)
                    r['state'] = state
                    r['error'] = ''
                    self.refresh(key)
                    self.show_tracks()
                elif kind == 'done':
                    self.set_busy(False)
                    self.status.set(value)
                    self.add_log(value)
                    if any(r.get('error') for r in self.rows.values()):
                        self.open_log()
        except queue.Empty:
            pass
        except Exception as e:
            self.report_callback_exception(type(e), e, e.__traceback__)
        finally:
            self.after(50, self.poll)

    def close(self):
        if self.busy:
            messagebox.showinfo('処理中', '「中止」を押し、処理終了後に閉じてください。')
            return
        try:
            CONFIG.parent.mkdir(parents=True, exist_ok=True)
            CONFIG.write_text(json.dumps({'exe': self.exe.get(), 'folder': self.folder.get(),
                                          'workers': self.workers.get(), 'use_propedit': self.use_propedit.get()},
                                         ensure_ascii=False), encoding='utf-8')
        except OSError:
            pass
        if self._fault_handle is not None:
            faulthandler.disable()
            self._fault_handle.close()
        self.destroy()


if __name__ == '__main__':
    try:
        App().mainloop()
    except Exception:
        error = traceback.format_exc()
        print(error)
        try:
            messagebox.showerror('起動エラー', error)
        except Exception:
            pass
