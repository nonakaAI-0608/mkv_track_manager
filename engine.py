"""Lossless MKV track selection and guarded replacement. Python 3.10+."""
import collections
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time


class Cancelled(Exception):
    pass


def run(args, cancel=None, timeout=None):
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    started = time.monotonic()
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          creationflags=flags) as p:
        while True:
            try:
                out, err = p.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                expired = timeout is not None and time.monotonic() - started >= timeout
                if expired or (cancel and cancel.is_set()):
                    p.terminate()
                    try:
                        p.communicate(timeout=3)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.communicate()
                    if expired:
                        raise RuntimeError(f'解析が{timeout}秒を超えたため、このファイルをスキップしました。')
                    raise Cancelled('中止しました。元ファイルは保持されています。')
        if cancel and cancel.is_set():
            raise Cancelled('中止しました。')
        return p.returncode, out.decode('utf-8-sig', 'replace'), err.decode('utf-8-sig', 'replace')


def identify(exe, path, cancel=None):
    code, out, err = run([exe, '-J', str(path)], cancel, timeout=120)
    if code != 0:
        raise RuntimeError('トラック解析でエラー／警告:\n' + (out + err)[-6000:])
    data = json.loads(out)
    if data.get('errors') or data.get('warnings'):
        raise RuntimeError(str(data.get('errors', []) + data.get('warnings', [])))
    if not data.get('container', {}).get('recognized') or not data['container'].get('supported'):
        raise RuntimeError('未対応または認識できないコンテナです。')
    if data['container'].get('type') != 'Matroska':
        raise RuntimeError('Matroska形式ではありません。')
    if not data.get('tracks'):
        raise RuntimeError('トラックが見つかりません。')
    return compact_metadata(data)


def compact_metadata(data):
    """Keep every field used by selection and verification, omit unused tags/blobs."""
    property_keys = ('uid', 'number', 'codec_id', 'language', 'language_ietf', 'track_name',
                     'default_track', 'forced_track')
    return {
        'tracks': [dict(id=t['id'], type=t['type'], codec=t.get('codec'),
                        properties={k: t.get('properties', {})[k] for k in property_keys
                                    if k in t.get('properties', {})}) for t in data['tracks']],
        'attachments': [{k: a[k] for k in ('file_name', 'content_type', 'size') if k in a}
                        for a in data.get('attachments', [])],
        'chapters': [{'num_entries': c.get('num_entries', 0)} for c in data.get('chapters', [])],
    }


def stamp(path):
    s = Path(path).stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def selection_args(data, keep):
    tracks = data['tracks']
    ids = {t['id'] for t in tracks}
    if not keep or not set(keep) <= ids:
        raise ValueError('残すトラックを1つ以上選択してください。')
    if any(t['type'] not in ('video', 'audio', 'subtitles', 'buttons') for t in tracks):
        raise ValueError('未対応のトラック種別が含まれるため処理を停止します。')
    args = []
    for kind, opt, no in [('video', '--video-tracks', '--no-video'),
                          ('audio', '--audio-tracks', '--no-audio'),
                          ('subtitles', '--subtitle-tracks', '--no-subtitles'),
                          ('buttons', '--button-tracks', '--no-buttons')]:
        selected = [str(t['id']) for t in tracks if t['type'] == kind and t['id'] in keep]
        args.extend([opt, ','.join(selected)] if selected else [no])
    args.extend(['--track-order', ','.join('0:' + str(t['id']) for t in tracks if t['id'] in keep)])
    return args


def signature(t):
    p = t.get('properties', {})
    return (t['type'], p.get('codec_id', t.get('codec')), p.get('uid'))


