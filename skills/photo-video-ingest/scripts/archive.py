#!/usr/bin/env python3
"""Archive the finished albums on another disk, then free the computer and the memory card. Nothing goes without a proven copy.

  archive.py copy --lib LIB --to DIR              albums -> DIR/<album>; --clip-originals adds the camera clips behind stabilised ones
  archive.py copy --lib LIB --to DIR --card CARD --day YYYY-MM-DD --folder "NAME"
                                                  card files of that day that were never imported -> DIR/NAME
  archive.py clean --lib LIB --to DIR             remove the library from this computer, except _ingest (its state is copied to DIR/_ingest/<library>)
  archive.py clear-card --lib LIB --to DIR --card CARD
                                                  remove photos and clips from the card

All three are a dry run first. `copy` needs --apply; `clean` and `clear-card` need --apply --plan HASH --owner-said "...".
`clean` refuses while a file in the library has no identical copy under DIR (_preview holds only versions that can be made again).
`clear-card` refuses while a file on the card is neither identical to one under DIR nor deleted with approval. It lists such
files by day: archive them, or put names the owner gave up into a text file for --discard. Hidden folders are not touched.
"""
import argparse
import datetime
import hashlib
import os
import re
import shutil
import sys

from common import INBOX, MEDIA, META, PREVIEW, SIDECAR, VIDEO, Library, add_lib, append_jsonl, bin_of, die, ext, folder_of, in_album, now, sha256, stem, with_companions
from copy_card import copy_one, scan

ORIGINALS = '_camera originals of the stabilised clips'
JUNK = {'.DS_Store', '.directory', 'Thumbs.db', 'desktop.ini'}        # written by file managers
GIB = 2 ** 30


def inside(path, parent):
    """True when `path` is `parent` or lies in it, also through a link, another spelling or a second mount."""
    cur = os.path.realpath(path)
    while os.path.exists(parent):
        if os.path.exists(cur) and os.path.samefile(cur, parent):
            return True
        if os.path.dirname(cur) == cur:
            return False
        cur = os.path.dirname(cur)
    return False


def identity(path):
    st = os.stat(path)
    return st.st_dev, st.st_ino


def seen(path):
    """What must still be true right before a file is deleted."""
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns


def archived(folder, sizes):
    """hash -> identities of the files under `folder` that have one of these sizes, read from the disk itself."""
    found = {}
    for d, _, names in os.walk(folder):
        for p in (os.path.join(d, n) for n in names):
            if not os.path.islink(p) and os.path.getsize(p) in sizes:
                found.setdefault(sha256(p, cold=True), set()).add(identity(p))
    return found


def has_copy(there, path, digest):
    """A file is never its own copy."""
    return bool(there.get(digest, set()) - {identity(path)})


def save_state(lib, a):
    """The library's logs, in a folder of their own: one archive holds many libraries."""
    folder = os.path.join(a.to, META, os.path.basename(lib.root))
    os.makedirs(folder, exist_ok=True)
    for n in sorted(os.listdir(lib.meta())):
        if os.path.isfile(lib.meta(n)):
            shutil.copy2(lib.meta(n), os.path.join(folder, n))


