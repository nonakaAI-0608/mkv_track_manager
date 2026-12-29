"""v1.5: track property editing, mkvpropedit header edits and parallel analysis."""
import copy
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import engine
import helpers
from mkv_track_manager import App
import test_engine

HERE = Path(__file__).resolve().parent
MKVMERGE = HERE / 'mkvmerge.exe'


def data_with_props():
    data = copy.deepcopy(test_engine.DATA)
    data['tracks'].append({'id': 3, 'type': 'subtitles', 'codec': 'S_TEXT/UTF8',
                           'properties': {'uid': 104, 'codec_id': 'S_TEXT/UTF8', 'language': 'eng',
                                          'track_name': 'English', 'default_track': True}})
    data['tracks'][2]['properties'].update(language='jpn', track_name='日本語', default_track=False)
    return data


class EditHelpers(unittest.TestCase):
    def test_clean_edits_drops_noop_removed_and_invalid(self):
        data = data_with_props()
        edits = {2: {'name': '日本語', 'language': 'ja', 'default': True}, 3: {'name': 'x'}, 9: {'name': 'y'}}
        self.assertEqual(engine.clean_edits(data, {0, 1, 2}, edits), {2: {'default': True}})
        with self.assertRaises(ValueError):
            engine.clean_edits(data, {2}, {2: {'language': '日本語'}})
        with self.assertRaises(ValueError):
            engine.clean_edits(data, {2}, {2: {'name': 'a\nb'}})

    def test_edit_args(self):
        args = engine.edit_args({2: {'name': '', 'language': 'ja', 'default': True, 'forced': False}})
        self.assertEqual(args, ['--track-name', '2:', '--language', '2:ja',
                                '--default-track-flag', '2:1', '--forced-display-flag', '2:0'])

    def test_propedit_args_use_uid(self):
        data = data_with_props()
        args = engine.propedit_args(data, {3: {'name': '', 'default': False}, 2: {'language': 'ja-JP'}})
        self.assertEqual(args, ['--edit', 'track:=103', '--set', 'language=ja-JP',
                                '--edit', 'track:=104', '--delete', 'name', '--set', 'flag-default=0'])

    def test_match_tracks_modes(self):
        data = data_with_props()['tracks']
        other = copy.deepcopy(data)
        other.reverse()  # different IDs order: position is counted per type
        ref = data[3]  # 2nd subtitle, English
        self.assertEqual([t['id'] for t in helpers.match_tracks(other, data, ref, 'position')], [2])
        self.assertEqual([t['id'] for t in helpers.match_tracks(other, data, ref, 'language')], [3])
        self.assertEqual({t['id'] for t in helpers.match_tracks(other, data, ref, 'all')}, {2, 3})
        self.assertEqual([t['id'] for t in helpers.match_tracks(data, data, ref, 'this')], [3])

    def test_apply_edit_exclusive_default(self):
        tracks = data_with_props()['tracks']
        edits = helpers.apply_edit(tracks, {}, [2], {'default': True}, exclusive_default=True)
        self.assertEqual(edits, {2: {'default': True}, 3: {'default': False}})
        self.assertTrue(helpers.effective_props(tracks[2], edits)['default'])
        self.assertFalse(helpers.effective_props(tracks[3], edits)['default'])

    def test_verify_edits(self):
        data = data_with_props()
        after = copy.deepcopy(data)
        after['tracks'][2]['properties'].update(language='jpn', language_ietf='ja', track_name='JP')
        engine.verify_edits(data, after, {0, 1, 2, 3}, {2: {'name': 'JP', 'language': 'ja'}})
        with self.assertRaisesRegex(RuntimeError, '名前'):
            engine.verify_edits(data, after, {0, 1, 2, 3}, {2: {'name': 'other'}})


