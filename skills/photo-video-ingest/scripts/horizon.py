#!/usr/bin/env python3
"""Find tilted photos, let a vision model or the owner name the line that is truly level, then write levelled copies.

  horizon.py propose --lib LIB [--folder "ALBUM FOLDER"]   candidate lines A, B, C ... V on sheets, table in _ingest/horizon.csv
  horizon.py render  --lib LIB --version level-v1          levelled copies in _preview/level-v1 and before/after sheets

Between the two steps fill the column "decision" of horizon.csv for every photo with action "ask":
  A, B, C ...  this line is level in reality (open sea, a far waterline)      V  true verticals (buildings, masts of the camera's own view)
  none         no line can be trusted, or the tilt is wanted                  a number, for example -1.4 = turn by this angle
Positive angles turn the photo clockwise. Ship hulls, handrails, waves and receding shores are NOT level: answer none.
The photos themselves are never changed; moves.py accept puts the levelled copies into the album.
"""
import argparse
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

os.environ.setdefault('OPENCV_LOG_LEVEL', 'ERROR')           # hides a harmless face-model warning per photo
import cv2
import numpy as np

from common import JPEG, PREVIEW, Library, add_lib, append_jsonl, die, drop_unrecorded, ext, folder_of, in_album, now, read_csv, read_jsonl, sha256, stem, write_csv
from imaging import check_model, detect_faces, fit, label, load, save_sheets, write_jpeg

AUTO = .85          # corrections below this confidence become questions: 0.7 looked fine while tuning and failed on unseen photos
COLOURS = [(80, 80, 255), (80, 220, 80), (255, 160, 60), (60, 220, 255), (255, 80, 220), (220, 220, 80)]
COLUMNS = 'name action decision angle lines cue confidence reason by'.split()

IGNORE = 0.4        # below this nobody sees the tilt and measurement noise is about 0.2-0.3
SHORE_MIN = 2.0     # a waterline h below the eye at distance d sits h/d under the horizon: depth alone can fake about 1 degree
W = 900             # working width of the long edge



def faces(im):
    """Face boxes (x, y, w, h) in full-size pixels."""
    return [tuple(float(v) for v in f[:4]) for f in detect_faces(im)]


