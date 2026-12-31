#!/usr/bin/env python3
"""Read the EXIF of every photo and clip in the library, lock exposure brackets as units and find shooting sessions.

  index.py --lib LIB

Writes _ingest/index.csv and a template _ingest/folders.csv (one row per session, to be filled with folder names).
Run it again after every copied batch: known files keep their data, a filled folders.csv is never overwritten.

Brackets: Sony files carry ReleaseMode 5 and SequenceNumber 1, 2, 3 in the maker note; a new set starts at 1. For other
cameras the standard EXIF tag ExposureMode = 2 (auto bracket) is used, and the summary asks for a look at the result.
"""
import argparse
import collections
import datetime
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys

import piexif

from common import JPEG, RAW, SIDECAR, Library, add_lib, ext, number, read_csv, stem, write_csv

COLUMNS = ('name kind time offset session bracket role seq bracket_source burst ev bias et f iso bv focal crop scope '
           'camera lens').split()
SESSION_GAP = 30 * 60
RELEASE = {2: 'burst', 5: 'bracket'}                     # Sony tag 0xB049; 6 and 8 are white balance and DRO brackets


def exif_bytes(path):
    """Only the EXIF block, without reading the whole photo."""
    with open(path, 'rb') as f:
        if f.read(2) != b'\xff\xd8':
            return None
        while True:
            head = f.read(4)
            if len(head) < 4 or head[0] != 0xff or head[1] in (0xda, 0xd9):
                return None
            size = struct.unpack('>H', head[2:])[0] - 2
            data = f.read(size)
            if head[1] == 0xe1 and data[:6] == b'Exif\0\0':
                return data


def sony_sequence(note, order):
    """(ReleaseMode, SequenceNumber) from a Sony maker note, or None."""
    o = 12 if note[:4] == b'SONY' else 0
    try:
        count = struct.unpack_from(order + 'H', note, o)[0]
        tags = {}
        for i in range(min(count, 500)):
            tag, kind, n = struct.unpack_from(order + 'HHI', note, o + 2 + 12 * i)
            if tag in (0xb049, 0xb04a) and kind == 3 and n == 1:
                tags[tag] = struct.unpack_from(order + 'H', note, o + 10 + 12 * i)[0]
        return (tags[0xb049], tags[0xb04a]) if len(tags) == 2 else None
    except struct.error:
        return None


def photo(path):
    data = exif_bytes(path)
    if not data:
        return {}
    try:
        d = piexif.load(data)
    except Exception as e:                               # piexif raises many types on damaged EXIF
        print(f'warning: {os.path.basename(path)}: EXIF not readable ({type(e).__name__})', file=sys.stderr)
        return {}
    x, z, E = d['Exif'], d['0th'], piexif.ExifIFD
    ratio = lambda k: x[k][0] / x[k][1] if k in x and x[k][1] else None
    text = lambda v: (v or b'').decode('ascii', 'replace').strip('\0 ')
    iso = x.get(E.ISOSpeedRatings)
    iso = iso[0] if isinstance(iso, tuple) else iso
    r = dict(et=ratio(E.ExposureTime), f=ratio(E.FNumber), iso=iso, bias=ratio(E.ExposureBiasValue), bv=ratio(E.BrightnessValue),
             focal=ratio(E.FocalLength), offset=text(x.get(E.OffsetTimeOriginal)), lens=text(x.get(E.LensModel)),
             camera=text(z.get(piexif.ImageIFD.Model)))
    try:
        r['time'] = datetime.datetime.strptime(text(x.get(E.DateTimeOriginal)), '%Y:%m:%d %H:%M:%S')
    except ValueError:
        pass
    if r['et'] and r['iso']:
        r['ev'] = math.log2(r['et'] * r['iso'] / (r['f'] or 1) ** 2)
        if r['bv'] is None and r['f']:                   # APEX: brightness from the exposure when the camera does not store it
            r['bv'] = 2 * math.log2(r['f']) - math.log2(r['et']) - math.log2(r['iso'] / 3.125) + (r['bias'] or 0)
    f35 = x.get(E.FocalLengthIn35mmFilm)
    raw = f35 / r['focal'] if f35 and r['focal'] else 1.5
    r['crop'] = min((1, 1.5, 1.6, 2), key=lambda c: abs(c - raw)) if .9 < raw < 2.3 else raw
    # no electronic lens: telescope or adapter
    r['scope'] = int(r['lens'].startswith('----') or (E.FNumber in x and r['f'] in (0, None)))
    note = x.get(E.MakerNote, b'')
    sony = sony_sequence(note, '<' if data[6:8] == b'II' else '>') if text(z.get(piexif.ImageIFD.Make)).upper() == 'SONY' else None
    if sony and sony[0] != 65535:
        r.update(release=RELEASE.get(sony[0], ''), seq=sony[1] if sony[1] < 1000 else 0, bracket_source='camera')
    elif x.get(E.ExposureMode) == 2:
        r.update(release='bracket', seq=0, bracket_source='exif')
    return r


