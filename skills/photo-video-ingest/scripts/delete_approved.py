#!/usr/bin/env python3
"""Delete review photos the owner approved. The only script that deletes, and only inside LIB/_review.

  1. delete_approved.py list --lib LIB --bins 1 2 4
       writes _ingest/delete-list.csv with a hash per file. The owner looks through these folders and takes out what stays.
  2. delete_approved.py run --lib LIB --copy-at CARD --uploaded uploaded.txt
       dry run: every listed file must be unchanged, still in _review, and have an identical copy under --copy-at
  3. the same with --apply --plan HASH --owner-said "..."

--uploaded is the saved output of `rclone lsf -R --files-only REMOTE:album`; every photo and clip in the album folders must
be in it. Use --not-uploading when the owner does not want an upload, --last-copy when the owner knows no other copy exists.
"""
import argparse
import hashlib
import os
import sys

from common import REVIEW, Library, add_lib, append_jsonl, bin_of, brackets, die, now, read_csv, sha256, write_csv
from upload_plan import missing


def make_list(lib, a):
    where = lib.locate()
    rows = [dict(path=p, sha256=sha256(lib.abs(p)), size=os.path.getsize(lib.abs(p))) for n, p in sorted(where.items()) if bin_of(p) in a.bins]
    if not rows:
        die('these review folders are empty')
    write_csv(lib.meta('delete-list.csv'), ('path', 'sha256', 'size'), rows)
    print(f"{len(rows)} files, {sum(r['size'] for r in rows) / 2**30:.2f} GiB -> {lib.meta('delete-list.csv')}")
    print('Show the owner these folders (not only this list) and ask for a clear yes.')


def check(lib, a, rows):
    problems, plan = [], []
    done = {r['sha256'] for r in lib.manifest().values()}
    made = lib.derived()
    copies = {}
    for d in a.copy_at or []:
        for folder, _, names in os.walk(d):
            for n in names:
                c = os.path.join(folder, n)
                if not os.path.islink(c):
                    copies.setdefault(n.upper(), []).append(c)
    source = {n: os.path.basename(r['src']) for n, r in lib.manifest().items()}
    for r in rows:
        name, path = os.path.basename(r['path']), lib.abs(r['path'])
        if not r['path'].startswith(REVIEW + '/') or '..' in r['path'].split('/') or not bin_of(r['path']):
            problems.append(f'{name}: not in a review folder')
        elif not os.path.isfile(path) or os.path.islink(path):
            problems.append(f'{name}: not there any more. If the owner took it out, make a new list')
        elif sha256(path) != r['sha256']:
            problems.append(f'{name}: changed after the list was made')
        elif r['sha256'] not in done and name not in made:
            problems.append(f'{name}: unknown file, not copied or made by these scripts')
        elif name in made:
            plan.append((r, 'made by the scripts, can be made again'))
        else:
            twin = next((c for c in copies.get(source[name].upper(), []) if not os.path.samefile(c, path) and sha256(c) == r['sha256']), None)
            if twin or a.last_copy:
                plan.append((r, twin or 'LAST COPY'))
            else:
                problems.append(f'{name}: no identical copy under --copy-at')
    return plan, problems


def upload_gaps(lib, a):
    """Final album files that are not in the saved album listing."""
    if a.not_uploading:
        return []
    if not a.uploaded:
        die('--uploaded FILE is needed: verify the upload before anything is deleted (or --not-uploading)')
    return missing(lib, a.uploaded)


def run(lib, a):
    path = lib.meta('delete-list.csv')
    if not os.path.exists(path):
        die('no delete-list.csv; use "list" first')
    if not a.copy_at and not a.last_copy:
        die('--copy-at CARD_OR_ARCHIVE is needed (or --last-copy)')
    rows, where = read_csv(path), lib.locate()
    gaps = upload_gaps(lib, a)
    if gaps:
        die(f'{len(gaps)} album files are not uploaded yet: {gaps[:5]}')
    plan, problems = check(lib, a, rows)
    listed = {os.path.basename(r['path']) for r in rows}
    for b, members in brackets(lib.index()).items():
        rest = [n for n in members if n in where and n not in listed]
        if rest and len(rest) < len([n for n in members if n in where]):
            problems.append(f'bracket {b}: only a part of it is on the list')
    h = hashlib.sha256('\n'.join(f"{r['path']}\t{r['sha256']}\t{c == 'LAST COPY'}" for r, c in plan).encode()).hexdigest()[:16]
    print(f"{len(plan)} files can be deleted, {sum(int(r['size']) for r, _ in plan) / 2**30:.2f} GiB, {sum(c == 'LAST COPY' for _, c in plan)} without another copy")
    if problems:
        print('\n'.join(problems[:20]))
        die(f'{len(problems)} problems, nothing deleted')
    if not a.apply:
        print(f'\nDRY RUN: nothing deleted. After the owner\'s yes: --apply --plan {h} --owner-said "..."')
        return
    if a.plan != h:
        die(f'the plan changed (approved {a.plan}, now {h}); show it again')
    lib.approve(f'delete {len(plan)} files, plan {h}', a.owner_said)
    for r, c in plan:
        append_jsonl(lib.meta('deletions.jsonl'), dict(ts=now(), plan=h, name=os.path.basename(r['path']), path=r['path'], sha256=r['sha256'], other_copy=c))
        os.remove(lib.abs(r['path']))
    print(f'DELETED {len(plan)} files. Log: {lib.meta("deletions.jsonl")}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('list', 'run'))
    add_lib(ap)
    ap.add_argument('--bins', type=int, nargs='+', choices=(1, 2, 3, 4), help='list: review folders the owner approved')
    ap.add_argument('--copy-at', action='append', help='card or archive that still holds the originals; repeatable')
    ap.add_argument('--last-copy', action='store_true')
    ap.add_argument('--uploaded', metavar='FILE')
    ap.add_argument('--not-uploading', action='store_true')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--plan', help='hash printed by the dry run')
    ap.add_argument('--owner-said', help='the owner\'s own words')
    a = ap.parse_args()
    if a.command == 'list' and not a.bins:
        die('--bins is required')
    (make_list if a.command == 'list' else run)(Library(a.lib), a)


if __name__ == '__main__':
    sys.exit(main())
