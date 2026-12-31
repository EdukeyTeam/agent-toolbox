#!/usr/bin/env python3
"""List exactly the final files for an online album, and check afterwards that all of them arrived. Uploads nothing itself.

  upload_plan.py plan  --lib LIB --remote gphotos:     file lists in _ingest/upload plus the rclone commands (test of 3 files first)
  upload_plan.py check --lib LIB --uploaded FILE       FILE = the listing that plan's last command writes

Final files are the photos and clips in the album folders: never _review, _preview, RAW files or sidecars. One album per
folder, named like the folder; a folder with fewer than --min-album files goes into the photo library without an album,
because nobody wants albums with one photo and rclone cannot delete an album. Sets without an HDR or edit have three frames; --bracket-base-only uploads just their base frame.

Every printed command writes a log to _ingest/upload and shows rclone's own exit code. Run it as it is. Never pipe an upload:
a broken pipe kills rclone, hides the exit code and leaves an empty album.
"""
import argparse
import json
import os
import re
import shlex
import sys

from common import JPEG, VIDEO, Library, add_lib, die, ext, folder_of, in_album


def final_files(lib):
    """album folder -> file names."""
    index, where = lib.index(), lib.locate()
    setting = lib.meta('upload.json')
    base_only = False
    if os.path.exists(setting):
        with open(setting, encoding='utf-8') as f:
            base_only = json.load(f)['bracket_base_only']
    albums = {}
    for n, p in sorted(where.items()):
        if in_album(p) and ext(n) in JPEG | VIDEO and not (base_only and index.get(n, {}).get('role') not in (None, '', 'base')):
            albums.setdefault(folder_of(p), []).append(n)
    return albums


def loose_folders(lib):
    """Folders the last plan sends to the photo library without an album."""
    path = lib.meta('upload.json')
    if not os.path.exists(path):
        return set()
    with open(path, encoding='utf-8') as f:
        return set(json.load(f).get('loose', []))


def copied(lib, title):
    """Names that rclone reported as copied in the logs of this folder."""
    names = set()
    for log in (lib.meta('upload', title + '.log'), lib.meta('upload', f'test {title}.log')):
        if os.path.exists(log):
            with open(log, encoding='utf-8') as f:
                names |= {m[1] for m in (re.search(r'INFO\s*: (.+): Copied \(', line) for line in f) if m}
    return names


def missing(lib, listing):
    """Album files must be in the listing. Files without an album are in no quick listing, so rclone's upload log proves them."""
    loose = loose_folders(lib)
    with open(listing, encoding='utf-8') as f:
        there = {tuple(line.strip().strip('/').split('/')[-2:]) for line in f if line.strip()}
    gaps = []
    for folder, names in final_files(lib).items():
        title = folder.split('/')[-1]
        arrived = copied(lib, title) if folder in loose else {n for album, n in (t for t in there if len(t) == 2) if album == title}
        gaps += [f'{folder}/{n}' for n in names if n not in arrived]
    return gaps


def command(lib, title, *parts):
    """One rclone call for the shell: log to a file, print rclone's own exit code and pass it on."""
    log = lib.meta('upload', title + '.log')
    return shlex.join(['rclone', *parts, '--log-file', log, '--log-level', 'INFO']) + '; c=$?; echo "rclone exit code: $c"; (exit $c)'


def plan(lib, a):
    if not a.remote or not a.remote.endswith(':'):
        die('--remote needs the name of the rclone remote with a colon, for example gphotos:')
    with open(lib.meta('upload.json'), 'w') as f:
        json.dump(dict(bracket_base_only=a.bracket_base_only), f)
    albums, index = final_files(lib), lib.index()
    loose = sorted(f for f, names in albums.items() if len(names) < a.min_album)
    with open(lib.meta('upload.json'), 'w') as f:
        json.dump(dict(bracket_base_only=a.bracket_base_only, loose=loose), f)
    if not albums:
        die('no final files; organise first')
    titles = [f.split('/')[-1] for f in albums]
    if len(set(titles)) != len(titles):
        die('two folders have the same last name and would share one album; rename one')
    os.makedirs(lib.meta('upload'), exist_ok=True)
    def target(folder):
        return a.remote + ('upload' if folder in loose else 'album/' + folder.split('/')[-1])

    commands = []
    for folder, names in albums.items():
        title = folder.split('/')[-1]
        path = lib.meta('upload', title + '.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(names) + '\n')
        commands.append((title, len(names), command(lib, title, 'copy', lib.abs(folder), target(folder), '--transfers', '2', '--files-from-raw', path)))
    photos = [f for f, ns in albums.items() if any(ext(n) in JPEG for n in ns)] or list(albums)
    first = next((f for f in photos if f not in loose), photos[0])
    clip = next(((f, n) for f, ns in albums.items() for n in ns if ext(n) in VIDEO), None)
    names = albums[first]
    test = [n for n in names if ext(n) in JPEG][:3 if clip is None else 2]
    print('TEST FIRST, then look at the album in the browser (date, rotation, sound of the clip):')
    picked = {first: test}
    if clip:
        picked[clip[0]] = picked.get(clip[0], []) + [clip[1]]
    for folder, some in picked.items():
        if not some:
            continue
        title = folder.split('/')[-1]
        path = lib.meta('upload', f'_test {title}.txt')      # no album name starts with _, so this never replaces an album list
        with open(path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(some) + '\n')
        print('  ' + command(lib, f'test {title}', 'copy', lib.abs(folder), target(folder), '--transfers', '2', '--files-from-raw', path))
    print('\nAFTER THE OWNER SAW THE TEST:')
    for title, n, c in commands:
        print(f'  # {n} files\n  {c}')
    listing = shlex.join(['rclone', 'lsf', '-R', '--files-only', f'{a.remote}album'])
    if loose:
        print(f'\nWITHOUT AN ALBUM (fewer than {a.min_album} files): ' + ', '.join(loose))
    listing += f' > {shlex.quote(lib.meta("uploaded.txt"))}'
    print(f'\nCHECK:\n  {listing}; c=$?; echo "rclone exit code: $c"; (exit $c)')
    print('\nRun every command exactly as printed and never pipe it. Go on only after "rclone exit code: 0"; otherwise read the log in\n  ' + lib.meta('upload'))
    sets = {index[n]['bracket'] for ns in albums.values() for n in ns if index.get(n, {}).get('bracket')}
    if sets and not a.bracket_base_only:
        print(f'\nASK THE OWNER: {len(sets)} brackets have no HDR or edit, so three similar frames each will be uploaded. --bracket-base-only uploads one.')


def check(lib, a):
    if not a.uploaded:
        die('--uploaded FILE is needed')
    gaps, total = missing(lib, a.uploaded), sum(map(len, final_files(lib).values()))
    print(f'{total - len(gaps)} of {total} final files are in the listing')
    if gaps:
        print('NOT UPLOADED:', *gaps[:20], sep='\n  ')
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('plan', 'check'))
    add_lib(ap)
    ap.add_argument('--remote', help='rclone remote with its colon')
    ap.add_argument('--bracket-base-only', action='store_true')
    ap.add_argument('--min-album', type=int, default=5, metavar='N', help='folders with fewer files get no album (default 5; 0 = always an album)')
    ap.add_argument('--uploaded', metavar='FILE')
    a = ap.parse_args()
    (plan if a.command == 'plan' else check)(Library(a.lib), a)


if __name__ == '__main__':
    main()