def prepare(im):
    h, w = im.shape[:2]
    r = W / max(h, w)
    s = cv2.resize(im, None, fx=r, fy=r, interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(s, cv2.COLOR_BGR2LAB).astype(np.float32)
    L = lab[..., 0]
    lo, hi = np.percentile(L, 2), np.percentile(L, 98)
    lab[..., 0] = np.clip((L - lo) / max(hi - lo, 30) * 200, 0, 255)   # dark photos behave like bright ones
    return cv2.GaussianBlur(lab, (0, 0), 1.2), r


def person_mask(shape, fs, r):
    """1 where a detected person probably is: lines there say nothing about level."""
    m = np.zeros(shape, np.uint8)
    for x, y, w, h in fs:
        x, y, w, h = x * r, y * r, w * r, h * r
        cv2.rectangle(m, (int(x - .5 * w), int(y - .6 * h)), (int(x + 1.5 * w), int(y + 1.3 * h)), 1, -1)
        cv2.rectangle(m, (int(x - 1.2 * w), int(y + 1.2 * h)), (int(x + 2.2 * w), shape[0]), 1, -1)
    return m


def waterlines(lab, mask, k=6):
    """Candidate long straight near-horizontal edges, strongest first."""
    h, w = lab.shape[:2]
    d = np.zeros_like(lab)
    d[2:-2] = cv2.blur(lab, (7, 1))[4:] - cv2.blur(lab, (7, 1))[:-4]
    free = 1 - mask.astype(np.float32)
    # signed, saturated edge response: a line is a run of columns with the same contrast direction
    maps = [np.clip(d[..., 0] / 25, -1, 1) * free, np.clip(d[..., 2] / 8, -1, 1) * free]
    small = [cv2.resize(m, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA) for m in maps]
    hs, ws = small[0].shape
    peaks = []
    for a in np.arange(-25, 25.01, .5):
        M = cv2.getRotationMatrix2D((ws / 2, hs / 2), -a, 1)     # rotate content clockwise by a
        for m in small:
            rows = np.abs(cv2.warpAffine(m, M, (ws, hs)).sum(1)) / ws
            rows = np.convolve(rows, [.6, 1, .6], "same")
            for y in np.argpartition(rows, -4)[-4:]:
                peaks.append((float(rows[y]), float(a), int(y)))
    peaks.sort(reverse=True)
    keep = []
    for s, a, y in peaks:
        c = y - hs / 2
        t = np.radians(a)
        # height of this line at the image centre column
        yc = hs / 2 + c / max(np.cos(t), .5)
        if all(abs(yc - q[2]) > 7 or abs(a - q[1]) > 4 for q in keep):
            keep.append((s, a, yc))
        if len(keep) == k:
            break
    out = []
    G = np.maximum(np.abs(d[..., 0]) / 25, np.abs(d[..., 2]) / 8)
    for s, a, yc in keep:
        c = refine(lab, d, G, mask, a, yc * 2, s)
        if c and all(abs(c["yc"] - o["yc"]) > 5 or abs(c["angle"] - o["angle"]) > 1 for o in out):
            out.append(c)
    return out


def refine(lab, d, G, mask, a, yc, score):
    h, w = G.shape
    m = -np.tan(np.radians(a))
    fit = (m, yc - m * w / 2)
    for win in (7, 4):
        xs, ys = [], []
        for x in range(2, w - 2, 2):
            y = fit[0] * x + fit[1]
            lo, hi = int(y - win), int(y + win + 1)
            if lo < 2 or hi > h - 3 or mask[int(y), x]:
                continue
            col = G[lo:hi, x]
            j = int(col.argmax())
            if col[j] > .3:
                xs.append(x); ys.append(lo + j)
        if len(xs) < 40:
            return None
        xs, ys = np.array(xs, float), np.array(ys, float)
        rng = np.random.default_rng(0)
        best = None
        for _ in range(200):
            i, j = rng.integers(0, len(xs), 2)
            if abs(xs[i] - xs[j]) < .25 * np.ptp(xs):
                continue
            q = (ys[j] - ys[i]) / (xs[j] - xs[i])
            ok = np.abs(ys - ys[i] - q * (xs - xs[i])) < 1.3
            if best is None or ok.sum() > best.sum():
                best = ok
        if best is None or best.sum() < 30:
            return None
        fit = np.polyfit(xs[best], ys[best], 1)
    X, Y = xs[best], ys[best]
    free = sum(1 for x in range(2, w - 2, 2) if 2 < fit[0] * x + fit[1] < h - 3 and not mask[int(fit[0] * x + fit[1]), x])
    above, below, sky, tex = [], [], 0, []
    Lg = np.abs(cv2.Sobel(lab[..., 0], cv2.CV_32F, 0, 1)) / 8
    for x, y in zip(X[::4].astype(int), Y[::4].astype(int)):
        above.append(lab[max(0, y - 12):max(1, y - 3), x].mean(0))
        below.append(lab[y + 4:y + 14, x].mean(0))
        col = Lg[max(0, y - int(.22 * h)):max(1, y - 4), x]
        sky += float((col < 6).mean() > .97)
        tex.append(lab[y + 6:y + int(.12 * h), x])
    above, below = np.array(above), np.array(below)
    tex = np.concatenate(tex) if tex else np.zeros((1, 3))
    # two halves of the line must give the same slope, otherwise it is a bend, not a line
    mid = np.median(X)
    try:
        s1 = np.polyfit(X[X <= mid], Y[X <= mid], 1)[0]; s2 = np.polyfit(X[X > mid], Y[X > mid], 1)[0]
        bend = abs(np.degrees(s1 - s2))
    except Exception:
        bend = 9.
    return dict(angle=float(-np.degrees(np.arctan(fit[0]))), yc=float(fit[0] * w / 2 + fit[1]), m=float(fit[0]), c=float(fit[1]),
                score=score, cover=len(X) / max(free, 1), n=len(X) * 2 / w, span=float(np.ptp(X)) / w, x0=float(X.min()), x1=float(X.max()),
                rms=float(np.std(Y - np.polyval(fit, X))), sky=sky / max(len(above), 1), bend=float(bend),
                dL=float(np.median(below[:, 0] - above[:, 0])), db=float(np.median(below[:, 2] - above[:, 2])),
                b_below=float(np.median(tex[:, 2]) - 128), a_below=float(np.median(tex[:, 1]) - 128),
                sd_below=float(np.std(below[:, 0])), sd_above=float(np.std(above[:, 0])), y=float(fit[0] * w / 2 + fit[1]) / h)


def verticals(im, fs, line=None):
    """Camera roll from near-vertical segments. Perspective makes verticals converge, so the lean is
    modelled as roll + k * (x - centre); the value at the centre column is the roll.
    line = (slope, offset) of a waterline: only what stands above it counts, because rafts, boats and decks below lean."""
    g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    g = cv2.createCLAHE(2., (8, 8)).apply(g)
    h, w = g.shape
    seg = cv2.createLineSegmentDetector().detect(g)[0]
    none = dict(angle=0., n=0, total=0., frac=0., spread=0., slope=0., mad=9.)
    if seg is None:
        return none
    s = seg.reshape(-1, 4)
    dx, dy = s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]
    L = np.hypot(dx, dy)
    lean = np.degrees(np.arctan2(dx * np.sign(dy), np.abs(dy)))      # + = top leans left = photo turned anticlockwise
    x = (s[:, 0] + s[:, 2]) / 2
    pm = person_mask((h, w), fs, 1.)
    ym = ((s[:, 1] + s[:, 3]) / 2).astype(int).clip(0, h - 1)
    ok = (L > .018 * max(h, w)) & (np.abs(lean) < 14) & (pm[ym, x.astype(int).clip(0, w - 1)] == 0)
    if line:
        ok &= (s[:, 1] + s[:, 3]) / 2 < line[0] * x + line[1]
    if ok.sum() < 6:
        return none
    lean, x, L = lean[ok], (x[ok] - w / 2) / w, np.minimum(L[ok], .15 * max(h, w))
    best = (-1, 0, 0)
    for a in np.arange(-12, 12.01, .2):
        for k in np.arange(-12, 12.01, 1.):
            sc = (L * np.clip(1 - np.abs(lean - a - k * x) / .9, 0, 1)).sum() * (1 - .01 * abs(k))
            if sc > best[0]:
                best = (sc, a, k)
    _, a, k = best
    i = np.abs(lean - a - k * x) < .9
    if i.sum() < 5:
        return none
    a = float(np.average(lean[i] - k * x[i], weights=L[i]))
    return dict(angle=a, n=int(i.sum()), total=float(L[i].sum() / max(h, w)), frac=float(L[i].sum() / L.sum()),
                spread=float(np.ptp(np.percentile(x[i], [10, 90]))), slope=float(k), mad=float(np.median(np.abs(lean[i] - a - k * x[i]))))


