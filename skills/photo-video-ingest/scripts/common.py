"""Shared library layout, logs and the only function that moves files. Standard library only.

Layout inside the library folder:
  _ingest/   state: manifest, index, plans, logs, sheets      _inbox/    verified copies, not organised yet
  _review/   four numbered folders the owner looks through    _preview/  new versions waiting for the owner's yes
  anything else = album folders
"""
import csv
import hashlib
import json
import os
import re
import sys
import time

META, INBOX, REVIEW, PREVIEW = '_ingest', '_inbox', '_review', '_preview'
BINS = {
    1: '1 blurred, shaken or black',
    2: '2 near-duplicates (a better one was kept)',
    3: '3 not sure - please decide',
    4: '4 replaced by HDR or levelled version',
}
JPEG = {'.jpg', '.jpeg'}
RAW = {'.arw', '.cr2', '.cr3', '.nef', '.dng', '.raf', '.orf', '.rw2', '.heic', '.hif'}
VIDEO = {'.mp4', '.mov', '.mts', '.m4v'}
SIDECAR = {'.xml', '.xmp'}
MEDIA = JPEG | RAW | VIDEO | SIDECAR


def die(message, code=2):
    print(f'REFUSED: {message}', file=sys.stderr)
    sys.exit(code)


def ext(name):
    return os.path.splitext(name)[1].lower()


def stem(name):
    return os.path.splitext(os.path.basename(name))[0]


def number(name):
    """The camera's file counter: the last run of digits in the name."""
    runs = re.findall(r'\d+', stem(name))
    return int(runs[-1]) if runs else 0


def sha256(path, cold=False):
    """cold=True asks the system to drop its cached copy first, so the disk itself is read (Linux only)."""
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        if cold and hasattr(os, 'posix_fadvise'):
            os.fsync(f.fileno())
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        for block in iter(lambda: f.read(8 << 20), b''):
            h.update(block)
    return h.hexdigest()


def read_jsonl(path):
    rows = []
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            for n, line in enumerate(f, 1):
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:      # a run that was cut off leaves one half-written line
                        print(f'warning: {os.path.basename(path)} line {n} is damaged and was ignored', file=sys.stderr)
    return rows


def append_jsonl(path, row):
    """One line, on disk before the caller continues."""
    cut = b''
    if os.path.exists(path) and os.path.getsize(path):
        with open(path, 'rb') as f:
            f.seek(-1, os.SEEK_END)
            cut = b'' if f.read(1) == b'\n' else b'\n'
    with open(path, 'ab') as f:
        f.write(cut + json.dumps(row, ensure_ascii=False).encode() + b'\n')
        f.flush()
        os.fsync(f.fileno())


