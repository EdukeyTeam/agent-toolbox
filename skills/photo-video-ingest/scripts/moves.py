#!/usr/bin/env python3
"""Every move of a photo or clip: organise, stage for review, accept new versions, restore, undo. Never deletes, never overwrites.

  moves.py organise --lib LIB                      _inbox -> album folders, from _ingest/folders.csv
  moves.py stage    --lib LIB                      cull result -> _review (from _ingest/cull.csv and overrides.csv)
  moves.py stage    --lib LIB --names A B --bin 3  move named photos to one review folder
  moves.py accept   --lib LIB --version V --owner-said "..."   new versions enter the album, their sources go to _review/4
  moves.py restore  --lib LIB --names A B          bring photos back from _review to their album folder
  moves.py undo     --lib LIB [--batch ID | --all] undo the last batch, one batch or everything
  moves.py status   --lib LIB                      count every file and find missing ones
  moves.py log      --lib LIB                      list the batches

All commands that move files are a dry run until you add --apply. --names takes file names, ranges (DSC00010..DSC00042),
bracket IDs and folder names. A bracket always moves as a whole.
"""
import argparse
import collections
import os
import re
import sys

from common import (BINS, INBOX, REVIEW, Library, active_moves, add_lib, bin_of, brackets, check_moves, die, folder_of, in_album, read_csv, read_jsonl, run_moves,
                    stem, undo_moves, with_companions)

BAD = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def whole_sets(names, index):
    """Add the missing frames of every bracket that is touched."""
    sets = brackets(index)
    return set(names) | {m for n in names for m in sets.get(index.get(n, {}).get('bracket'), [])}


def show(moves):
    count = collections.Counter((os.path.dirname(s) or '.', os.path.dirname(d)) for s, d in moves)
    for (s, d), n in sorted(count.items()):
        print(f'{n:5}  {s}  ->  {d}')


def organise(lib, a):
    index, where = lib.index(), lib.locate()
    plan = lib.meta('folders.csv')
    if not os.path.exists(plan):
        die('no folders.csv; run index.py first')
    rows = read_csv(plan)
    target = {}
    # session rows first, then ranges and brackets, so that a range can take photos out of a session
    sessions = {r['session'] for r in index.values()}
    for r in sorted(rows, key=lambda r: r['what'] not in sessions):
        folder = r['folder'].strip().strip('/')
        members = {n for n, x in index.items() if x['session'] == r['what']} or lib.names([r['what']], index, where)
        waiting = [n for n in members if where.get(n, '').startswith(INBOX + '/')]
        if not folder:
            if waiting:
                die(f"{r['what']} has no folder name in {plan}. Ask the owner about the place")
            continue
        parts = folder.split('/')
        if BAD.search(folder) or any(p in ('', '.', '..') or p.startswith(('_', '.')) or p != p.strip() for p in parts):
            die(f'bad folder name: {folder!r}')
        day = re.match(r'\d{4}-\d\d-\d\d', parts[-1])
        for n in members:
            if day and n in index and index[n]['time'][:10] != day[0] and not (index[n]['time'][11:13] < '05'):
                die(f"{n} was taken on {index[n]['time'][:10]} but goes to {parts[-1]!r}. One folder per place and day")
            target[n] = folder
        if not day:
            print(f'special folder without a date: {folder}')
    moves = {n: (where[n], f'{f}/{n}') for n, f in target.items() if where.get(n, '').startswith(INBOX + '/')}
    for n in list(moves):
        for c in with_companions([n], where) - set(moves):
            if where[c].startswith(INBOX + '/'):
                moves[c] = (where[c], f'{target[n]}/{c}')
    left = [n for n, p in where.items() if p.startswith(INBOX + '/') and n not in moves]
    if left:
        die(f'{len(left)} files in the inbox are not in the plan: {left[:5]}. Run index.py again')
    if not moves:
        die('the inbox is empty, nothing to organise')
    show(moves.values())
    run_moves(lib, sorted(moves.values()), 'organise', a.apply, index)


def replaced_by(lib, where):
    """photo -> the accepted HDR, edited or levelled file that stands for it in the album."""
    out = {}
    records = lib.derived()
    for name, r in records.items():
        if name in where and bin_of(where[name]) != 4:
            todo = list(r['replaces'])
            while todo:
                n = todo.pop()
                out[n] = name
                todo += records[n]['replaces'] if n in records else []
    return out


def stage(lib, a):
    index, where = lib.index(), lib.locate()
    kept = lib.owner_kept(index, where)
    if a.names:
        if not a.bin:
            die('--names needs --bin 1, 2 or 3')
        want = {n: a.bin for n in whole_sets(lib.names(a.names, index, where), index)}
        blocked = sorted(kept & set(want))
        if blocked:
            die(f'{len(blocked)} photos survived the owner\'s own culling and are never judged again: {blocked[:5]}')
    else:
        path = lib.meta('cull.csv')
        if not os.path.exists(path):
            die('no cull.csv; run cull.py first')
        want = {r['name']: int(r['bin']) for r in read_csv(path) if r['bin'] != '0'}
        kept_wrong = sorted(kept & set(want))
        if kept_wrong:
            die(f'cull.csv is older than owner-kept.txt; run cull.py again ({kept_wrong[:3]})')
    stand_in = replaced_by(lib, where)
    moves = {}
    for n, b in want.items():
        n = stand_in.get(n, n)                               # the HDR file stands for its three sources
        for c in with_companions([n], where):
            if c in where and in_album(where[c]):
                moves[c] = (where[c], f'{REVIEW}/{BINS[b]}/{folder_of(where[c])}/{c}')
    if not moves:
        print('nothing to move')
        return
    show(moves.values())
    run_moves(lib, sorted(moves.values()), 'stage', a.apply, index, kept)


