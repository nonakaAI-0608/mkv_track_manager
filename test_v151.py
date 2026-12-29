"""v1.5.1 regressions: ISO 639 normalization, .bak cleanup after a failed replace,
and cancel after a header edit."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import engine
import helpers
import test_v15

MKVMERGE = test_v15.MKVMERGE


class Iso639(unittest.TestCase):
    def test_two_letter_terminology_and_bibliographic_codes_match(self):
        for group in (('pl', 'pol'), ('vi', 'vie'), ('nl', 'nld', 'dut'), ('sv', 'swe'), ('ar', 'ara'),
                      ('de', 'deu', 'ger'), ('zh', 'zho', 'chi', 'zh-Hant'), ('cs', 'ces', 'cze'),
                      ('fa', 'fas', 'per'), ('ro', 'ron', 'rum'), ('he', 'heb', 'iw'), ('ja', 'jpn', 'ja-JP')):
            self.assertEqual({helpers.normalize_language(x) for x in group}, {helpers.normalize_language(group[0])}, group)

    def test_every_two_letter_code_maps_to_three_letters(self):
        twos = [k for k in helpers.ALIASES if len(k) == 2]
        self.assertGreaterEqual(len(twos), 184)
        self.assertTrue(all(len(v) == 3 for v in helpers.ALIASES.values()))

    def test_unknown_and_und_are_unchanged(self):
        self.assertEqual(helpers.normalize_language('fil'), 'fil')
        self.assertEqual(helpers.normalize_language('und'), 'und')

    def test_language_selection_matches_legacy_and_ietf(self):
        tracks = [dict(id=0, type='audio', properties={'language': 'pol'}),
                  dict(id=1, type='audio', properties={'language_ietf': 'pl'}),
                  dict(id=2, type='audio', properties={'language': 'dut'}),
                  dict(id=3, type='audio', properties={'language_ietf': 'nl-BE'})]
        self.assertEqual([t['id'] for t in helpers.language_selection(tracks, 'audio', 'pl')], [0, 1])
        self.assertEqual([t['id'] for t in helpers.language_selection(tracks, 'audio', 'nld')], [2, 3])

    def test_verify_edits_accepts_pol_reported_as_pl(self):
        before = {'tracks': [{'id': 0, 'type': 'audio', 'properties': {'uid': 1, 'language': 'pol'}}]}
        after = copy.deepcopy(before)
        after['tracks'][0]['properties'].update(language='pol', language_ietf='pl')
        engine.verify_edits(before, after, {0}, {})
        engine.verify_edits(before, after, {0}, {0: {'language': 'pol'}})

    def test_clean_edits_treats_same_language_as_noop(self):
        data = {'tracks': [{'id': 0, 'type': 'audio', 'properties': {'uid': 1, 'language_ietf': 'nl'}}]}
        self.assertEqual(engine.clean_edits(data, {0}, {0: {'language': 'dut'}}), {})


class BackupCleanup(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'movie.mkv'
        self.path.write_bytes(b'original content')
        self.bak = self.path.with_name('movie.mkv.bak')
        self.data = test_v15.data_with_props()
        self.after = copy.deepcopy(self.data)
        del self.after['tracks'][2]

    def remux(self, command, cancel=None):
        opts = json.loads(Path(command[1][1:]).read_text(encoding='utf-8'))
        Path(opts[opts.index('--output') + 1]).write_bytes(b'remuxed')
        return 0, '', ''

    def attempt(self, **kw):
        return engine.process('mkvmerge', self.path, self.data, {0, 1, 3}, engine.stamp(self.path),
                              backup=True, **kw)

    def test_locked_replace_removes_new_backup_and_retry_works(self):
        with patch('engine.run', side_effect=self.remux), patch('engine.identify', return_value=self.after):
            with patch('engine.os.replace', side_effect=PermissionError('in use by player')):
                with self.assertRaises(PermissionError):
                    self.attempt()
            self.assertEqual(self.path.read_bytes(), b'original content')
            self.assertFalse(self.bak.exists())
            self.assertEqual(self.attempt()[0], '完了')  # retry is no longer blocked
        self.assertEqual(self.bak.read_bytes(), b'original content')
        self.assertEqual(self.path.read_bytes(), b'remuxed')

    def test_copy_backup_also_removed_on_failed_replace(self):
        with patch('engine.run', side_effect=self.remux), patch('engine.identify', return_value=self.after), \
                patch('engine.os.link', side_effect=OSError('no hard links')), \
                patch('engine.os.replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                self.attempt()
        self.assertFalse(self.bak.exists())
        self.assertEqual(self.path.read_bytes(), b'original content')

    def test_older_backup_is_never_removed(self):
        self.bak.write_bytes(b'older backup')
        with patch('engine.run', side_effect=self.remux), patch('engine.identify', return_value=self.after), \
                patch('engine.os.replace', side_effect=PermissionError('locked')):
            with self.assertRaises(RuntimeError):
                self.attempt()
        self.assertEqual(self.bak.read_bytes(), b'older backup')
        self.assertEqual(self.path.read_bytes(), b'original content')

    def test_propedit_cancel_before_edit_removes_new_backup(self):
        cancel = threading.Event()
        cancel.set()
        with patch('engine.run') as run:
            with self.assertRaises(engine.Cancelled):
                engine.process('mkvmerge', self.path, self.data, {0, 1, 2, 3}, engine.stamp(self.path),
                               backup=True, cancel=cancel, edits={3: {'default': False}}, propedit='mkvpropedit')
        run.assert_not_called()
        self.assertFalse(self.bak.exists())
        self.assertEqual(self.path.read_bytes(), b'original content')


class CancelAfterHeaderEdit(unittest.TestCase):
    def test_cancel_during_post_edit_identify_is_not_reported_as_kept(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'movie.mkv'
        path.write_bytes(b'original')
        data = test_v15.data_with_props()
        after = copy.deepcopy(data)
        after['tracks'][3]['properties']['default_track'] = False
        cancel = threading.Event()
        def propedit(command, cancel_arg=None):
            path.write_bytes(b'header edited')
            cancel.set()  # user presses 中止 while mkvpropedit runs
            return 0, '', ''
        seen = {}
        def identify(exe, p, cancel_arg=None):
            seen['cancel'] = cancel_arg
            if cancel_arg is not None and cancel_arg.is_set():
                raise engine.Cancelled('中止しました。')
            return after
        with patch('engine.run', side_effect=propedit), patch('engine.identify', side_effect=identify):
            state, _ = engine.process('mkvmerge', path, data, {0, 1, 2, 3}, engine.stamp(path), backup=False,
                                      cancel=cancel, edits={3: {'default': False}}, propedit='mkvpropedit')
        self.assertEqual(state, '完了（ヘッダ編集）')
        self.assertIsNone(seen['cancel'])


@unittest.skipUnless(MKVMERGE.is_file(), 'bundled mkvmerge.exe required')
class RealLegacyLanguage(unittest.TestCase):
    """Reproduction: legacy-only 'pol' track kept while another track is removed."""
    def test_remove_track_keeping_legacy_pol_and_edit_to_dut(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srt = root / 'a.srt'
            srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nhello\n', encoding='utf-8')
            path = root / 'legacy.mkv'
            code, out, err = engine.run([str(MKVMERGE), '--disable-language-ietf', '-o', str(path),
                                         '--language', '0:pol', str(srt), '--language', '0:vie', str(srt),
                                         '--language', '0:swe', str(srt)])
            self.assertEqual(code, 0, out + err)
            data, st = engine.analyze(str(MKVMERGE), path)
            self.assertNotIn('language_ietf', data['tracks'][0]['properties'])
            state, result = engine.process(str(MKVMERGE), path, data, {0, 1}, st, backup=False)
            self.assertEqual(state, '完了')
            self.assertEqual([helpers.normalize_language(engine.current_props(t)['language'])
                              for t in result['tracks']], ['pol', 'vie'])
            data, st = engine.analyze(str(MKVMERGE), path)
            state, result = engine.process(str(MKVMERGE), path, data, {0, 1}, st, backup=False,
                                           edits={0: {'language': 'dut'}})
            self.assertEqual(state, '完了')
            self.assertEqual(helpers.normalize_language(engine.current_props(result['tracks'][0])['language']), 'nld')


if __name__ == '__main__':
    unittest.main()
