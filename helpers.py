"""File discovery and language matching shared by GUI and tests."""
import os
from pathlib import Path

# ISO 639-1 code -> ISO 639-2/T code (/B code when it differs). mkvmerge may report the
# same language as either form (e.g. legacy 'pol' becomes IETF 'pl'), so every form is
# normalized to the 639-2/T code before comparing.
_ISO639 = """
aa aar|ab abk|ae ave|af afr|ak aka|am amh|an arg|ar ara|as asm|av ava|ay aym|az aze
ba bak|be bel|bg bul|bh bih|bi bis|bm bam|bn ben|bo bod tib|br bre|bs bos|ca cat|ce che
ch cha|co cos|cr cre|cs ces cze|cu chu|cv chv|cy cym wel|da dan|de deu ger|dv div|dz dzo
ee ewe|el ell gre|en eng|eo epo|es spa|et est|eu eus baq|fa fas per|ff ful|fi fin|fj fij
fo fao|fr fra fre|fy fry|ga gle|gd gla|gl glg|gn grn|gu guj|gv glv|ha hau|he heb|hi hin
ho hmo|hr hrv|ht hat|hu hun|hy hye arm|hz her|ia ina|id ind|ie ile|ig ibo|ii iii|ik ipk
io ido|is isl ice|it ita|iu iku|ja jpn|jv jav|ka kat geo|kg kon|ki kik|kj kua|kk kaz
kl kal|km khm|kn kan|ko kor|kr kau|ks kas|ku kur|kv kom|kw cor|ky kir|la lat|lb ltz
lg lug|li lim|ln lin|lo lao|lt lit|lu lub|lv lav|mg mlg|mh mah|mi mri mao|mk mkd mac
ml mal|mn mon|mr mar|ms msa may|mt mlt|my mya bur|na nau|nb nob|nd nde|ne nep|ng ndo
nl nld dut|nn nno|no nor|nr nbl|nv nav|ny nya|oc oci|oj oji|om orm|or ori|os oss|pa pan
pi pli|pl pol|ps pus|pt por|qu que|rm roh|rn run|ro ron rum|ru rus|rw kin|sa san|sc srd
sd snd|se sme|sg sag|si sin|sk slk slo|sl slv|sm smo|sn sna|so som|sq sqi alb|sr srp
ss ssw|st sot|su sun|sv swe|sw swa|ta tam|te tel|tg tgk|th tha|ti tir|tk tuk|tl tgl
tn tsn|to ton|tr tur|ts tso|tt tat|tw twi|ty tah|ug uig|uk ukr|ur urd|uz uzb|ve ven
vi vie|vo vol|wa wln|wo wol|xh xho|yi yid|yo yor|za zha|zh zho chi|zu zul
"""
ALIASES = {}
for _entry in _ISO639.replace('\n', '|').split('|'):
    if _entry.strip():
        _two, _term, *_bib = _entry.split()
        ALIASES[_two] = _term
        for _b in _bib:
            ALIASES[_b] = _term
# Deprecated ISO 639-1 codes and withdrawn ISO 639-2 codes still found in old files.
ALIASES.update({'iw': 'heb', 'in': 'ind', 'ji': 'yid', 'scc': 'srp', 'scr': 'hrv'})


def normalize_language(value):
    code = str(value or '').strip().lower().split('-')[0]
    return ALIASES.get(code, code)


def language_selection(tracks, kind, language):
    want = normalize_language(language)
    if not want:
        return []
    result = []
    for t in tracks:
        if t['type'] != kind:
            continue
        props = t.get('properties', {})
        # Prefer a meaningful IETF tag; fall back to the legacy language field.
        tag = props.get('language_ietf')
        if not tag or normalize_language(tag) == 'und':
            tag = props.get('language', 'und')
        if normalize_language(tag) == want:
            result.append(t)
    return result


def collect_paths(sources, recursive=False, existing=(), cancel=None, progress=None):
    seen = set(existing)
    paths, notices = [], []
    def add(p):
        if p.is_symlink() or not p.is_file() or p.suffix.lower() != '.mkv':
            return
        if any(x.startswith('.mkv-track-work-') for x in p.parts):
            return
        p = p.resolve()
        key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            paths.append(p)
            if progress and len(paths) % 500 == 0:
                progress(len(paths))
    for source in sources:
        if cancel and cancel.is_set():
            break
        p = Path(source).expanduser()
        try:
            if p.is_symlink():
                notices.append(f'リンクは読み込み対象外：{p}')
            elif p.is_dir():
                # Prune temporary folders before traversing them.
                for root, dirs, files in os.walk(p, followlinks=False, onerror=lambda e: notices.append(str(e))):
                    dirs[:] = [d for d in dirs if recursive and not d.startswith('.mkv-track-work-')]
                    if cancel and cancel.is_set():
                        break
                    for name in files:
                        if cancel and cancel.is_set():
                            break
                        add(Path(root) / name)
            elif p.is_file() and p.suffix.lower() == '.mkv':
                add(p)
            else:
                notices.append(f'MKV／フォルダ以外、または存在しないためスキップ：{p}')
        except OSError as e:
            notices.append(f'{p}: {e}')
    return sorted(paths, key=lambda p: str(p).lower()), notices


# ---- Track property editing (v1.5) -------------------------------------------------
MATCH_MODES = ('this', 'position', 'language', 'all')


def type_position(tracks, track):
    """1-based position of track among tracks of the same type (e.g. 2nd subtitle)."""
    same = [t['id'] for t in tracks if t['type'] == track['type']]
    return same.index(track['id']) + 1


def track_language(track):
    props = track.get('properties', {})
    tag = props.get('language_ietf')
    if not tag or normalize_language(tag) == 'und':
        tag = props.get('language', 'und')
    return tag or 'und'


def match_tracks(tracks, ref_tracks, ref_track, mode):
    """Tracks in ``tracks`` that correspond to ``ref_track`` of the reference file.

    this: the same track ID (only meaningful in the reference file itself)
    position: same type and same position within that type
    language: same type and same base language
    all: every track of the same type
    """
    kind = ref_track['type']
    same = [t for t in tracks if t['type'] == kind]
    if mode == 'this':
        return [t for t in tracks if t['id'] == ref_track['id'] and t['type'] == kind]
    if mode == 'position':
        n = type_position(ref_tracks, ref_track)
        return same[n - 1:n]
    if mode == 'language':
        want = normalize_language(track_language(ref_track))
        return [t for t in same if normalize_language(track_language(t)) == want]
    if mode == 'all':
        return same
    raise ValueError(mode)


def apply_edit(tracks, edits, track_ids, change, exclusive_default=False):
    """Merge ``change`` (subset of name/language/default/forced) into ``edits`` for track_ids.

    With exclusive_default and change['default'] true, other tracks of the same types get
    default off. Returns the updated dict (the input dict is modified in place).
    """
    track_ids = set(track_ids)
    for tid in track_ids:
        edits.setdefault(tid, {}).update(change)
    if exclusive_default and change.get('default'):
        kinds = {t['type'] for t in tracks if t['id'] in track_ids}
        for t in tracks:
            if t['type'] in kinds and t['id'] not in track_ids:
                edits.setdefault(t['id'], {})['default'] = False
    return edits


def effective_props(track, edits):
    """Display values after pending edits are applied."""
    p = track.get('properties', {})
    base = {'name': p.get('track_name', '') or '', 'language': track_language(track),
            'default': bool(p.get('default_track')), 'forced': bool(p.get('forced_track'))}
    base.update((edits or {}).get(track['id'], {}))
    return base