def clip(path, offset):
    """Local start time of a clip: Sony sidecar first, then the container (UTC) plus the photos' offset."""
    side = [os.path.join(os.path.dirname(path), n) for n in os.listdir(os.path.dirname(path)) if ext(n) == '.xml' and stem(n).startswith(stem(path))]
    for s in side:
        with open(s, encoding='utf-8', errors='replace') as f:
            m = re.search(r'<CreationDate value="(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)([+-]\d\d:\d\d)?"', f.read())
        if m:
            return dict(time=datetime.datetime.fromisoformat(m[1]), offset=m[2] or '')
    if shutil.which('ffprobe'):
        out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format_tags=creation_time', '-of', 'json', path], capture_output=True, text=True).stdout
        utc = (json.loads(out or '{}').get('format', {}).get('tags') or {}).get('creation_time', '')
        if utc[:4].isdigit() and utc[:4] > '1990':
            t = datetime.datetime.fromisoformat(utc[:19])
            m = re.fullmatch(r'([+-])(\d\d):(\d\d)', offset)
            if m:
                t += (1 if m[1] == '+' else -1) * datetime.timedelta(hours=int(m[2]), minutes=int(m[3]))
            return dict(time=t, offset=offset)
    return {}


def lock_brackets(rows):
    """Give all frames of one set the same ID, then name the roles by exposure, never by position."""
    sets, cur, prev = [], None, None
    for r in rows:
        if r.get('release') != 'bracket':
            cur = None
            continue
        gap = (r['time'] - prev['time']).total_seconds() if cur and r['time'] and prev['time'] else 0
        if r['bracket_source'] == 'camera':
            # a lost frame leaves a gap in the sequence, but the file number shows that the rest still belongs together
            same = r['seq'] > prev['seq'] and number(r['name']) - r['seq'] == number(prev['name']) - prev['seq'] if cur else False
            new = r['seq'] == 1 or not cur or gap > 90 or not (same or r['seq'] == prev['seq'] + 1)
        else:
            new = not cur or gap > 5 or prev['bracket_source'] != 'exif' or any(abs((r.get('bias') or 0) - (q.get('bias') or 0)) < .05 for q in cur)
        if new:
            cur = []
            sets.append(cur)
        cur.append(r)
        prev = r
    seen, incomplete = collections.Counter(), []
    for s in sets:
        if s[0]['bracket_source'] == 'exif':
            for i, r in enumerate(s, 1):
                r['seq'] = i
        first = number(s[0]['name']) - s[0]['seq'] + 1
        seen[first] += 1
        name = f'B{first:05d}' + ('' if seen[first] == 1 else f'-{seen[first]}')
        ranked = sorted(s, key=lambda r: r['bias'] if all(q.get('bias') is not None for q in s) and len({q['bias'] for q in s}) == len(s) else r.get('ev') or 0)
        for i, r in enumerate(ranked):
            r['bracket'] = name
            r['role'] = 'base' if i == len(s) // 2 else 'dark' if i == 0 else 'bright' if i == len(s) - 1 else 'extra'
        lost = sorted(set(range(1, s[-1]['seq'])) - {r['seq'] for r in s})
        if len(s) < 3 or lost:
            incomplete.append(f"{name} ({len(s)} frames{', missing: frame ' + ', '.join(map(str, lost)) if lost else ''})")
    return sets, incomplete


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_lib(ap)
    a = ap.parse_args()
    lib = Library(a.lib)
    where, derived = lib.locate(), lib.derived()
    if not where:
        sys.exit('no photos or clips in the library')
    rows, clips = [], []
    for n, rel in where.items():
        if n in derived or ext(n) in SIDECAR:
            continue
        r = dict(name=n, time=None, seq=0, bracket_source='', kind='photo' if ext(n) in JPEG else 'raw' if ext(n) in RAW else 'video')
        if r['kind'] == 'video':
            clips.append(r)
        elif r['kind'] == 'photo':
            r.update(photo(lib.abs(rel)))
        rows.append(r)
    offsets = collections.Counter(r.get('offset') for r in rows if r.get('offset'))
    offset = offsets.most_common(1)[0][0] if offsets else ''
    for r in clips:
        r.update(clip(lib.abs(where[r['name']]), offset))
    jpeg = {stem(r['name']): r for r in rows if r['kind'] == 'photo'}
    for r in rows:                                       # a RAW file follows its JPEG
        if r['kind'] == 'raw' and stem(r['name']) in jpeg:
            r['time'] = jpeg[stem(r['name'])]['time']
    undated = [r['name'] for r in rows if not r['time']]
    for r in rows:
        r['time'] = r['time'] or datetime.datetime.fromtimestamp(int(os.path.getmtime(lib.abs(where[r['name']]))))
    rows.sort(key=lambda r: (r['time'], number(r['name']), r['name']))
    sets, incomplete = lock_brackets([r for r in rows if r['kind'] == 'photo'])
    prev, s, last, label = None, 0, 0, ''
    for r in rows:
        s += prev is None or (r['time'] - prev).total_seconds() > SESSION_GAP or r['time'].date() != prev.date()
        if s != last:                                    # named after its start, so the name stays right when more files arrive
            last, label = s, f"{r['time']:%m%d-%H%M}"
        r['session'], prev = label, r['time']
        r['burst'] = int(r.get('release') == 'burst')
    # frames of one set never land in two sessions, also around midnight
    for q in sets:
        for r in q:
            r['session'] = q[0]['session']
    table = collections.OrderedDict()
    for r in rows:
        t = table.setdefault(r['session'], dict(what=r['session'], folder='', start=r['time'], photos=0, videos=0, brackets=set(), manual_lens=0))
        t['end'] = r['time']
        t['photos'] += r['kind'] == 'photo'
        t['videos'] += r['kind'] == 'video'
        t['manual_lens'] += r.get('scope') or 0
        if r.get('bracket'):
            t['brackets'].add(r['bracket'])
    write_csv(lib.meta('index.csv'), COLUMNS, [{k: ('' if v is None else round(v, 4) if isinstance(v, float) else v) for k, v in r.items()} for r in rows])
    print('session  date        time         photos  clips  brackets  manual lens')
    out = []
    for t in table.values():
        print(f"{t['what']:7}  {t['start']:%Y-%m-%d}  {t['start']:%H:%M}-{t['end']:%H:%M}  {t['photos']:6}  {t['videos']:5}  {len(t['brackets']):8}  {t['manual_lens'] or ''}")
        out.append({**t, 'brackets': len(t['brackets']), 'start': f"{t['start']:%Y-%m-%d %H:%M}", 'end': f"{t['end']:%Y-%m-%d %H:%M}"})
    folders, columns = lib.meta('folders.csv'), 'what folder start end photos videos brackets manual_lens'.split()
    old = {r['what']: r for r in read_csv(folders)} if os.path.exists(folders) else {}
    for r in out:
        r['folder'] = old.pop(r['what'], {}).get('folder', '')
    ranges = [r for w, r in old.items() if '..' in w or w.startswith('B')]
    stale = [w for w, r in old.items() if r not in ranges and r['folder'].strip()]
    write_csv(folders, columns, out + ranges)
    blank = sum(not r['folder'] for r in out)
    print(f'\n{blank} of {len(out)} sessions have no folder yet: fill the "folder" column of {folders}')
    if stale:
        print(f'CHECK: these filled sessions changed their start time, fill them again: {stale}')
    print(f"\n{len(rows)} files, {len(sets)} brackets, sizes {dict(collections.Counter(len(q) for q in sets))}")
    if incomplete:
        print(f'INCOMPLETE brackets (a frame is missing; still kept together): {incomplete[:10]}')
    if any(q[0]['bracket_source'] == 'exif' for q in sets):
        print('CHECK: brackets were found with the general EXIF rule. Look at three sets before trusting them.')
    if undated:
        print(f'NO CAPTURE TIME in {len(undated)} files, file time used: {undated[:5]}')


if __name__ == '__main__':
    main()