def verify(before, after, keep):
    expected = collections.Counter(signature(t) for t in before['tracks'] if t['id'] in keep)
    actual = collections.Counter(signature(t) for t in after['tracks'])
    if actual != expected:
        raise RuntimeError('出力トラックの検証に失敗しました。元ファイルは変更しません。')
    # Attachments and chapter entry counts must survive remuxing.
    def attachments(d):
        return collections.Counter((x.get('file_name'), x.get('content_type'), x.get('size'))
                                   for x in d.get('attachments', []))
    old = attachments(before)
    new = attachments(after)
    # Match unchanged entries first; only allow removal of directory prefixes
    # from input attachment names. Preserve MIME, byte size and multiplicity.
    common = old & new
    stripped = collections.Counter()
    for (name, mime, size), count in (old - common).items():
        basename = name.replace('\\', '/').rsplit('/', 1)[-1] if isinstance(name, str) else name
        stripped[(basename, mime, size)] += count
    if stripped != new - common:
        def describe(counter):
            if not counter:
                return '  （なし）'
            return '\n'.join(
                f'  名前={name!r} / MIME={mime!r} / サイズ={size!r} bytes / 個数={count}'
                for (name, mime, size), count in counter.items())
        def names_sizes(counter):
            result = collections.Counter()
            for (name, mime, size), count in counter.items():
                result[(name, size)] += count
            return result
        hint = ('名前・サイズ・個数は一致し、MIMEタイプの表記だけが異なります。'
                if names_sizes(old) == names_sizes(new) else
                '添付ファイルの名前・サイズ・個数にも相違があります。')
        raise RuntimeError(
            '添付ファイルの検証に失敗しました。元ファイルは変更しません。\n'
            + hint + '\n'
            + f'処理前 {sum(old.values())}個 / 処理後 {sum(new.values())}個\n'
            + '【処理前にのみ存在する情報】\n' + describe(old - new) + '\n'
            + '【処理後にのみ存在する情報】\n' + describe(new - old) + '\n'
            + '※「情報」の差分です。添付データそのものの欠落とは限りません。\n'
            + 'このログをコピーしてお知らせください。')
    if sum(x.get('num_entries', 0) for x in before.get('chapters', [])) != sum(
            x.get('num_entries', 0) for x in after.get('chapters', [])):
        raise RuntimeError('チャプター数の検証に失敗しました。')


def _make_backup(path, bak, original_stamp, allow_link=True):
    """Create path.bak exclusively. Hard link when allowed, otherwise a verified copy."""
    if allow_link:
        try:
            os.link(path, bak)
            return
        except FileExistsError:
            raise RuntimeError('バックアップが既に存在します。')
        except OSError:
            pass
    created = False
    try:
        with bak.open('xb') as dst:
            created = True
            with path.open('rb') as src:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
    except FileExistsError:
        raise RuntimeError('バックアップが既に存在します。')
    except Exception:
        if created:
            bak.unlink(missing_ok=True)
        raise
    if stamp(path) != original_stamp:
        # This copy may mix old and new bytes: remove the backup this call created.
        bak.unlink(missing_ok=True)
        raise RuntimeError('バックアップ中に元ファイルが変更されました。')


def process_propedit(propedit, exe, path, data, edits, original_stamp, backup=True, cancel=None):
    """Header-only edit with mkvpropedit (no remux). Modifies the file in place.

    A backup, when requested, is a full copy (a hard link would share the edited bytes).
    The result is re-identified and verified; on mismatch the error names the backup.
    """
    path = Path(path)
    if stamp(path) != original_stamp:
        raise RuntimeError('解析後にファイルが変更されました。再読み込みしてください。')
    args = propedit_args(data, edits)
    bak = path.with_name(path.name + '.bak')
    if backup:
        if bak.exists():
            raise RuntimeError(str(bak) + ' が既に存在します。バックアップは上書きしません。')
        if shutil.disk_usage(path.parent).free < path.stat().st_size + 16 * 1024 * 1024:
            raise RuntimeError('バックアップ用の空き容量不足です。元ファイルサイズ＋16MB以上が必要です。')
        _make_backup(path, bak, original_stamp, allow_link=False)
    if cancel and cancel.is_set():
        if backup:
            bak.unlink(missing_ok=True)  # created just above; nothing was edited
        raise Cancelled('中止しました。元ファイルは変更していません。')
    with tempfile.TemporaryDirectory(prefix='mkv-track-propedit-') as work:
        options = Path(work) / 'options.json'
        options.write_text(json.dumps([str(path)] + args, ensure_ascii=False), encoding='utf-8')
        # Never interrupt mkvpropedit mid-write: cancellation is checked before and after.
        code, out, err = run([propedit, '@' + str(options)])
    keep = {t['id'] for t in data['tracks']}
    note = f'バックアップ {bak.name} から復元できます。' if backup else 'バックアップはありません。'
    if code != 0:
        raise RuntimeError('mkvpropedit でエラー／警告が発生しました。' + note + '\n' + (out + err)[-6000:])
    # The header is already rewritten: verify without honouring cancel, so a stop request
    # cannot be reported as "original kept". identify still has its own timeout.
    result = identify(exe, path)
    try:
        verify(data, result, keep)
        verify_edits(data, result, keep, edits)
    except RuntimeError as e:
        raise RuntimeError(str(e).replace('元ファイルは変更しません。', '') + '\nヘッダは書き換え済みです。' + note)
    return '完了（ヘッダ編集）', result


