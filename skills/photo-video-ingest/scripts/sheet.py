#!/usr/bin/env python3
"""Contact sheets for people and vision models. Look at sheets, not at single photos: it costs far less.

  sheet.py sessions --lib LIB                a few photos of every session, to ask the owner about places
  sheet.py folder   --lib LIB --folder F     every photo of one album folder
  sheet.py cull     --lib LIB                look-*.jpg: "not sure" cases with 100 % crops; groups-*.jpg: winners next to the duplicates
  sheet.py compare  --lib LIB --files A B    two versions of one photo, whole and at 100 % (paths, or names in the library)

Sheets go to LIB/_ingest/sheets/<command>. One sheet is about 1,800 pixels wide.
"""
import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import cv2
import numpy as np

from common import JPEG, Library, add_lib, die, ext, folder_of, in_album, read_csv, stem
from imaging import compare_sheet, crop, detect_faces, fit, label, load, save_sheets, sharpest_spot

GREEN, RED, YELLOW = (120, 230, 120), (255, 130, 120), (255, 225, 120)


def small(job):
    path, text, colour, w, h = job
    cv2.setNumThreads(1)
    try:
        return label(fit(load(path, 4 if w <= 700 else 2), w, h), text, colour)
    except ValueError:
        return label(np.full((h, w, 3), 90, np.uint8), f'UNREADABLE {text}', RED)


def close(job):
    """Overview, the largest face and the sharpest spot at 100 %: an overview alone hides blur."""
    path, text, colour = job
    cv2.setNumThreads(1)
    try:
        im = load(path)
    except ValueError:
        return label(np.full((400, 1780, 3), 90, np.uint8), f'UNREADABLE {text}', RED)
    faces = sorted(detect_faces(im, 1600), key=lambda f: -f[2])
    parts = [fit(im, 740, 400)]
    if faces:
        x, y, w, h = faces[0][:4]
        side = max(520, 1.6 * w)
        parts.append(fit(crop(im, x + w / 2, y + h / 2, side, side * 400 / 520), 520, 400))
    else:
        parts.append(crop(im, im.shape[1] / 2, im.shape[0] / 2, 520, 400))
    parts.append(crop(im, *sharpest_spot(im), 520, 400))
    return label(np.hstack([fit(p, p.shape[1], 400) for p in parts]), f"{text}   | {'largest face' if faces else 'centre'} | sharpest spot, 100 %", colour)


def run(fn, jobs, workers):
    with ProcessPoolExecutor(max(1, workers)) as pool:
        return list(pool.map(fn, jobs, chunksize=2))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('sessions', 'folder', 'cull', 'compare'))
    add_lib(ap)
    ap.add_argument('--folder', help='album folder')
    ap.add_argument('--files', nargs='+', help='compare: the original, then the new version')
    ap.add_argument('--per-session', type=int, default=8)
    ap.add_argument('--workers', type=int, default=3)
    a = ap.parse_args()
    lib = Library(a.lib)
    where = lib.locate()
    out, sheets = lib.meta('sheets', a.command), []
    if os.path.isdir(out) and a.command != 'compare':        # old sheets of the same kind would mislead
        for f in os.listdir(out):
            if f.endswith('.jpg'):
                os.remove(os.path.join(out, f))
    if a.command == 'sessions':
        by = {}
        for n, r in lib.index().items():
            if n in where and ext(n) in JPEG and r['role'] in ('', 'base'):
                by.setdefault(r['session'], []).append((n, r))
        for s, rows in sorted(by.items()):
            pick = [rows[i] for i in sorted({round(i * (len(rows) - 1) / max(a.per_session - 1, 1)) for i in range(a.per_session)})]
            tiles = run(small, [(lib.abs(where[n]), f"{s}  {r['time'][5:16]}  {stem(n)}", YELLOW, 440, 300) for n, r in pick], a.workers)
            sheets += save_sheets(tiles, out, s, 4, 6)
    elif a.command == 'folder':
        names = sorted(n for n, p in where.items() if ext(n) in JPEG and in_album(p) and folder_of(p) == (a.folder or '').strip('/'))
        if not names:
            die(f'no photos in album folder {a.folder!r}')
        sheets = save_sheets(run(small, [(lib.abs(where[n]), stem(n), YELLOW, 440, 300) for n in names], a.workers), out, 'folder', 4, 5)
    elif a.command == 'cull':
        path = lib.meta('cull.csv')
        if not os.path.exists(path):
            die('run cull.py first')
        rows = [r for r in read_csv(path) if r['name'] in where]
        lead = {}                                            # one frame per unit: a bracket shows its base frame
        index = lib.index()
        for r in rows:
            if r['unit'] not in lead or index[r['name']]['role'] == 'base':
                lead[r['unit']] = r
        look = [r for r in lead.values() if r['verdict'] == 'look']
        sheets = save_sheets(run(close, [(lib.abs(where[r['name']]), f"{stem(r['name'])}  {r['unit'] if r['unit'] != r['name'] else ''}  {r['reason']}", YELLOW) for r in look], a.workers), out, 'look', 1, 4)
        groups = {}
        for r in lead.values():
            groups.setdefault(r['group'], []).append(r)
        jobs = []
        for g, rs in groups.items():
            if any(r['bin'] == '2' for r in rs) or all(r['verdict'] == 'reject' for r in rs):
                for r in sorted(rs, key=lambda r: ({'keep': 0, 'look': 1, 'reject': 2}[r['verdict']], int(r['rank']))):
                    word, colour = {'keep': ('KEEP', GREEN), 'look': ('NOT SURE', YELLOW), 'reject': ('out', RED)}[r['verdict']]
                    jobs.append((lib.abs(where[r['name']]), f"{g} {word} {stem(r['name'])} {'' if r['bin'] == '2' or word == 'KEEP' else r['reason']}", colour, 350, 240))
        sheets += save_sheets(run(small, jobs, a.workers), out, 'groups', 5, 6)
    else:
        if not a.files or len(a.files) != 2:
            die('--files needs two photos')
        paths = [f if os.path.isfile(f) else lib.abs(where[f]) if f in where else die(f'not found: {f}') for f in a.files]
        sheets = save_sheets([compare_sheet(load(paths[0]), load(paths[1]), [os.path.basename(p) for p in paths])], out, f'{stem(paths[0])}-{stem(paths[1])}', 1, 1)
    print(f'{len(sheets)} sheets:', *sheets, sep='\n  ')


if __name__ == '__main__':
    sys.exit(main())