class EditProcess(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / '日本語 file.mkv'
        self.path.write_bytes(b'original content')
        self.before = engine.stamp(self.path)
        self.data = data_with_props()
        self.after = copy.deepcopy(self.data)
        self.after['tracks'][3]['properties']['default_track'] = False

    def test_edit_only_remux_passes_options(self):
        seen = {}
        def remux(command, cancel):
            opts = json.loads(Path(command[1][1:]).read_text(encoding='utf-8'))
            seen['opts'] = opts
            Path(opts[opts.index('--output') + 1]).write_bytes(b'remuxed')
            return 0, '', ''
        with patch('engine.run', side_effect=remux), patch('engine.identify', return_value=self.after):
            state, _ = engine.process('mkvmerge', self.path, self.data, {0, 1, 2, 3}, self.before,
                                      backup=False, edits={3: {'default': False}})
        self.assertEqual(state, '完了')
        self.assertIn('3:0', seen['opts'])
        self.assertLess(seen['opts'].index('--default-track-flag'), seen['opts'].index(str(self.path)))
        self.assertEqual(self.path.read_bytes(), b'remuxed')

    def test_edit_verification_failure_keeps_original(self):
        def remux(command, cancel):
            opts = json.loads(Path(command[1][1:]).read_text(encoding='utf-8'))
            Path(opts[opts.index('--output') + 1]).write_bytes(b'remuxed')
            return 0, '', ''
        with patch('engine.run', side_effect=remux), patch('engine.identify', return_value=self.data):
            with self.assertRaisesRegex(RuntimeError, '属性検証'):
                engine.process('mkvmerge', self.path, self.data, {0, 1, 2, 3}, self.before,
                               edits={3: {'default': False}})
        self.assertEqual(self.path.read_bytes(), b'original content')

    def test_noop_edit_is_unchanged(self):
        self.assertEqual(engine.process('mkvmerge', self.path, self.data, {0, 1, 2, 3}, self.before,
                                        edits={3: {'default': True}}), ('変更なし', None))

    def test_propedit_path_copies_backup_and_verifies(self):
        calls = []
        def propedit(command, cancel=None):
            opts = json.loads(Path(command[1][1:]).read_text(encoding='utf-8'))
            calls.append(opts)
            self.path.write_bytes(b'header edited')
            return 0, '', ''
        with patch('engine.run', side_effect=propedit), patch('engine.identify', return_value=self.after), \
                patch('engine.os.link') as link:
            state, _ = engine.process('mkvmerge', self.path, self.data, {0, 1, 2, 3}, self.before,
                                      backup=True, edits={3: {'default': False}}, propedit='mkvpropedit')
        link.assert_not_called()  # a hard link would share the in-place edit
        self.assertEqual(state, '完了（ヘッダ編集）')
        self.assertEqual(calls[0][0], str(self.path))
        self.assertEqual(self.path.read_bytes(), b'header edited')
        self.assertEqual(self.path.with_name(self.path.name + '.bak').read_bytes(), b'original content')

    def test_propedit_not_used_when_removing(self):
        def remux(command, cancel):
            self.assertEqual(command[0], 'mkvmerge')
            opts = json.loads(Path(command[1][1:]).read_text(encoding='utf-8'))
            Path(opts[opts.index('--output') + 1]).write_bytes(b'remuxed')
            return 0, '', ''
        after = copy.deepcopy(self.after)
        del after['tracks'][2]
        with patch('engine.run', side_effect=remux), patch('engine.identify', return_value=after):
            state, _ = engine.process('mkvmerge', self.path, self.data, {0, 1, 3}, self.before, backup=False,
                                      edits={3: {'default': False}}, propedit='mkvpropedit')
        self.assertEqual(state, '完了')

    def test_propedit_error_mentions_backup(self):
        with patch('engine.run', return_value=(2, '', 'Error: x')):
            with self.assertRaisesRegex(RuntimeError, r'\.bak'):
                engine.process('mkvmerge', self.path, self.data, {0, 1, 2, 3}, self.before, backup=True,
                               edits={3: {'default': False}}, propedit='mkvpropedit')


class ParallelAnalysis(unittest.TestCase):
    def fake_identify(self, exe, path, cancel=None):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(0.05 if path.name != 'slow.mkv' else 0.15)
        with self.lock:
            self.active -= 1
        if path.name == 'bad.mkv':
            raise RuntimeError('broken')
        return {'tracks': [{'id': 0, 'type': 'video'}], 'name': path.name}

    def setUp(self):
        self.lock = threading.Lock()
        self.active = self.peak = 0
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        names = ['slow.mkv'] + [f'{i:02d}.mkv' for i in range(9)] + ['bad.mkv']
        self.paths = []
        for n in names:
            p = Path(self.temp.name) / n
            p.write_bytes(b'x')
            self.paths.append(p)

    def test_order_errors_and_concurrency(self):
        with patch('engine.identify', side_effect=self.fake_identify):
            results = list(engine.analyze_many('mkvmerge', self.paths, 3))
        self.assertEqual([r[1] for r in results], self.paths)
        self.assertEqual([r[0] for r in results], list(range(len(self.paths))))
        self.assertEqual(results[-1][4], 'broken')
        self.assertIsNone(results[-1][2])
        self.assertEqual(results[0][2]['name'], 'slow.mkv')
        self.assertEqual(self.peak, 3)

    def test_single_worker_is_sequential(self):
        with patch('engine.identify', side_effect=self.fake_identify):
            results = list(engine.analyze_many('mkvmerge', self.paths, 1))
        self.assertEqual(len(results), len(self.paths))
        self.assertEqual(self.peak, 1)

    def test_cancel_stops_early(self):
        cancel = threading.Event()
        got = []
        with patch('engine.identify', side_effect=self.fake_identify):
            for r in engine.analyze_many('mkvmerge', self.paths, 4, cancel):
                got.append(r)
                cancel.set()
        self.assertEqual(len(got), 1)
        self.assertEqual(self.active, 0)  # pool shut down, no stray work left running

    def test_file_changed_during_analysis(self):
        def touching(exe, path, cancel=None):
            path.write_bytes(b'changed!')
            return {'tracks': []}
        with patch('engine.identify', side_effect=touching):
            results = list(engine.analyze_many('mkvmerge', self.paths[:2], 2))
        self.assertTrue(all('変更' in r[4] for r in results))

    def test_worker_setting_bounds(self):
        app = Mock()
        for value, expected in (('3', 3), ('9', 4), ('0', 1), ('x', 1)):
            app.workers.get.return_value = value
            self.assertEqual(App.analysis_workers(app), expected)


@unittest.skipUnless(MKVMERGE.is_file(), 'bundled mkvmerge.exe required')
class RealMkvmerge(unittest.TestCase):
    """End-to-end with the bundled mkvmerge using a subtitle-only MKV (no media needed)."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        srt = root / 'a.srt'
        srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nhello\n', encoding='utf-8')
        self.path = root / 'テスト.mkv'
        code, out, err = engine.run([str(MKVMERGE), '-o', str(self.path),
                                     '--language', '0:en', '--track-name', '0:Old', str(srt),
                                     '--language', '0:ja', '--default-track-flag', '0:0', str(srt)])
        self.assertEqual(code, 0, out + err)

    def test_edit_names_language_and_flags(self):
        data, st = engine.analyze(str(MKVMERGE), self.path)
        edits = helpers.apply_edit(data['tracks'], {}, [1], {'name': '日本語字幕', 'default': True, 'forced': True},
                                   exclusive_default=True)
        edits[0].update(name='', language='en-US')
        state, result = engine.process(str(MKVMERGE), self.path, data, {0, 1}, st, backup=True, edits=edits)
        self.assertEqual(state, '完了')
        props = [engine.current_props(t) for t in result['tracks']]
        self.assertEqual(props[0], {'name': '', 'language': 'en-US', 'default': False, 'forced': False})
        self.assertEqual(props[1], {'name': '日本語字幕', 'language': 'ja', 'default': True, 'forced': True})
        self.assertTrue(self.path.with_name(self.path.name + '.bak').exists())

    def test_parallel_real_identify(self):
        copies = []
        for i in range(4):
            p = self.path.with_name(f'{i}.mkv')
            shutil.copyfile(self.path, p)
            copies.append(p)
        results = list(engine.analyze_many(str(MKVMERGE), copies, 3))
        self.assertEqual([r[1] for r in results], copies)
        self.assertTrue(all(r[2] and not r[4] for r in results))


if __name__ == '__main__':
    unittest.main()