def copy(lib, a):
    todo = []
    if a.card:
        if not a.day or not a.folder:
            die('--card needs --day and --folder')
        if any(p.strip() in ('', '.', '..') or p[0] in '_.' for p in a.folder.replace(os.sep, '/').split('/')):
            die('--folder is a folder name inside the archive; no part may be empty or start with . or _')
        rows = lib.manifest().values()
        sizes, known = {r['size'] for r in rows}, {r['sha256'] for r in rows}
        for n, (p, size, _) in scan(a.card, MEDIA, a.day, a.day)[0].items():
            if size not in sizes or sha256(p) not in known:
                todo.append((p, f'{a.folder}/{n}'))
    else:
        where = lib.locate()
        clips = {n for n, rel in where.items() if bin_of(rel) == 4 and ext(n) in VIDEO}
        originals = with_companions(clips, where) if a.clip_originals else set()
        for n, rel in sorted(where.items()):
            if in_album(rel):
                todo.append((lib.abs(rel), rel))
            elif n in originals:
                todo.append((lib.abs(rel), f'{ORIGINALS}/{folder_of(rel)}/{n}'))
    if not todo:
        die('nothing to copy')
    fresh = [(s, d) for s, d in todo if not os.path.lexists(os.path.join(a.to, *d.split('/')))]
    need, free = sum(os.path.getsize(s) for s, _ in fresh), shutil.disk_usage(a.to).free
    print(f'{len(todo)} files, {len(todo) - len(fresh)} already there, {need / GIB:.2f} GiB to copy, {free / GIB:.1f} GiB free')
    for folder in sorted({os.path.dirname(d) for _, d in todo}):
        print(f'  {folder}: {sum(os.path.dirname(d) == folder for _, d in todo)}')
    if need > free - GIB:
        die('not enough space on the archive disk')
    if not a.apply:
        print('\nDRY RUN: nothing copied. Add --apply to copy.')
        return
    bad = 0
    for s, d in todo:
        target, st = os.path.join(a.to, *d.split('/')), os.stat(s)
        if os.path.islink(target) or os.path.lexists(target) and not os.path.isfile(target):
            error = 'a link or a folder with this name is there'
        elif os.path.lexists(target):
            error = '' if sha256(target, cold=True) == sha256(s) else 'a different file with this name is there; not overwritten'
        else:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            error = copy_one(s, target, d, st.st_size, st.st_mtime).get('error', '')
        bad += bool(error)
        append_jsonl(lib.meta('archive.jsonl'), dict(ts=now(), src=s, dst=target, status='FAILED' if error else 'OK', error=error))
        if error:
            print(f'FAILED {d}: {error}')
    print(f'\nARCHIVED and verified {len(todo) - bad} files, {bad} failed')
    sys.exit(1 if bad else 0)


def approve(lib, a, what, files):
    """files: [(path, hash, why it may go, seen)]. Dry run, plan hash and the owner's words. True when the files may go."""
    h = hashlib.sha256('\n'.join([what, *(f'{p}\t{s}\t{why}' for p, s, why, _ in files)]).encode()).hexdigest()[:16]
    print(f'{what}: {len(files)} files, {sum(f[3][0] for f in files) / GIB:.2f} GiB')
    for why in sorted({f[2] for f in files}):
        print(f'  {sum(f[2] == why for f in files)} {why}')
    if not a.apply:
        print(f'\nDRY RUN: nothing deleted. After the owner\'s yes: --apply --plan {h} --owner-said "..."')
        return False
    if a.plan != h:
        die(f'the plan changed (approved {a.plan}, now {h}); show it again')
    lib.approve(f'{what}, plan {h}', a.owner_said)
    return True


def remove(files, log):
    for p, s, why, before in files:
        if seen(p) != before:
            die(f'{p} changed while this was running; stopped before deleting it', 1)
        append_jsonl(log, dict(ts=now(), path=p, sha256=s, why=why))
        os.remove(p)


def clean(lib, a):
    keep, files = [], []
    for d, dirs, names in os.walk(lib.root):
        dirs[:] = [x for x in dirs if not x.startswith('.') and not (d == lib.root and x == META)]
        for p in (os.path.join(d, n) for n in names):
            if os.path.islink(p):
                die(f'{p} is a link; the scripts make none. Ask the owner')
            if os.path.basename(p) in JUNK or inside(p, lib.abs(PREVIEW)):
                files.append((p, '', 'previews and file manager files, can be made again', seen(p)))
            else:
                keep.append(p)
    waiting = [p for p in keep if bin_of(os.path.relpath(p, lib.root).replace(os.sep, '/')) or inside(p, lib.abs(INBOX))]
    if waiting:
        die(f'{len(waiting)} files still wait in _review or _inbox; finish the owner review and delete_approved.py first')
    there, gaps = archived(a.to, {os.path.getsize(p) for p in keep}), []
    for p in keep:
        before, digest = seen(p), sha256(p)
        if has_copy(there, p, digest):
            files.append((p, digest, 'with an identical copy in the archive', before))
        else:
            gaps.append(os.path.relpath(p, lib.root))
    if gaps:
        die(f'{len(gaps)} files have no identical copy under {a.to}: {sorted(gaps)[:5]}')
    if not approve(lib, a, f'remove the library from this computer (archive: {a.to})', sorted(files)):
        return
    remove(sorted(files), lib.meta('cleaned.jsonl'))
    shutil.rmtree(lib.meta('sheets'), ignore_errors=True)
    for d, _, _ in sorted(os.walk(lib.root), key=lambda x: -len(x[0])):
        parts = os.path.relpath(d, lib.root).split(os.sep)
        if parts[0] != META and not any(x.startswith('.') for x in parts) and not os.listdir(d):
            os.rmdir(d)
    save_state(lib, a)
    print(f'CLEANED. Logs stay in {lib.meta()} and in the archive; the card step still needs them')