def read_csv(path):
    with open(path, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def write_csv(path, columns, rows):
    tmp = path + '.tmp'
    with open(tmp, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, columns, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def add_lib(parser):
    parser.add_argument('--lib', required=True, help='library folder (the one that holds _ingest)')


class Library:
    def __init__(self, root, create=False):
        self.root = os.path.abspath(os.path.expanduser(root))
        if create:
            os.makedirs(self.meta(), exist_ok=True)
        elif not os.path.isdir(self.meta()):
            die(f'{self.root} has no {META} folder. Check --lib; copy_card.py --apply creates it')

    def meta(self, *parts):
        return os.path.join(self.root, META, *parts)

    def abs(self, rel):
        return os.path.join(self.root, *rel.split('/'))

    def locate(self):
        """name -> path relative to the library, for every media file outside _ingest and _preview."""
        where, twice = {}, []
        for folder, dirs, files in os.walk(self.root):
            if folder == self.root:
                dirs[:] = [d for d in dirs if d not in (META, PREVIEW)]
            dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
            for name in files:
                if name.startswith('.') or ext(name) not in MEDIA:
                    continue
                rel = os.path.relpath(os.path.join(folder, name), self.root).replace(os.sep, '/')
                if name in where:
                    twice.append(f'{where[name]} and {rel}')
                where[name] = rel
        if twice:
            die(f'{len(twice)} file names exist twice in the library, so a decision could hit the wrong photo: {twice[:3]}')
        return where

    def index(self):
        path = self.meta('index.csv')
        if not os.path.exists(path):
            die('no index yet. Run index.py first')
        return {r['name']: r for r in read_csv(path)}

    def manifest(self):
        return {r['name']: r for r in read_jsonl(self.meta('manifest.jsonl')) if r.get('status') == 'OK'}

    def deleted(self):
        return {r['name']: r for r in read_jsonl(self.meta('deletions.jsonl'))}

    def derived(self):
        """output name -> record of every HDR, edited or levelled file the scripts made (the newest version wins)."""
        return {os.path.basename(r['out']): r for r in read_jsonl(self.meta('derived.jsonl'))}

    def approve(self, what, words):
        if not words or len(words.strip()) < 2:
            die('--owner-said needs the owner\'s own words. Ask the owner; never answer for them')
        append_jsonl(self.meta('approvals.jsonl'), dict(ts=now(), what=what, owner_said=words))

    def names(self, lines, index=None, where=None):
        """Expand file names, stems, ranges (A..B), bracket IDs and folders to file names. Unknown entries stop the run."""
        index = self.index() if index is None else index
        where = self.locate() if where is None else where
        known = set(index) | set(where)
        out, unknown = set(), []
        for line in lines:
            line = line.split('#')[0].strip().rstrip('/')
            if not line:
                continue
            if '..' in line:
                a, b = (stem(x.strip()) for x in line.split('..', 1))
                head = re.sub(r'\d+$', '', a)
                lo, hi = number(a), number(b)
                hit = {n for n in known if re.sub(r'\d+$', '', stem(n)) == head and lo <= number(n) <= hi}
            else:
                hit = {n for n in known if n == line or stem(n) == line}
                hit |= {n for n, r in index.items() if r.get('bracket') == line or r.get('session') == line}
                hit |= {n for n, p in where.items() if folder_of(p) == line or os.path.dirname(p) == line}
            if hit:
                out |= hit
            else:
                unknown.append(line)
        if unknown:
            die(f'these entries match no file: {unknown[:5]}')
        return out

    def owner_kept(self, index=None, where=None):
        path = self.meta('owner-kept.txt')
        if not os.path.exists(path):
            return set()
        with open(path, encoding='utf-8') as f:
            return self.names(f.read().splitlines(), index, where)


def folder_of(rel):
    """Album folder of a file, also while it sits in a review folder. '' for the inbox."""
    parts = rel.split('/')[:-1]
    if parts and parts[0] == REVIEW:
        parts = parts[2:]
    elif parts and parts[0] == INBOX:
        parts = []
    return '/'.join(parts)


def bin_of(rel):
    """1-4 for a file in a review folder, else 0."""
    parts = rel.split('/')
    if parts[0] != REVIEW:
        return 0
    return next((k for k, v in BINS.items() if len(parts) > 1 and parts[1] == v), 0)


def in_album(rel):
    return rel.split('/')[0] not in (REVIEW, INBOX)


def brackets(index):
    sets = {}
    for n, r in index.items():
        if r.get('bracket'):
            sets.setdefault(r['bracket'], []).append(n)
    return {k: sorted(v, key=lambda n: int(index[n]['seq'] or 0)) for k, v in sets.items()}


def with_companions(names, where):
    """Add RAW files and sidecars that belong to a photo or clip (same name, or the clip's name plus M01)."""
    owner = {}
    for n in where:
        if ext(n) in RAW | SIDECAR:
            s = re.sub(r'M\d\d$', '', stem(n)) if ext(n) in SIDECAR else stem(n)
            owner.setdefault(s, []).append(n)
    return set(names) | {c for n in names for c in owner.get(stem(n), []) if n in where}


def drop_unrecorded(lib, outs):
    """Remove new versions without a record in derived.jsonl: a stopped run left them, and the same command makes them again."""
    known = {r['out'] for r in read_jsonl(lib.meta('derived.jsonl'))}
    for out in outs:
        if out not in known and os.path.isfile(lib.abs(out)):
            os.remove(lib.abs(out))
            print(f'{out} was left by a stopped run and is made again')


# ---------------------------------------------------------------- moving files
def active_moves(lib):
    """Logged moves that were not undone, oldest first."""
    log = read_jsonl(lib.meta('moves.jsonl'))
    undone = {r['undo_of'] for r in log if 'undo_of' in r}
    return [r for r in log if 'undo_of' not in r and r['id'] not in undone]


def check_moves(lib, moves, index, at, protected=()):
    """Every rule that keeps photos safe, checked before the first file moves."""
    if len({s for s, _ in moves}) != len(moves) or len({d.casefold() for _, d in moves}) != len(moves):
        die('two moves use the same source or the same target')
    device = os.stat(lib.root).st_dev
    for s, d in moves:
        if not os.path.isfile(lib.abs(s)):
            die(f'{s} is not there any more')
        if os.path.lexists(lib.abs(d)):
            die(f'{d} already exists; nothing is ever overwritten')
        if os.stat(lib.abs(s)).st_dev != device:
            die(f'{s} is on another disk; moves are renames inside one disk')
        if os.path.basename(s) in protected and bin_of(d) in (1, 2, 3):
            die(f'{os.path.basename(s)} survived the owner\'s own culling and is never judged again')
    here = {os.path.basename(s): d for s, d in moves}
    for b, members in brackets(index).items():
        if any(n in here for n in members):
            before = {os.path.dirname(at[n]) for n in members if n in at}
            after = {os.path.dirname(here.get(n, at.get(n, ''))) for n in members if n in at}
            if len(before) == 1 and len(after) > 1:
                die(f'this would split bracket {b} ({", ".join(members)}); its frames always move together')


def run_moves(lib, moves, kind, apply, index, protected=()):
    """moves: [(from, to)] relative to the library. Checks all, logs each one, then renames. Returns the batch name."""
    check_moves(lib, moves, index, lib.locate(), protected)
    if not apply:
        print(f'\nDRY RUN: {len(moves)} files would move, nothing changed. Add --apply to do it.')
        return None
    log = read_jsonl(lib.meta('moves.jsonl'))
    n = max([r['id'] for r in log], default=0)
    batch = f"{max([int(r['batch'].split('-')[0]) for r in log], default=0) + 1:03d}-{kind}"
    for s, d in moves:
        n += 1
        _rename(lib, dict(id=n, batch=batch, ts=now(), src=s, dst=d, size=os.path.getsize(lib.abs(s))))
    clean(lib, {os.path.dirname(s) for s, _ in moves})
    print(f'\nMOVED {len(moves)} files. Undo with: moves.py undo --lib "{lib.root}" --batch {batch} --apply')
    return batch


def _rename(lib, record):
    a, b = lib.abs(record['src']), lib.abs(record['dst'])
    os.makedirs(os.path.dirname(b), exist_ok=True)
    append_jsonl(lib.meta('moves.jsonl'), record)           # first the log, then the move: a crash can be undone
    if os.path.lexists(b):
        die(f"{record['dst']} appeared during the run; stopped before touching it", 1)
    os.rename(a, b)
    if os.path.getsize(b) != record['size']:
        die(f"{record['dst']} changed size during the move", 1)


def clean(lib, folders):
    """Remove folders that a move left empty (never the library itself)."""
    for rel in sorted(folders, key=len, reverse=True):
        while rel:
            try:
                os.rmdir(lib.abs(rel))
            except OSError:
                break
            rel = os.path.dirname(rel)


def undo_moves(lib, batches, apply):
    """Undo whole batches, newest first. Returns (restored, problems)."""
    active = active_moves(lib)
    todo = [r for r in reversed(active) if r['batch'] in batches]
    newer = {r['src'] for r in active if r['batch'] not in batches}
    gone = lib.deleted()
    back, problems = [], []
    freed = set()
    for r in todo:
        name = os.path.basename(r['dst'])
        there = os.path.lexists(lib.abs(r['dst'])) or r['dst'] in freed
        if r['dst'] in newer and not there:
            die(f"{name} was moved again later; undo the newer batch first (moves.py log shows them)")
        if not there and os.path.lexists(lib.abs(r['src'])):
            continue                                         # logged, but the run stopped before the rename
        if not there:
            problems.append(f"{name}: {'deleted with approval' if name in gone else 'not where the log says; moved or deleted by hand'}")
        elif os.path.lexists(lib.abs(r['src'])) and r['src'] not in {x['dst'] for x in back}:
            problems.append(f"{name}: {r['src']} is occupied, left in place")
        else:
            back.append(r)
            freed.add(r['src'])
    if apply:
        n = max([r['id'] for r in read_jsonl(lib.meta('moves.jsonl'))], default=0)
        for r in back:
            n += 1
            _rename(lib, dict(id=n, undo_of=r['id'], batch=r['batch'], ts=now(), src=r['dst'], dst=r['src'], size=os.path.getsize(lib.abs(r['dst']))))
        clean(lib, {os.path.dirname(r['dst']) for r in back})
    return back, problems