def classify(c):
    """sea = horizon against sky, shore = far waterline, weak = waterline good enough only for a question."""
    if c["y"] < .02 or c["y"] > .85 or c["bend"] > 1.5:
        return None
    cool = c["b_below"] <= -1.5                       # sand, decks and wood are warmer than water
    if cool and c["cover"] >= .7 and c["span"] >= .85 and c["n"] >= .6 and c["sky"] >= .3 and c["sd_below"] < 25:
        return "sea"
    if cool and c["sd_below"] <= 35 and c["dL"] > -30 and c["cover"] >= .4 and c["n"] >= .3 and c["sky"] < .6:
        return "shore"
    if cool and c["dL"] > 40 and c["cover"] >= .45 and c["n"] >= .35 and c["sky"] < .6:
        return "weak"
    if c["dL"] > 25 and c["sky"] >= .7 and c["cover"] >= .55 and c["n"] >= .33 and c["b_below"] < 6:
        return "weak"                                 # glare on water under a hazy coast
    return None


def cues(im, fs):
    lab, r = prepare(im)
    ls = waterlines(lab, person_mask(lab.shape[:2], fs, r))
    for c in ls:
        c["kind"] = classify(c)
    sea = [c for c in ls if c["kind"] == "sea"]
    shore = [c for c in ls if c["kind"] == "shore"]
    # the farthest waterline is the highest well supported one; prefer lines with calm water right below
    if shore:
        top = max(c["score"] for c in shore)
        shore = [c for c in shore if c["score"] >= .5 * top]
        shore = sorted([c for c in shore if c["sd_below"] <= 20] or shore, key=lambda c: c["y"])
    else:
        shore = sorted([c for c in ls if c["kind"] == "weak"], key=lambda c: -c["score"])
    line = sea[0] if sea else shore[0] if shore else None
    v = verticals(im, fs, line and (line["m"], line["c"] / r))
    v["conf"] = 0.
    if v["n"] >= 20 and v["total"] >= 1.2 and v["frac"] >= .6 and v["spread"] >= .4:
        v["conf"] = .9
    elif v["n"] >= 8 and v["total"] >= .3 and v["frac"] >= .5 and v["spread"] >= .25:
        v["conf"] = .5
    return dict(sea=max(sea, key=lambda c: c["cover"]) if sea else None, shore=shore[0] if shore else None, vert=v, lines=ls)