def process(exe, path, data, keep, original_stamp, backup=True, cancel=None, edits=None, propedit=None):
    path = Path(path)
    if path.is_symlink():
        raise RuntimeError('シンボリックリンクは処理できません。')
    args = selection_args(data, keep)
    if stamp(path) != original_stamp:
        raise RuntimeError('解析後にファイルが変更されました。再読み込みしてください。')
    edits = clean_edits(data, keep, edits)
    removing = set(keep) != {t['id'] for t in data['tracks']}
    if not removing and not edits:
        return '変更なし', None
    if not removing and propedit:
        return process_propedit(propedit, exe, path, data, edits, original_stamp, backup, cancel)
    if shutil.disk_usage(path.parent).free < path.stat().st_size + 16 * 1024 * 1024:
        raise RuntimeError('作業用空き容量不足です。元ファイルサイズ＋16MB以上が必要です。')
    bak = path.with_name(path.name + '.bak')
    if backup and bak.exists():
        raise RuntimeError(str(bak) + ' が既に存在します。バックアップは上書きしません。')
    with tempfile.TemporaryDirectory(prefix='.mkv-track-work-', dir=path.parent) as work:
        output = Path(work) / 'output.mkv'
        options = Path(work) / 'options.json'
        # Global track order precedes per-input options.
        order = args[-2:]
        command = ['--output', str(output)] + order + args[:-2] + edit_args(edits) + [str(path)]
        options.write_text(json.dumps(command, ensure_ascii=False), encoding='utf-8')
        code, out, err = run([exe, '@' + str(options)], cancel)
        if code != 0:
            raise RuntimeError('出力でエラー／警告が発生。元ファイルは保持します。\n' + (out + err)[-6000:])
        if not output.exists() or output.stat().st_size == 0:
            raise RuntimeError('正常な出力ファイルがありません。')
        result = identify(exe, output, cancel)
        verify(data, result, keep)
        verify_edits(data, result, keep, edits)
        if stamp(path) != original_stamp:
            raise RuntimeError('処理中に元ファイルが変更されました。置き換えを停止します。')
        if cancel and cancel.is_set():
            raise Cancelled('中止しました。')
        # Windows _commit (os.fsync) requires a writable descriptor.
        with output.open('r+b') as f:
            f.flush()
            os.fsync(f.fileno())
        if backup:
            # A hard link preserves the old bytes without a rename gap or copy.
            # Exclusive creation prevents overwriting an earlier backup.
            _make_backup(path, bak, original_stamp)
        # Atomic same-filesystem replacement: the original is never deleted first.
        try:
            os.replace(output, path)
        except BaseException:
            # The original is still in place (e.g. locked by a player). Remove only the
            # backup created above so the next attempt is not blocked by it; an older
            # .bak would have stopped this call before reaching here.
            if backup and path.exists():
                try:
                    bak.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        return '完了', result


EDIT_FIELDS = ('name', 'language', 'default', 'forced')
_LANG_RE = re.compile(r'^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$')


def current_props(track):
    """Return the editable properties of a track as mkvmerge -J reports them."""
    p = track.get('properties', {})
    lang = p.get('language_ietf')
    if not lang or lang == 'und':
        lang = p.get('language', 'und') or 'und'
    return {'name': p.get('track_name', '') or '', 'language': lang,
            'default': bool(p.get('default_track')), 'forced': bool(p.get('forced_track'))}


def valid_language(value):
    return bool(_LANG_RE.match(str(value or '').strip()))


def clean_edits(data, keep, edits):
    """Drop edits for removed/unknown tracks and edits equal to the current value."""
    from helpers import normalize_language
    result = {}
    for t in data['tracks']:
        if t['id'] not in keep or t['id'] not in (edits or {}):
            continue
        cur = current_props(t)
        change = {}
        for field, value in edits[t['id']].items():
            if field not in EDIT_FIELDS:
                raise ValueError(f'未対応の編集項目です：{field}')
            if field == 'name':
                value = str(value or '')
                if '\n' in value or '\r' in value:
                    raise ValueError('トラック名に改行は使えません。')
                if value != cur['name']:
                    change[field] = value
            elif field == 'language':
                value = str(value or '').strip()
                if not valid_language(value):
                    raise ValueError(f'言語コードが不正です：{value!r}（例：ja / jpn / en / und）')
                if normalize_language(value) != normalize_language(cur['language']) or (
                        value.lower() != cur['language'].lower() and '-' in value):
                    change[field] = value
            else:
                if bool(value) != cur[field]:
                    change[field] = bool(value)
        if change:
            result[t['id']] = change
    return result


def edit_args(edits):
    """Per-input mkvmerge options for the cleaned edits (placed before the input file)."""
    args = []
    for tid in sorted(edits):
        e = edits[tid]
        if 'name' in e:
            args += ['--track-name', f'{tid}:{e["name"]}']
        if 'language' in e:
            args += ['--language', f'{tid}:{e["language"]}']
        if 'default' in e:
            args += ['--default-track-flag', f'{tid}:{int(e["default"])}']
        if 'forced' in e:
            args += ['--forced-display-flag', f'{tid}:{int(e["forced"])}']
    return args


