#!/usr/bin/env python3
"""Stabilise clips with Gyroflow, put versions side by side, measure the shake that is left, find lost focus.

  video.py stabilise --lib LIB --clip C0001.MP4 --version video-v1 --methods gyro [both optical lock]     one new file per method
  video.py compare   --clip C0001.MP4 --versions a.mp4 b.mp4 --out grid.mp4            original first, labelled, with sound
  video.py measure   --clip C0001.MP4 --versions a.mp4 b.mp4                           leftover shake and roll, smaller is steadier
  video.py focus     --clip C0001.MP4                                                  times where focus was lost (a proposal)

Methods: gyro = gyro data, zoom limit 112 %; both = gyro plus image tracking; optical = image tracking only (try it when the
camera stood on something that moves, such as a boat); lock = gyro plus horizon lock, zoom limit 118 % (tilted clips).
New files go to LIB/_preview/<version>; moves.py accept puts the one the owner chose into the album. For a clip outside a library
use --out FOLDER instead of --lib and --version. Clips are never changed. Needs ffmpeg and ffprobe; stabilise also needs Gyroflow 1.7 or newer (--gyroflow PATH, or the
environment variable GYROFLOW). Existing output files are never overwritten.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from common import PREVIEW, Library, append_jsonl, die, folder_of, now, sha256, stem

METHODS = {                                                  # zoom limit in %, horizon lock in %, extra arguments
    'gyro': (112., 0., []),
    'both': (112., 0., ['--optical-correction', '50']),
    'optical': (112., 0., ['--ignore-file-motion', '--optical-tracking', 'dis']),
    'lock': (118., 100., []),
}


def probe(path):
    """Displayed width and height (rotation applied), frames per second, seconds."""
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                        'stream=width,height,avg_frame_rate:stream_side_data=rotation:format=duration', '-of', 'json', path], capture_output=True, text=True)
    d = json.loads(r.stdout or '{}')
    if not d.get('streams'):
        die(f'not a readable clip: {path}')
    s = d['streams'][0]
    turn = next((int(float(x['rotation'])) for x in s.get('side_data_list', []) if 'rotation' in x), 0)
    w, h = (s['height'], s['width']) if turn % 180 else (s['width'], s['height'])
    a, b = s['avg_frame_rate'].split('/')
    return w, h, float(a) / float(b or 1), float(d.get('format', {}).get('duration', 0))


def new_file(path):
    if os.path.lexists(path):
        die(f'{path} already exists')
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)


def stabilise(a, lib):
    tool = a.gyroflow or os.environ.get('GYROFLOW') or shutil.which('gyroflow')
    if not tool and not a.dry_run:
        die('Gyroflow not found. Install the official release (https://github.com/gyroflow/gyroflow/releases) and pass --gyroflow PATH')
    folder = a.out or lib.abs(f'{PREVIEW}/{a.version}/{folder_of(lib.locate()[os.path.basename(a.clip)])}')
    w, h, _, _ = probe(a.clip)
    scale = min(1., a.long_edge / max(w, h))
    w, h = (int(round(v * scale / 2)) * 2 for v in (w, h))
    failed = []
    for m in a.methods:
        zoom, lock, extra = METHODS[m]
        out = os.path.abspath(os.path.join(folder, f'{stem(a.clip)}_{m}.mp4'))
        if "'" in out:                                       # Gyroflow turns every ' in its settings into "
            die(f"Gyroflow cannot write to a path with an apostrophe: {out}")
        new_file(out)
        with tempfile.TemporaryDirectory() as tmp:
            preset = os.path.join(tmp, 'preset.gyroflow')
            stab = dict(max_zoom=zoom, adaptive_zoom_window=4.0)
            if lock:
                stab.update(horizon_lock_amount=lock, horizon_lock_roll=0.0)
            with open(preset, 'w') as f:
                json.dump(dict(version=2, stabilization=stab), f)
            settings = dict(codec=a.codec, use_gpu=not a.cpu, audio_codec='AAC', output_width=w, output_height=h, output_path=out)
            if a.bitrate:
                settings['bitrate'] = a.bitrate
            cmd = [tool or 'gyroflow', os.path.abspath(a.clip), '-f', '--preset', preset, *extra, '-p', json.dumps(settings)]
            if a.dry_run:
                print(' '.join(cmd))
                continue
            r = subprocess.run(cmd, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'}, capture_output=True, text=True)
        if r.returncode or not os.path.exists(out) or not os.path.getsize(out):
            failed.append(m)
            print(f'{m}: FAILED (exit {r.returncode})\n{(r.stdout + r.stderr)[-1500:]}')
        else:
            shutil.copystat(a.clip, out)                     # keep the file date
            if lib:
                name = os.path.basename(a.clip)
                append_jsonl(lib.meta('derived.jsonl'), dict(ts=now(), kind='video', version=a.version, set=stem(name), out=os.path.relpath(out, lib.root).replace(os.sep, '/'),
                                                              replaces=[name], sha256=sha256(out), report=dict(method=m)))
            print(f'{m}: {out}  {w}x{h}')
    return 1 if failed else 0


def text_png(path, text, width):
    size = max(18, width // 32)
    font = ImageFont.load_default(size)
    im = Image.new('RGBA', (int(font.getlength(text)) + 20, size + 16), (0, 0, 0, 150))
    ImageDraw.Draw(im).text((10, 5), text, fill='white', font=font)
    im.save(path)


def compare(a):
    clips = [a.clip, *a.versions]
    if not 2 <= len(clips) <= 4:
        die('compare takes one to three versions')
    new_file(a.out)
    w, h, _, _ = probe(a.clip)
    k = 540 / min(w, h)
    w, h = (int(round(v * k / 2)) * 2 for v in (w, h))
    cut = ([] if a.start is None else ['-ss', str(a.start)]) + ([] if a.seconds is None else ['-t', str(a.seconds)])
    with tempfile.TemporaryDirectory() as tmp:
        inputs, graph = [], []
        for i, c in enumerate(clips):
            inputs += [*cut, '-i', c]
        for i, c in enumerate(clips):
            png = os.path.join(tmp, f'{i}.png')
            text_png(png, f"{i + 1} {'ORIGINAL' if i == 0 else stem(c)}", w)
            inputs += ['-i', png]
            graph.append(f'[{i}:v]scale={w}:{h},setsar=1,fps=25[s{i}];[s{i}][{len(clips) + i}:v]overlay=12:12[v{i}]')
        pads = ''.join(f'[v{i}]' for i in range(len(clips)))
        cols = 2 if len(clips) == 4 else len(clips)
        layout = '|'.join(f'{(i % cols) * w}_{(i // cols) * h}' for i in range(len(clips)))
        graph.append(f'{pads}xstack=inputs={len(clips)}:layout={layout}:shortest=1,format=yuv420p[out]')
        r = subprocess.run(['ffmpeg', '-v', 'error', '-n', *inputs, '-filter_complex', ';'.join(graph), '-map', '[out]', '-map', '0:a?', '-c:a', 'aac',
                            '-c:v', 'libx264', '-crf', '22', '-preset', 'veryfast', '-shortest', '-movflags', '+faststart', a.out], capture_output=True, text=True)
    if r.returncode:
        die(f'ffmpeg failed: {r.stderr[-800:]}', 1)
    print(f'{a.out}\nLet the owner watch this before any number decides.')


def grey_frames(path, long_edge, start=None, seconds=None):
    """Decoded small grey frames, upright."""
    w, h, _, _ = probe(path)
    k = long_edge / max(w, h)
    w, h = (max(2, int(round(v * k / 2)) * 2) for v in (w, h))
    cut = ([] if start is None else ['-ss', str(start)]) + ([] if seconds is None else ['-t', str(seconds)])
    p = subprocess.Popen(['ffmpeg', '-v', 'error', *cut, '-i', path, '-an', '-vf', f'scale={w}:{h}:flags=area,format=gray', '-f', 'rawvideo', '-'], stdout=subprocess.PIPE)
    while True:
        b = p.stdout.read(w * h)
        if len(b) < w * h:
            break
        yield np.frombuffer(b, np.uint8).reshape(h, w)
    p.stdout.close()
    p.wait()


def shake(path, start, seconds):
    """Leftover shake in pixels of a 3840 px wide frame, and roll in degrees: camera path minus its 1-second average."""
    fps = probe(path)[2]
    prev, steps, lost = None, [], 0
    for g in grey_frames(path, 480, start, seconds):
        if prev is not None:
            h, w = g.shape
            k, A = cv2.goodFeaturesToTrack(prev, 250, .01, 8), None
            if k is not None and len(k) > 12:
                t, st, _ = cv2.calcOpticalFlowPyrLK(prev, g, k, None)
                ok = st.ravel() == 1
                if ok.sum() > 12:
                    A, _ = cv2.estimateAffinePartial2D(k[ok], t[ok], ransacReprojThreshold=1)
            if A is None:
                lost += 1
            else:
                cx, cy = w / 2, h / 2
                steps.append((A[0, 2] + A[0, 0] * cx + A[0, 1] * cy - cx, A[1, 2] + A[1, 0] * cx + A[1, 1] * cy - cy, np.degrees(np.arctan2(A[1, 0], A[0, 0]))))
        prev = g
    n = max(3, int(fps) | 1)
    if len(steps) < 2 * n:
        return None
    path_ = np.cumsum(np.array(steps), 0)
    rest = [(p - np.convolve(np.pad(p, n // 2, 'edge'), np.ones(n) / n, 'valid')).std() for p in path_.T]
    return float(np.hypot(rest[0], rest[1]) / 480 * 3840), float(rest[2]), lost


def measure(a):
    clips = [a.clip, *a.versions]
    with ThreadPoolExecutor(2) as pool:
        for c, r in zip(clips, pool.map(lambda c: shake(c, a.start, a.seconds or 20), clips)):
            print(f'{stem(c):32} ' + ('too short or nothing to track' if r is None else f'shake {r[0]:6.1f} px   roll {r[1]:.2f} deg' + (f'   ({r[2]} frames without tracking)' if r[2] else '')))
    print('People who fill the picture and move are counted as camera shake. The owner decides by watching.')


def focus(a):
    """Fine detail of each frame against the rolling median of the same clip; a sharp pan blurs one direction only."""
    fps = probe(a.clip)[2]
    e, lean = [], []
    for g in grey_frames(a.clip, 480):
        g = g.astype(np.float32)
        m = float(g.mean()) + 1
        gx, gy = (float((cv2.Sobel(g, cv2.CV_32F, *d, ksize=3) ** 2).mean()) for d in ((1, 0), (0, 1)))
        e.append(float((cv2.Laplacian(g, cv2.CV_32F) ** 2).mean()) / (m * m))
        lean.append(min(gx, gy) / (max(gx, gy) + 1e-6))
    if len(e) < 10:
        die('clip too short')
    e, lean = np.array(e), np.array(lean)
    half = min(50, max(5, len(e) // 8))
    pad = np.pad(e, half, mode='edge')
    # the clip's own good level matters too: a long soft part would otherwise become its own normal
    base = np.maximum(np.array([np.median(pad[i:i + 2 * half + 1]) for i in range(len(e))]), .5 * np.percentile(e, 75))
    ratio, soft, start, n = e / np.maximum(base, 1e-9), False, 0, 0
    for i, r in enumerate(np.append(ratio, 9.)):
        if not soft and r < .5:
            soft, start = True, i
        elif soft and r > .7:
            soft = False
            if i - start >= 3:
                n += 1
                print(f'{start / fps:7.1f} - {i / fps:.1f} s   detail {ratio[start:i].min():.0%} of normal   {"fast pan?" if np.median(lean[start:i]) < .35 else "focus lost?"}')
    print(f'{n} soft parts in {len(e) / fps:.0f} s. Watch them before cutting anything; keep every sharp part, not only the longest.')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('stabilise', 'compare', 'measure', 'focus'))
    ap.add_argument('--clip', required=True, help='the original clip: a path, or its name with --lib')
    ap.add_argument('--lib', help='library folder (the one that holds _ingest)')
    ap.add_argument('--version', help='stabilise: name of the new folder inside _preview, for example video-v1')
    ap.add_argument('--versions', nargs='+', default=[], help='stabilised files')
    ap.add_argument('--out', help='compare: new .mp4 file; stabilise without --lib: folder')
    ap.add_argument('--methods', nargs='+', choices=list(METHODS), default=['gyro'])
    ap.add_argument('--gyroflow', help='path of the Gyroflow program')
    ap.add_argument('--long-edge', type=int, default=3840, help='output size (default 3840; 1920 for a quick test)')
    ap.add_argument('--codec', default='H.264/AVC')
    ap.add_argument('--bitrate', type=int, help='Mbit/s')
    ap.add_argument('--cpu', action='store_true', help='encode without the graphics card')
    ap.add_argument('--start', type=float, help='compare, measure: start in seconds')
    ap.add_argument('--seconds', type=float, help='compare, measure: length')
    ap.add_argument('--dry-run', action='store_true', help='stabilise: only print the commands')
    a = ap.parse_args()
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        die('ffmpeg and ffprobe are needed')
    lib = Library(a.lib) if a.lib else None
    if lib:
        where = lib.locate()
        if a.clip not in where and stem(a.clip) == a.clip:
            a.clip = next((n for n in where if stem(n) == a.clip), a.clip)
        if a.clip not in where:
            die(f'no clip with the name {a.clip} in the library')
        a.clip = lib.abs(where[a.clip])
    for c in [a.clip, *a.versions]:
        if not os.path.isfile(c):
            die(f'no such file: {c}')
    if a.command == 'compare' and not a.out:
        die('--out is needed')
    if a.command == 'stabilise' and not a.out and not (lib and a.version):
        die('--lib and --version are needed (or --out for a clip outside a library)')
    if a.command == 'stabilise' and lib and (a.out or not a.version or '/' in a.version):
        die('with --lib use --version NAME, without --out')
    if a.command in ('compare', 'measure') and not a.versions:
        die('--versions is needed')
    if a.command == 'stabilise':
        return stabilise(a, lib)
    return dict(compare=compare, measure=measure, focus=focus)[a.command](a)


if __name__ == '__main__':
    sys.exit(main())
