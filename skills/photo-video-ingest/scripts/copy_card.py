#!/usr/bin/env python3
"""Copy a memory card into LIB/_inbox and prove every copy by hash. The card is only ever read.

  copy_card.py --lib LIB --card CARD            show the plan: sizes, free space, photos the owner seems to have deleted before
  copy_card.py --lib LIB --card CARD --apply    copy (run again to resume, or to take the next batch)
  copy_card.py --lib LIB --verify               read every copied file from disk again and compare hashes

Files are copied once: anything in the manifest is skipped, also after it was organised into folders. --apply ends with 0
only when nothing is missing, unreadable or left over. --verify ends with 0 when no copy failed, changed or got lost; files
that wait for a later batch are listed, and until there are none the card holds the only copy of them.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys

from common import INBOX, MEDIA, SIDECAR, VIDEO, Library, add_lib, append_jsonl, die, ext, now, read_jsonl, sha256, stem

SKIP_DIRS = {'THMBNL', 'SUB', 'GENERAL'}        # Sony puts video thumbnails (.JPG) and proxies here
GIB = 2 ** 30


def scan(card, exts, start, end):
    """name -> (path, size, mtime) for wanted media; also the names left out by date."""
    files, late, clash, clips = {}, [], [], {}
    wanted = lambda dirs: sorted(d for d in dirs if d.upper() not in SKIP_DIRS and not d.startswith('.'))
    for folder, dirs, names in os.walk(card):                # a sidecar belongs to the day of its clip, also around midnight
        dirs[:] = wanted(dirs)
        clips |= {stem(n): os.stat(os.path.join(folder, n)).st_mtime for n in names if ext(n) in VIDEO and not n.startswith('.')}
    for folder, dirs, names in os.walk(card):
        dirs[:] = wanted(dirs)
        for n in sorted(names):
            if n.startswith('.') or ext(n) not in exts:
                continue
            p = os.path.join(folder, n)
            st = os.stat(p)
            clip = re.sub(r'M\d\d$', '', stem(n)) if ext(n) in SIDECAR else ''
            day = datetime.date.fromtimestamp(clips.get(clip, st.st_mtime))
            if (start and day < start) or (end and day > end):
                late.append(n)
                continue
            if n in files:
                clash.append(f'{files[n][0]} and {p}')
            files[n] = (p, st.st_size, st.st_mtime)
    if clash:
        die(f'{len(clash)} names exist twice on the card: {clash[:2]}. Copy one folder at a time: --card CARD/DCIM/<folder> --prefix B_')
    clips = {stem(n) for n in files if ext(n) in VIDEO}
    # .xml files are only wanted when they belong to a clip (C0001M01.XML)
    return {n: v for n, v in files.items() if ext(n) != '.xml' or any(stem(n).startswith(c) for c in clips)}, late


def trash_names():
    home = os.path.expanduser('~')
    found = set()
    for d in (os.path.join(home, '.local/share/Trash/files'), os.path.join(home, '.Trash')):
        if os.path.isdir(d):
            try:
                for _, _, names in os.walk(d):
                    found |= {n.upper() for n in names}
            except OSError:
                pass
    return found


def counters(names):
    """photo name -> (text before the number, number). DSC00012.JPG and DSC00012.ARW are one photo; clips and sidecars do not count."""
    found = {n: re.match(r'(.*?)(\d+)\D*$', stem(n)) for n in names if ext(n) not in VIDEO | SIDECAR}
    return {n: (m[1].upper(), int(m[2])) for n, m in found.items() if m}


def owner_deleted(files, existing):
    """Card files the owner probably removed earlier: in the Trash, or a number that is missing between two numbers still in `existing`."""
    trash = trash_names()
    gone = {n: 'in the Trash' for n in files if n.upper() in trash}
    have = set()
    for d in existing:
        if not os.path.isdir(d):
            die(f'--existing folder not found: {d}')
        have |= {n for _, _, names in os.walk(d) for n in names}
    card, mine, kept = counters(files), set(counters(have).values()), {}
    for head, i in mine & set(card.values()):
        kept.setdefault(head, []).append(i)
    for n, (head, i) in card.items():
        if (head, i) not in mine and head in kept and min(kept[head]) < i < max(kept[head]):
            gone.setdefault(n, 'missing in the middle of a series the owner already has')
    return gone, {n for n in files if n in have}


def copy_one(src, dst, name, size, mtime):
    """Copy to .part, flush, read back from disk, compare, rename. Returns a manifest record."""
    rec = dict(name=name, src=src, size=size, mtime=mtime, ts=now())
    part = dst + '.part'
    h, n = hashlib.sha256(), 0
    try:
        with open(src, 'rb') as fi, open(part, 'wb') as fo:
            for block in iter(lambda: fi.read(8 << 20), b''):
                h.update(block)
                fo.write(block)
                n += len(block)
            fo.flush()
            os.fsync(fo.fileno())
        rec['sha256'] = h.hexdigest()
        if n != size:
            raise OSError(f'read {n} of {size} bytes')
        if sha256(part, cold=True) != rec['sha256']:
            raise OSError('the copy on disk differs from the card')
        if os.path.lexists(dst):
            raise OSError('target exists, not overwritten')
        os.utime(part, (mtime, mtime))
        os.rename(part, dst)
        rec['status'] = 'OK'
    except OSError as e:
        if os.path.exists(part):
            os.remove(part)
        rec.update(status='FAILED', error=str(e))
    return rec


def unfinished(lib):
    """({name: error} of failed copies, names that wait for a later batch): planned by an --apply run and still without a good copy."""
    done, path = lib.manifest(), lib.meta('planned.json')
    failed = {r['name']: r['error'] for r in read_jsonl(lib.meta('manifest.jsonl')) if r['name'] not in done}
    if not os.path.exists(path):
        return failed, set()
    with open(path, encoding='utf-8') as f:
        planned = set(json.load(f)) - set(done)              # a name the owner left out later is not in the plan any more
    return {n: e for n, e in failed.items() if n in planned}, planned - set(failed)


def verify(lib):
    done, where, gone = lib.manifest(), lib.locate(), lib.deleted()
    bad, missing = [], []
    for i, (n, r) in enumerate(sorted(done.items()), 1):
        if n not in where:
            if n not in gone:
                missing.append(n)
        elif sha256(lib.abs(where[n]), cold=True) != r['sha256']:
            bad.append(n)
        if i % 100 == 0:
            print(f'{i}/{len(done)} checked', flush=True)
    print(f'{len(done)} files in the manifest: {len(done) - len(bad) - len(missing)} fine, {len(bad)} changed {bad[:5]}, {len(missing)} missing {missing[:5]}')
    failed, waiting = unfinished(lib)
    for n, e in sorted(failed.items()):
        print(f'NOT COPIED {n}: {e}')
    if failed:
        print(f'{len(failed)} copies failed. Run --apply again; if a file stays unreadable, tell the owner.')
    if waiting:
        print(f'{len(waiting)} files wait for a later batch and exist only on the card: {sorted(waiting)[:5]}. Do not clear the card.')
    sys.exit(1 if bad or missing or failed or not done else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_lib(ap)
    ap.add_argument('--card', help='card root, or one folder on it')
    ap.add_argument('--ext', help='only these extensions, for example JPG,MP4,XML (default: all photo and video types)')
    ap.add_argument('--from-date', type=datetime.date.fromisoformat, help='ignore files older than YYYY-MM-DD')
    ap.add_argument('--to-date', type=datetime.date.fromisoformat, help='ignore files newer than YYYY-MM-DD')
    ap.add_argument('--prefix', default='', help='put this before every name (second card or camera with the same numbers)')
    ap.add_argument('--existing', action='append', default=[], help='folder where the owner already has some of these files; repeatable')
    ap.add_argument('--owner-deleted', choices=('skip', 'copy'), help='what to do with files the owner seems to have deleted before')
    ap.add_argument('--batch-gib', type=float, help='copy at most this much now (short disk); run again for the next batch')
    ap.add_argument('--min-free-gib', type=float, default=5, help='always leave this much free (default 5)')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--verify', action='store_true')
    a = ap.parse_args()
    if a.verify:
        return verify(Library(a.lib))
    if not a.card or not os.path.isdir(a.card):
        die(f'card folder not found: {a.card}')
    if os.path.join(os.path.realpath(os.path.expanduser(a.lib)), '').startswith(os.path.join(os.path.realpath(a.card), '')):
        die('the library must not be on the card')
    exts = {'.' + e.strip(' .').lower() for e in a.ext.split(',')} if a.ext else MEDIA
    files, late = scan(a.card, exts, a.from_date, a.to_date)
    if not files:
        die(f'no matching files on {a.card} ({len(late)} are outside the dates)')
    gone, have = owner_deleted(files, a.existing)
    lib = Library(a.lib, create=a.apply) if a.apply or os.path.isdir(os.path.join(a.lib, '_ingest')) else None
    done, where, deleted = (lib.manifest(), lib.locate(), lib.deleted()) if lib else ({}, {}, {})
    todo, lost, n_done = [], [], 0
    for n, (p, size, mtime) in files.items():
        name = a.prefix + n
        r = done.get(name)
        if r and (r['size'] != size or abs(r['mtime'] - mtime) > 2):
            die(f'{name} was already copied from another file ({r["src"]}). Use --prefix for this card')
        if r:
            n_done += 1
            if name not in where and name not in deleted:
                lost.append(name)
        elif n in have or (n in gone and a.owner_deleted == 'skip'):
            continue
        elif name in where:
            die(f'{where[name]} is in the library but not in the manifest, so its origin is unknown. Move it away or use --prefix')
        else:
            todo.append((name, p, size, mtime))
    need = sum(t[2] for t in todo)
    probe = os.path.abspath(a.lib)
    while not os.path.isdir(probe):
        probe = os.path.dirname(probe)
    free = shutil.disk_usage(probe).free
    print(f'card: {len(files)} files in scope, {len(late)} outside the dates\nalready copied: {n_done}   already in --existing: {len(have)}')
    print(f'to copy: {len(todo)} files, {need / GIB:.2f} GiB   free: {free / GIB:.1f} GiB')
    if lost:
        print(f'WARNING: {len(lost)} files were copied earlier but are gone from the library, without an approved deletion: {lost[:5]}')
    if gone:
        why = {}
        for n, w in gone.items():
            why.setdefault(w, []).append(n)
        for w, ns in why.items():
            print(f'OWNER DELETED BEFORE? {len(ns)} files {w}: {sorted(ns)[:8]}')
        if not a.owner_deleted:
            print('Ask the owner, then add --owner-deleted skip (respect the deletion) or copy.')
            if a.apply:
                die('decide about these files first')
    if need > free - a.min_free_gib * GIB:
        print(f'NOT ENOUGH SPACE for everything: only part will be copied now (keeps {a.min_free_gib:g} GiB free). Finish that batch, then run again.')
    if not a.apply:
        print('\nDRY RUN: nothing copied. Add --apply to copy.')
        return
    os.makedirs(lib.abs(INBOX), exist_ok=True)
    failed, waiting = unfinished(lib)                        # the plan is on disk before the first copy, so a stopped run is noticed too
    plan = (set(failed) | waiting) - {a.prefix + n for n in files} | {t[0] for t in todo}
    with open(lib.meta('planned.json.tmp'), 'w', encoding='utf-8') as f:
        json.dump(sorted(plan), f)
    os.replace(lib.meta('planned.json.tmp'), lib.meta('planned.json'))
    copied = failed = used = 0
    for i, (name, p, size, mtime) in enumerate(todo, 1):
        if a.batch_gib and used and used + size > a.batch_gib * GIB:
            print(f'batch limit of {a.batch_gib:g} GiB reached')
            break
        if shutil.disk_usage(lib.root).free - size < a.min_free_gib * GIB:
            print('free-space limit reached')
            break
        rec = copy_one(p, os.path.join(lib.abs(INBOX), name), name, size, mtime)
        append_jsonl(lib.meta('manifest.jsonl'), rec)
        used += size
        copied += rec['status'] == 'OK'
        if rec['status'] != 'OK':
            failed += 1
            print(f"FAILED {name}: {rec['error']}")
        if i % 50 == 0:
            print(f'{i}/{len(todo)} files, {used / GIB:.1f} GiB', flush=True)
    left = len(todo) - copied
    print(f'\nCOPIED and verified {copied} files. Failed: {failed}. Waiting for a later run: {left - failed}.')
    if left:
        print('Do not clear the card: it holds the only copy of these files.')
    sys.exit(1 if left or lost else 0)


if __name__ == '__main__':
    main()