def clear_card(lib, a):
    card = [p for p, _, _ in sorted(scan(a.card, MEDIA, None, None)[0].values())]
    if not card:
        die('no photos or clips on this card')
    discard = set()
    if a.discard:
        with open(a.discard, encoding='utf-8') as f:
            discard = {line.strip() for line in f if line.strip()}
    unknown = discard - {os.path.basename(p) for p in card}
    if unknown:
        die(f'--discard names files that are not on the card: {sorted(unknown)[:5]}')
    there = archived(a.to, {os.path.getsize(p) for p in card})
    rejected, imported = ({r['sha256'] for r in rows.values()} for rows in (lib.deleted(), lib.manifest()))
    clips = {stem(p): p for p in card if ext(p) in VIDEO}
    files, days, review = [], {}, 0
    for p in card:
        before, digest = seen(p), sha256(p)
        if has_copy(there, p, digest):
            files.append((p, digest, 'with an identical copy in the archive', before))
        elif digest in rejected:
            files.append((p, digest, 'WITHOUT a copy: rejected in the review', before))
        elif os.path.basename(p) in discard:
            files.append((p, digest, 'WITHOUT a copy: named in --discard', before))
        elif digest in imported:
            review += 1
        else:
            clip = re.sub(r'M\d\d$', '', stem(p)) if ext(p) in SIDECAR else ''     # listed on the day of its clip, as copy does
            days.setdefault(datetime.date.fromtimestamp(os.path.getmtime(clips.get(clip, p))).isoformat(), []).append(os.path.basename(p))
    if review:
        print(f'{review} files were imported but are neither archived nor deleted with approval; copy and delete_approved.py settle them')
    for day, names in sorted(days.items()):
        print(f'ONLY ON THE CARD {day}: {len(names)} files, {names[0]} to {names[-1]}')
    if days or review:
        die('the card is still needed. Show the owner examples of the files listed by day, then archive them (copy --card --day --folder) or list them in --discard')
    if not approve(lib, a, f'clear the card {a.card}', files):
        return
    remove(files, lib.meta('card-cleared.jsonl'))
    save_state(lib, a)
    print('CLEARED. Ask the owner to format the card in the camera, so that its database and thumbnails are new as well')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('copy', 'clean', 'clear-card'))
    add_lib(ap)
    ap.add_argument('--to', required=True, metavar='DIR', help='archive folder on another disk; must exist')
    ap.add_argument('--card')
    ap.add_argument('--day', type=datetime.date.fromisoformat, help='copy --card: only files of this day')
    ap.add_argument('--folder', help='copy --card: folder name in the archive')
    ap.add_argument('--clip-originals', action='store_true', help='copy: also the camera clips that a stabilised version replaced')
    ap.add_argument('--discard', metavar='FILE', help='clear-card: names of files the owner gave up, one per line')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--plan', help='hash printed by the dry run')
    ap.add_argument('--owner-said', help='the owner\'s own words')
    a = ap.parse_args()
    lib = Library(a.lib)
    if not os.path.isdir(a.to):
        die(f'archive folder not found: {a.to}. Is the disk connected?')
    if a.card and not os.path.isdir(a.card):
        die(f'card folder not found: {a.card}')
    if inside(a.to, lib.root) or inside(lib.root, a.to) or a.card and (inside(a.to, a.card) or inside(a.card, a.to)):
        die('the archive must be outside the library and the card')
    if os.stat(a.to).st_dev == os.stat(lib.root).st_dev:
        print('WARNING: the archive is on the same disk as the library: no space is freed and one broken disk loses both')
    if a.command == 'clear-card' and not a.card:
        die('--card is required')
    {'copy': copy, 'clean': clean, 'clear-card': clear_card}[a.command](lib, a)


if __name__ == '__main__':
    main()
