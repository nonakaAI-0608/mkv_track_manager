"""GUI design (soft_theme) checks with a real Tk window. Settings/logs go to a temp folder."""
import copy
import faulthandler
from pathlib import Path
import threading
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch
import mkv_track_manager as M
import soft_theme
import test_v15


def walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from walk(child)


def find_button(app, text):
    found = [w for w in walk(app) if w.winfo_class() in ('TButton', 'TMenubutton') and str(w.cget('text')) == text]
    if len(found) != 1:
        raise AssertionError(f'{text!r}: {len(found)} buttons')
    return found[0]


HANDLERS = ('scan', 'choose_files', 'choose_folder', 'choose_exe', 'select_all_files', 'preset', 'start',
            'apply_track_edit', 'clear_track_edits', 'open_log', 'copy_log', 'save_log', 'open_log_folder')


class SoftThemeGui(unittest.TestCase):
    def make_app(self, mock_handlers=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patches = [patch.object(M, 'CONFIG', Path(temp.name) / 'MKVTrackManager' / 'settings.json')]
        self.mocks = {}
        if mock_handlers:
            for name in HANDLERS:
                self.mocks[name] = Mock(name=name)
                patches.append(patch.object(M.App, name, self.mocks[name]))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        hook = threading.excepthook
        app = M.App()
        def close():
            for after_id in app.tk.splitlist(app.tk.call('after', 'info')):
                app.after_cancel(after_id)
            app.destroy()
            threading.excepthook = hook
            if app._fault_handle is not None:
                faulthandler.disable()
                app._fault_handle.close()
        self.addCleanup(close)
        app.update()
        return app

    def test_theme_applied_once_before_widgets(self):
        app = self.make_app()
        self.assertEqual(ttk.Style(app).theme_use(), 'soft')
        self.assertTrue(hasattr(app, '_soft_theme'))
        self.assertEqual(str(app.cget('background')).upper(), soft_theme.BG.upper())
        # Log area uses a themed ttk scrollbar, not ScrolledText's tk.Scrollbar.
        bars = [w for w in walk(app.log.master) if w.winfo_class() in ('TScrollbar', 'Scrollbar')]
        self.assertEqual([b.winfo_class() for b in bars], ['TScrollbar'])
        self.assertEqual(str(app.log.cget('background')).upper(), soft_theme.SURFACE.upper())

    def test_buttons_call_their_handlers(self):
        app = self.make_app()
        app.fold_edit.flip()
        app.fold_settings.flip()
        app.update()
        cases = [('読み込む', 'scan', ()), ('ファイルを追加…', 'choose_files', ()), ('すべて選択', 'select_all_files', ()),
                 ('字幕をすべて削除', 'preset', ('subtitles',)), ('日本語以外の音声を削除', 'preset', ('japanese_audio',)),
                 ('音声', 'preset', ('language',)), ('字幕', 'preset', ('subtitle_language',)),
                 ('元に戻す', 'preset', ('reset',)), ('内容を確認して実行', 'start', ()),
                 ('変更予定に加える', 'apply_track_edit', ()), ('選択したトラックの変更を取り消す', 'clear_track_edits', ())]
        for text, name, args in cases:
            for m in self.mocks.values():
                m.reset_mock()
            find_button(app, text).invoke()
            self.mocks[name].assert_called_once_with(*args)
            self.assertEqual(sum(m.call_count for m in self.mocks.values()), 1, text)
        browse = [w for w in walk(app) if w.winfo_class() == 'TButton' and str(w.cget('text')) == '参照…']
        self.assertEqual(len(browse), 2)
        browse[0].invoke()
        self.mocks['choose_folder'].assert_called_once_with()
        browse[1].invoke()
        self.mocks['choose_exe'].assert_called_once_with()
        self.assertEqual(str(find_button(app, '内容を確認して実行').cget('style')), 'Accent.TButton')

    def test_log_menu_items(self):
        app = self.make_app()
        menu = app.nametowidget(find_button(app, 'ログ').cget('menu'))
        labels = [menu.entrycget(i, 'label') for i in range(menu.index('end') + 1)]
        self.assertEqual(labels, ['別ウィンドウで開く', 'コピー', '保存…', 'ログフォルダを開く'])
        for i, name in enumerate(('open_log', 'copy_log', 'save_log', 'open_log_folder')):
            menu.invoke(i)
            self.mocks[name].assert_called_once_with()

    def test_busy_disables_controls_and_stop(self):
        app = self.make_app()
        run = find_button(app, '内容を確認して実行')
        self.assertTrue(app.stop.instate(['disabled']))
        app.set_busy(True)
        self.assertTrue(run.instate(['disabled']))
        self.assertTrue(find_button(app, '元に戻す').instate(['disabled']))
        self.assertFalse(app.stop.instate(['disabled']))
        app.stop.invoke()
        self.assertTrue(app.cancel.is_set())
        app.set_busy(False)
        self.assertFalse(run.instate(['disabled']))
        self.assertTrue(app.stop.instate(['disabled']))

    def test_both_folds_open_at_minimum_size_keeps_run_button(self):
        app = self.make_app()
        app.fold_edit.flip()
        app.fold_settings.flip()
        w, h = app.minsize()
        app.geometry(f'{w}x{h}')
        for _ in range(6):
            app.update()
            time.sleep(0.05)
        run = find_button(app, '内容を確認して実行')
        bottom = run.winfo_rooty() - app.winfo_rooty() + run.winfo_height()
        self.assertTrue(run.winfo_ismapped())
        self.assertLessEqual(bottom, app.winfo_height())
        # Nothing in the body is cut off: the log gave up lines instead.
        self.assertGreaterEqual(app.body.winfo_height(), app.body.winfo_reqheight())
        self.assertLessEqual(h, 1080 - 90)

    def test_log_height_settles_after_opening_folds(self):
        # Regression: the log height used to flip between 2 and 5 lines forever.
        app = self.make_app()
        calls = []
        original = app.fit_log
        app.fit_log = lambda: (calls.append(app.log.cget('height')), original())
        app.fold_edit.flip()
        app.fold_settings.flip()
        for _ in range(10):
            app.update()
            time.sleep(0.02)
        settled = len(calls)
        for _ in range(10):
            app.update()
            time.sleep(0.02)
        self.assertEqual(len(calls), settled)
        self.assertLess(settled, 6)

    def test_confirm_dialog_colours(self):
        app = self.make_app(mock_handlers=False)
        data = test_v15.data_with_props()
        app.rows['0'] = dict(path=Path('x.mkv'), label='x.mkv', data=copy.deepcopy(data), keep={0, 1, 3},
                             edits={}, target=True, state='', error='', stamp=None)
        app.files.insert('', 'end', iid='0')
        app.start()
        app.update()
        dialog = [w for w in app.winfo_children() if isinstance(w, tk.Toplevel)][-1]
        try:
            self.assertEqual(str(dialog.cget('background')).upper(), soft_theme.BG.upper())
            box = next(w for w in walk(dialog) if w.winfo_class() == 'Text')
            self.assertEqual(str(box.cget('background')).upper(), soft_theme.SURFACE.upper())
            self.assertIn('削除：字幕 ID 2', box.get('1.0', 'end'))
            for _ in range(3):
                app.update()
            for text in ('上書きを実行', '戻る'):
                b = next(w for w in walk(dialog) if w.winfo_class() == 'TButton' and str(w.cget('text')) == text)
                self.assertTrue(b.winfo_ismapped(), text)
                self.assertLessEqual(b.winfo_rooty() - dialog.winfo_rooty() + b.winfo_height(), dialog.winfo_height(), text)
        finally:
            dialog.destroy()

    def test_log_window_uses_theme(self):
        app = self.make_app(mock_handlers=False)
        app.add_log('テスト行')
        app.open_log()
        app.update()
        self.assertEqual(str(app.log_window.cget('background')).upper(), soft_theme.BG.upper())
        self.assertIn('テスト行', app.log_view.get('1.0', 'end'))
        bars = [w.winfo_class() for w in walk(app.log_window) if w.winfo_class() in ('TScrollbar', 'Scrollbar')]
        self.assertEqual(bars, ['TScrollbar'])

    def test_drop_folder_and_mkv(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'フォルダ'
            folder.mkdir()
            mkv = Path(tmp) / '動画.mkv'
            mkv.touch()
            with patch.object(M.App, 'load_paths', return_value=True) as load:
                event = Mock(data=app.tk.call('list', str(folder), str(mkv)))
                self.assertEqual(app.on_drop(event), 'copy')
            load.assert_called_once_with([folder.resolve(), mkv.resolve()], append=False, confirm_replace=False)
            self.assertEqual(app.folder.get(), f'{folder.resolve()} | {Path(tmp).resolve()}')


if __name__ == '__main__':
    unittest.main()