def propedit_args(data, edits):
    """mkvpropedit options; tracks are addressed by UID (or track number) to avoid ID confusion."""
    args = []
    for t in data['tracks']:
        e = edits.get(t['id'])
        if not e:
            continue
        p = t.get('properties', {})
        if p.get('uid'):
            selector = f'track:={p["uid"]}'
        elif p.get('number'):
            selector = f'track:@{p["number"]}'
        else:
            raise RuntimeError('トラックUID／番号が取得できないため、ヘッダ直接編集はできません。')
        args += ['--edit', selector]
        if 'name' in e:
            args += ['--set', 'name=' + e['name']] if e['name'] else ['--delete', 'name']
        if 'language' in e:
            args += ['--set', 'language=' + e['language']]
        if 'default' in e:
            args += ['--set', f'flag-default={int(e["default"])}']
        if 'forced' in e:
            args += ['--set', f'flag-forced={int(e["forced"])}']
    return args


def verify_edits(before, after, keep, edits):
    """Every kept track must show the expected name/language/flags after processing."""
    from helpers import normalize_language
    by_sig = collections.defaultdict(list)
    for t in after['tracks']:
        by_sig[signature(t)].append(t)
    for t in before['tracks']:
        if t['id'] not in keep:
            continue
        expected = dict(current_props(t), **edits.get(t['id'], {}))
        candidates = by_sig.get(signature(t))
        if not candidates:
            raise RuntimeError('出力トラックの検証に失敗しました。元ファイルは変更しません。')
        got = current_props(candidates.pop(0))
        problems = []
        if got['name'] != expected['name']:
            problems.append(f'名前 {got["name"]!r}（期待 {expected["name"]!r}）')
        raw = got['language']
        if normalize_language(raw) != normalize_language(expected['language']):
            problems.append(f'言語 {raw!r}（期待 {expected["language"]!r}）')
        for field, label in (('default', '既定'), ('forced', '強制')):
            if got[field] != expected[field]:
                problems.append(f'{label} {got[field]}（期待 {expected[field]}）')
        if problems:
            raise RuntimeError(f'トラックID {t["id"]} の属性検証に失敗：' + ' / '.join(problems))


def analyze(exe, path, cancel=None):
    """Identify one file; returns (data, stamp). File changes during analysis are errors."""
    before = stamp(path)
    data = identify(exe, path, cancel)
    if stamp(path) != before:
        raise RuntimeError('解析中にファイルが変更されました。')
    return data, before


def analyze_many(exe, paths, workers=1, cancel=None):
    """Analyze files with up to ``workers`` mkvmerge processes, yielding results in input order.

    Yields (index, path, data, stamp, error). data is None when error is set.
    Stops quietly when cancel is set; at most workers*2 results are buffered.
    """
    workers = max(1, int(workers or 1))
    paths = list(paths)

    def job(p):
        if cancel and cancel.is_set():
            raise Cancelled('中止しました。')
        return analyze(exe, p, cancel)

    if workers == 1:
        for i, p in enumerate(paths):
            if cancel and cancel.is_set():
                return
            try:
                data, st = job(p)
            except Cancelled:
                return
            except Exception as e:
                yield i, p, None, None, str(e)
                continue
            yield i, p, data, st, ''
        return
    pending = collections.deque()
    source = iter(enumerate(paths))
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='mkv-identify')
    try:
        def fill():
            while len(pending) < workers * 2 and not (cancel and cancel.is_set()):
                try:
                    i, p = next(source)
                except StopIteration:
                    return
                pending.append((i, p, pool.submit(job, p)))
        fill()
        while pending:
            i, p, fut = pending.popleft()
            try:
                data, st = fut.result()
            except Cancelled:
                return
            except Exception as e:
                if cancel and cancel.is_set():
                    return
                yield i, p, None, None, str(e)
            else:
                if cancel and cancel.is_set():
                    return
                yield i, p, data, st, ''
            fill()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def find_propedit(mkvmerge):
    """mkvpropedit.exe next to mkvmerge, in the usual MKVToolNix folders, or on PATH."""
    names = ('mkvpropedit.exe', 'mkvpropedit')
    candidates = []
    if mkvmerge:
        candidates += [Path(mkvmerge).parent / n for n in names]
    for key in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        if os.environ.get(key):
            candidates.append(Path(os.environ[key]) / 'MKVToolNix' / 'mkvpropedit.exe')
    found = next((str(p) for p in candidates if p.is_file()), '')
    return found or shutil.which('mkvpropedit') or ''


def find_executable():
    candidates = [Path(__file__).parent / 'mkvmerge.exe']
    for key in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        if os.environ.get(key):
            candidates.append(Path(os.environ[key]) / 'MKVToolNix' / 'mkvmerge.exe')
    found = shutil.which('mkvmerge')
    return found or next((str(p) for p in candidates if p.is_file()), '')