def decide(q):
    """-> angle, confidence, cue, action, reason. Wrong corrections cost more than questions."""
    sea, sh, v = q["sea"], q["shore"], q["vert"]
    vs, vw = v["conf"] >= .9, v["conf"] >= .5
    if sea:
        a = sea["angle"]
        if vs and abs(v["angle"] - a) > 1.5:
            return a, .5, "sea_horizon", "ask", f"sea horizon {a:+.1f} but verticals {v['angle']:+.1f}"
        if abs(a) < IGNORE:
            return a, .95, "sea_horizon", "leave", "sea horizon is level"
        if abs(a) > 5:
            return a, .8, "sea_horizon", "ask", "large tilt, may be deliberate"
        return a, .95, "sea_horizon", "correct", "straight sea horizon across the frame"
    if vs:
        a = v["angle"]
        if abs(a) < .8:
            return a, .85, "verticals", "leave", "vertical structures are plumb"
        if abs(a) > 5:
            return a, .6, "verticals", "ask", "large tilt, may be deliberate or a leaning object"
        if sh and abs(sh["angle"] - a) > 1.5:
            return a, .5, "verticals", "ask", f"verticals {a:+.1f} but waterline {sh['angle']:+.1f}"
        if not (v["frac"] >= .7 and v["total"] >= 2 and v["spread"] >= .6):
            return a, .6, "verticals", "ask", "verticals suggest a tilt, but some may belong to a raft or boat"
        return a, .85, "verticals", "correct", "many verticals agree after perspective correction"
    if sh:
        a = sh["angle"]
        if vw and abs(v["angle"] - a) <= .8 and .6 <= abs(a) <= 5:
            return (a + v["angle"]) / 2, .8, "shore+verticals", "correct", "far waterline and verticals agree"
        if vw and abs(v["angle"]) < .5 and abs(a) < 2:
            return a, .6, "verticals", "leave", "waterline slopes but verticals are plumb: receding shore"
        if abs(a) < .6:
            return a, .7, "far_shoreline", "leave", "far waterline is level within its depth error"
        if abs(a) > 5:
            return a, .5, "far_shoreline", "ask", "large tilt, may be deliberate"
        if sh["kind"] == "shore" and abs(a) >= SHORE_MIN and sh["cover"] >= .47 and sh["n"] >= .4 and sh["span"] >= .6 and sh["sd_below"] < 35:
            return a, .7, "far_shoreline", "correct", "far waterline tilts more than depth can explain"
        return a, .4, "far_shoreline", "ask", "waterline slopes, but it may be a receding or partly hidden shore"
    return 0., 0., "none", "leave", "no level reference"