def accept(lib, a):
    index, where = lib.index(), lib.locate()
    # read by path, not by name: an older version must stay acceptable after a newer one was made
    made = {r['out']: r for r in read_jsonl(lib.meta('derived.jsonl'))}.values()
    records = [r for r in made if r['version'] == a.version and os.path.isfile(lib.abs(r['out']))]
    if not records:
        die(f'no waiting files of version {a.version!r}. Known: {sorted({r["version"] for r in made})}')
    if a.names:
        ask = {stem(x) for x in a.names}
        hit = [r for r in records if {stem(r['out']), r.get('set', '')} & ask or {stem(n) for n in r['replaces']} & ask]
        if not hit:
            die('none of these names belongs to this version')
        records = hit
    twice = [n for n, k in collections.Counter(n for r in records for n in r['replaces']).items() if k > 1]
    if twice:
        die(f'several versions of {twice}. Name the files the owner chose with --names')
    moves, skipped = [], []
    for r in records:
        name = os.path.basename(r['out'])
        spot = {folder_of(where[n]) for n in r['replaces'] if n in where and in_album(where[n])}
        if len(spot) != 1 or any(n not in where or not in_album(where[n]) for n in r['replaces']):
            skipped.append(name)                             # its sources were culled or already replaced
            continue
        folder = spot.pop()
        moves.append((r['out'], f'{folder}/{name}'))
        for n in with_companions(r['replaces'], where):
            moves.append((where[n], f'{REVIEW}/{BINS[4]}/{folder}/{n}'))
    if skipped:
        print(f'left in the preview folder, their sources are not in the album any more: {skipped}')
    if not moves:
        die('nothing to accept')
    print(f'{len(records) - len(skipped)} new versions enter the album')
    show(moves)
    if a.apply:                                              # the log only holds approvals of moves that passed every check
        check_moves(lib, moves, index, where)
        lib.approve(f'accept {a.version} ({len(records) - len(skipped)} files)', a.owner_said)
    run_moves(lib, moves, 'accept', a.apply, index)


def restore(lib, a):
    if not a.names:
        die('--names is required')
    index, where = lib.index(), lib.locate()
    names = with_companions(whole_sets(lib.names(a.names, index, where), index), where)
    moves = [(where[n], f'{folder_of(where[n])}/{n}') for n in sorted(names) if n in where and bin_of(where[n])]
    if not moves:
        die('none of these files is in a review folder')
    show(moves)
    run_moves(lib, moves, 'restore', a.apply, index)


def undo(lib, a):
    order = list(dict.fromkeys(r['batch'] for r in active_moves(lib)))
    if not order:
        die('nothing to undo')
    if a.batch and a.batch not in order:
        die(f'unknown batch {a.batch}; active: {order}')
    batches = order if a.all else [a.batch or order[-1]]
    back, problems = undo_moves(lib, set(batches), a.apply)
    print(f"{'restored' if a.apply else 'DRY RUN: would restore'} {len(back)} files from {batches}")
    for p in problems:
        print('NOT RESTORED', p)
    sys.exit(1 if problems else 0)


def status(lib, a):
    where, done, gone = lib.locate(), lib.manifest(), lib.deleted()
    count = collections.Counter()
    for p in where.values():
        count['_inbox (not organised)' if p.startswith(INBOX + '/') else f'{REVIEW}/{BINS[bin_of(p)]}' if bin_of(p) else f'album: {folder_of(p)}'] += 1
    for k in sorted(count):
        print(f'{count[k]:6}  {k}')
    missing = sorted(n for n in done if n not in where and n not in gone)
    here = sum(n in where for n in done)
    made = [n for n in where if n in lib.derived()]
    print(f'\n{len(done)} copied from the card = {here} in the library + {len(set(done) & set(gone) - set(where))} deleted with approval + {len(missing)} missing')
    print(f'{len(made)} new versions (HDR, edited, levelled) in the library, {len(where) - here - len(made)} other files')
    if missing:
        print(f'MISSING: {missing[:10]}')
        sys.exit(1)


def show_log(lib, a):
    for batch, n in collections.Counter(r['batch'] for r in active_moves(lib)).items():
        print(f'{n:5}  {batch}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('organise', 'stage', 'accept', 'restore', 'undo', 'status', 'log'))
    add_lib(ap)
    ap.add_argument('--names', nargs='+', help='files, ranges, bracket IDs or folders')
    ap.add_argument('--bin', type=int, choices=(1, 2, 3), help='review folder for --names: 1 blurred, 2 near-duplicates, 3 not sure')
    ap.add_argument('--version', help='accept: name of the folder inside _preview')
    ap.add_argument('--owner-said', help='accept: the owner\'s own words')
    ap.add_argument('--batch', help='undo: batch ID from "moves.py log"')
    ap.add_argument('--all', action='store_true', help='undo: every batch')
    ap.add_argument('--apply', action='store_true', help='really move the files')
    a = ap.parse_args()
    if a.command == 'accept' and not a.version:
        die('--version is required')
    lib = Library(a.lib)
    dict(organise=organise, stage=stage, accept=accept, restore=restore, undo=undo, status=status, log=show_log)[a.command](lib, a)


if __name__ == '__main__':
    main()