def crop_scale(w, h, angle):
    """Side ratio of the largest centred rectangle with the original aspect ratio after rotation."""
    t = np.radians(abs(angle))
    return min(w / (w * np.cos(t) + h * np.sin(t)), h / (w * np.sin(t) + h * np.cos(t)))


def heads_kept(shape, fs, angle):
    """True if every detected head (face box plus hair, ears, chin) stays inside the crop."""
    h, w = shape[:2]
    k = crop_scale(w, h, angle)
    M = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1)
    for x, y, fw, fh in fs:
        x0, x1 = max(0, x - .3 * fw), min(w, x + 1.3 * fw)
        y0, y1 = max(0, y - .6 * fh), min(h, y + 1.15 * fh)
        p = np.array([[x0, y0, 1], [x1, y0, 1], [x0, y1, 1], [x1, y1, 1]]) @ M.T
        if (np.abs(p[:, 0] - w / 2) > k * w / 2).any() or (np.abs(p[:, 1] - h / 2) > k * h / 2).any():
            return False
    return True


def correct(im, angle):
    h, w = im.shape[:2]
    k = crop_scale(w, h, angle)
    M = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1)      # OpenCV: negative = clockwise
    cw, ch = int(w * k) - 2, int(h * k) - 2                      # 1 px margin against interpolated borders
    M[0, 2] -= (w - cw) / 2
    M[1, 2] -= (h - ch) / 2
    return cv2.warpAffine(im, M, (cw, ch), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def analyse(im, min_conf=0.):
    fs = faces(im)
    q = cues(im, fs)
    a, conf, cue, act, why = decide(q)
    loss = 0.
    if act == "correct" and conf < min_conf:
        act, why = "ask", "proposed correction, needs a look: " + why
    if act == "correct":
        h, w = im.shape[:2]
        loss = 100 * (1 - crop_scale(w, h, a) ** 2)
        if not heads_kept(im.shape, fs, a):
            act, why = "ask", why + "; but the crop would cut a head"
    return dict(angle=a, confidence=conf, cue=cue, action=act, crop_loss_pct=loss, reason=why), q, fs


# ---------------------------------------------------------------- commands
def draw(im, lines, vert, title):
    """The photo with every candidate line drawn and lettered."""
    s = 900 / max(im.shape[:2])
    out = cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    k = 900 / W
    for (key, c), colour in zip(lines, COLOURS):
        y = lambda x: c['m'] * x + c['c']
        a, b = (int(c['x0'] * k), int(y(c['x0']) * k)), (int(c['x1'] * k), int(y(c['x1']) * k))
        cv2.line(out, a, b, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.line(out, a, b, colour, 2, cv2.LINE_AA)
        for col, t in (((0, 0, 0), 6), (colour, 2)):
            cv2.putText(out, key, (a[0] + 6, max(a[1] - 8, 22)), cv2.FONT_HERSHEY_SIMPLEX, .9, col, t, cv2.LINE_AA)
    text = title + '   ' + '  '.join(f"{key} {c['angle']:+.1f}" for key, c in lines) + (f"  V {vert:+.1f}" if vert is not None else '')
    return label(fit(out, 900, 900 if out.shape[0] > out.shape[1] else 600), text)


def look(job):
    path, name = job
    cv2.setNumThreads(1)
    try:
        im = load(path)
        r, q, _ = analyse(im, AUTO)
    except Exception as e:                                   # one bad file must not stop the batch
        return dict(name=name, action='error', reason=f'{type(e).__name__}: {e}'), None
    lines = list(zip('ABCDEF', sorted((c for c in q['lines'] if c['y'] < .9), key=lambda c: -c['score'])[:5]))
    v = q['vert']
    vert = v['angle'] if v['n'] >= 8 else None
    act = r['action']
    # the script misses low sea horizons and steep tilts: a long clear line that is not level is worth a question
    if act == 'leave' and any(.6 <= abs(c['angle']) <= 20 and c['span'] >= .6 and c['cover'] >= .5 for _, c in lines) and r['cue'] == 'none':
        act, r['reason'] = 'ask', 'a long tilted line, but no rule recognises it'
    row = dict(name=name, action=act, decision=f"{r['angle']:.2f}" if act == 'correct' else '', angle=f"{r['angle']:.2f}", cue=r['cue'],
               confidence=f"{r['confidence']:.2f}", reason=r['reason'], by='script' if act == 'correct' else '',
               lines=' '.join([f"{k}={c['angle']:.2f}" for k, c in lines] + ([f'V={vert:.2f}'] if vert is not None else [])))
    return row, draw(im, lines, vert, name) if act in ('ask', 'correct') else None


def candidates(lib, folder):
    """Photos that may be levelled: final album files. Bracket frames wait for their HDR, a levelled copy is not levelled again."""
    index, where, made = lib.index(), lib.locate(), lib.derived()
    out, waiting = {}, 0
    for n, p in where.items():
        if ext(n) not in JPEG or not in_album(p) or (folder and folder_of(p) != folder.strip('/')) or made.get(n, {}).get('kind') == 'level':
            continue
        if index.get(n, {}).get('scope') == '1':
            continue
        if index.get(n, {}).get('bracket'):
            waiting += 1
            continue
        out[n] = p
    return out, waiting


def propose(lib, a):
    todo, waiting = candidates(lib, a.folder)
    if not todo:
        die('no photos to check (bracket frames wait until their HDR is accepted)')
    old = {r['name']: r for r in read_csv(lib.meta('horizon.csv'))} if os.path.exists(lib.meta('horizon.csv')) else {}
    with ProcessPoolExecutor(max(1, a.workers)) as pool:
        res = list(pool.map(look, [(lib.abs(p), n) for n, p in sorted(todo.items())], chunksize=4))
    for r, _ in res:                                         # keep answers that were given already
        q = old.get(r['name'])
        if q and q['decision'] and q['by'] != 'script' and q['lines'] == r.get('lines'):
            r.update(decision=q['decision'], by=q['by'])
    rows = [r for r, _ in res]
    write_csv(lib.meta('horizon.csv'), COLUMNS, rows + [q for n, q in old.items() if n not in todo])
    sheets = lib.meta('sheets', 'horizon')
    for f in [f for f in os.listdir(sheets) if f.endswith('.jpg')] if os.path.isdir(sheets) else []:
        os.remove(os.path.join(sheets, f))
    ask = save_sheets([t for r, t in res if r['action'] == 'ask'], sheets, 'ask', 2, 3)
    auto = save_sheets([t for r, t in res if r['action'] == 'correct'], sheets, 'proposed', 2, 3)
    count = lambda k: sum(r['action'] == k for r in rows)
    print(f"{len(rows)} photos: {count('correct')} clear corrections, {count('ask')} questions, {count('leave')} fine, {count('error')} errors; {waiting} bracket frames wait for HDR")
    print(*(['sheets:'] + ask + auto if ask or auto else ['no sheets needed']), sep='\n  ')
    print(f"Fill the decision column of {lib.meta('horizon.csv')} (A, B, ..., V, none or an angle), write model or owner in the column by.")


def chosen_angle(r):
    """Angle in degrees, or None. Raises ValueError for an answer that makes no sense."""
    d = r['decision'].strip()
    if not d or d.lower() == 'none':
        return None
    known = dict(x.split('=') for x in r['lines'].split())
    if d.upper() in known:
        return float(known[d.upper()])
    return float(d)


def level(job):
    src, dst, angle, name = job
    cv2.setNumThreads(1)
    im = load(src)
    if not heads_kept(im.shape, faces(im), angle):
        return name, None, 'the crop would cut a head'
    out = correct(im, angle)
    write_jpeg(dst, out, src, 'photo-video-ingest level')
    tiles = []
    for x, t in ((im, f'{name}  BEFORE'), (out, f'AFTER {angle:+.2f} deg')):
        x = fit(x, 680, 460)
        for i in range(1, 6):
            cv2.line(x, (0, i * 460 // 6), (680, i * 460 // 6), (0, 255, 255), 1)
        tiles.append(label(x, t))
    return name, np.hstack(tiles), crop_scale(im.shape[1], im.shape[0], angle) ** 2


def render(lib, a):
    if not a.version or not a.version.replace('-', '').replace('_', '').replace('.', '').isalnum():
        die('--version needs a simple name such as level-v1')
    if not os.path.exists(lib.meta('horizon.csv')):
        die('run "propose" first')
    todo, _ = candidates(lib, a.folder)
    rows = [r for r in read_csv(lib.meta('horizon.csv')) if r['name'] in todo]
    open_ = [r['name'] for r in rows if r['action'] == 'ask' and not r['decision'].strip()]
    if open_:
        die(f'{len(open_)} questions have no decision yet: {open_[:5]}. Look at the ask sheets; "none" is a good answer')
    ready = {r['out'] for r in read_jsonl(lib.meta('derived.jsonl')) if r['version'] == a.version}
    jobs, small, large = [], 0, []
    for r in rows:
        try:
            angle = chosen_angle(r)
        except ValueError:
            die(f"{r['name']}: decision {r['decision']!r} is not one of {r['lines'] or 'none'}, none or a number")
        if angle is None:
            continue
        if abs(angle) < IGNORE:
            small += 1
            continue
        if abs(angle) > 5 and r['by'] != 'owner':
            large.append(f"{r['name']} {angle:+.1f}")
            continue
        out = f"{PREVIEW}/{a.version}/{folder_of(todo[r['name']])}/{stem(r['name'])}_level.jpg".replace('//', '/')
        if out not in ready:
            jobs.append((lib.abs(todo[r['name']]), lib.abs(out), angle, r['name']))
    if large:
        print(f'NOT DONE, more than 5 degrees may be deliberate; ask the owner and write owner in the column by: {large}')
    if ready:
        print(f'{len(ready)} photos of {a.version} are finished already and are skipped; they are not on the new sheets')
    if not jobs:
        die('nothing to level')
    drop_unrecorded(lib, [os.path.relpath(j[1], lib.root).replace(os.sep, '/') for j in jobs])
    tiles, cut = [], []
    with ProcessPoolExecutor(max(1, a.workers)) as pool:
        for (name, tile, info), j in zip(pool.map(level, jobs), jobs):
            if tile is None:
                cut.append(f'{name}: {info}')
                continue
            tiles.append(tile)
            append_jsonl(lib.meta('derived.jsonl'), dict(ts=now(), kind='level', version=a.version, set=stem(name), out=os.path.relpath(j[1], lib.root).replace(os.sep, '/'),
                                                          replaces=[name], sha256=sha256(j[1]), report=dict(angle=round(j[2], 2), kept_area=round(info, 3))))
    print(f'{len(tiles)} levelled copies in {lib.abs(PREVIEW + "/" + a.version)}; {small} tilts below {IGNORE} degrees left alone')
    for c in cut:
        print('SKIPPED', c)
    if tiles:
        print('Show the owner these sheets and ask for a yes:', *save_sheets(tiles, lib.meta('sheets', a.version), f'before-after-{time.strftime("%H%M%S")}', 1, 4), sep='\n  ')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('propose', 'render'))
    add_lib(ap)
    ap.add_argument('--folder', help='only this album folder')
    ap.add_argument('--version', help='render: name of the new folder inside _preview, for example level-v1')
    ap.add_argument('--workers', type=int, default=2)
    a = ap.parse_args()
    check_model()
    (propose if a.command == 'propose' else render)(Library(a.lib), a)


if __name__ == '__main__':
    sys.exit(main())
