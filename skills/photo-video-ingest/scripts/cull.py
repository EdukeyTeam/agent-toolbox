#!/usr/bin/env python3
"""Find blurred, badly exposed and near-duplicate photos. Only writes _ingest/cull.csv; moves.py stage does the moving.

  cull.py --lib LIB [--folder "ALBUM FOLDER"]

Thins hard on purpose: 1 photo is kept from up to 5 similar ones, 2 from 12, 3 from 19, 4 from 35, then 5. A bracket is one
unit and always gets one verdict. Photos in _ingest/owner-kept.txt are never judged. Telescope photos are never rejected for
being soft at 100 %, only when they are out of focus.

A person or a vision model answers the "not sure" cases in _ingest/overrides.csv (name,verdict,by,why); run cull.py again
afterwards. verdict is keep, look or reject; by is model or owner. Only the owner can turn a reject into a keep.
"""
import argparse
import collections
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

import cv2
import numpy as np

from common import BINS, JPEG, Library, add_lib, bin_of, brackets, die, ext, folder_of, read_csv, write_csv
from imaging import MODEL, check_model
from moves import replaced_by

FEATURE_VERSION = 3
LONG_EDGE = 3000        # every threshold assumes this scale
TILE = 125
NDIR = 8


# ---------------------------------------------------------------- features
def bands(g):
    """Three octave bands; sharp photos have similar energy in all of them."""
    a = cv2.GaussianBlur(g, (0, 0), 0.6)
    b = cv2.GaussianBlur(g, (0, 0), 1.2)
    c = cv2.GaussianBlur(g, (0, 0), 2.4)
    h = cv2.resize(c, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)   # half size: 4x cheaper
    return a - b, b - c, h - cv2.GaussianBlur(h, (0, 0), 2.08)


def noise_gain():
    rng = np.random.default_rng(0)
    n = rng.normal(0, 1, (512, 512)).astype(np.float32)
    return [float((x ** 2).mean()) for x in bands(n)]


NG = noise_gain()


def tile_mean(x, t=TILE):
    h, w = x.shape[0] // t, x.shape[1] // t
    return cv2.resize(x[:h * t, :w * t], (w, h), interpolation=cv2.INTER_AREA)


def log_ratio(e1, e2, nv):
    """0 = as crisp as this camera gets, -1 = one octave lost, and so on."""
    s1 = np.maximum(e1 - NG[0] * nv, 1e-3)
    s2 = np.maximum(e2 - NG[1] * nv, 1e-3)
    return 0.5 * np.log2(s1 / s2)


def directional(g):
    """Direction-resolved fine/coarse energy. Shake removes detail along one axis."""
    out = []
    for s in (0.8, 2.4):
        b = cv2.GaussianBlur(g, (0, 0), s)
        gx = cv2.Sobel(b, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(b, cv2.CV_32F, 0, 1, ksize=3)
        xx, yy, xy = tile_mean(gx * gx), tile_mean(gy * gy), tile_mean(gx * gy)
        th = np.arange(NDIR) * np.pi / NDIR
        out.append(np.stack([xx * np.cos(t) ** 2 + yy * np.sin(t) ** 2 + 2 * xy * np.sin(t) * np.cos(t)
                             for t in th]))
    return out


def light_trails(g):
    """Night only: small bright lights should be round. Returns (median elongation, count)."""
    sm = cv2.GaussianBlur(cv2.resize(g, None, fx=.125, fy=.125, interpolation=cv2.INTER_AREA), (0, 0), 1.5)
    bg = cv2.resize(sm, g.shape[::-1], interpolation=cv2.INTER_LINEAR)
    d = g - bg
    m = ((d > 45) & (g > 110)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    el = []
    order = np.argsort(-st[1:, 4])[:400] + 1 if n > 1 else []
    for i in order:
        x, y, w, h, a = st[i]
        if a < 8 or a > 2500:
            continue
        yy, xx = np.nonzero(lab[y:y + h, x:x + w] == i)
        c = np.cov(np.stack([xx, yy]).astype(float)) + np.eye(2) / 12
        ev, vec = np.linalg.eigh(c)
        el.append((math.sqrt(ev[1] / ev[0]), 4 * math.sqrt(ev[1]), math.atan2(vec[1, 1], vec[0, 1])))
    if len(el) < 4:
        return 0.0, len(el), 0.0, 0.0
    e = np.array(el)
    z = np.exp(2j * e[:, 2]) * np.minimum(e[:, 0] - 1, 3)
    coh = abs(z.sum()) / (np.minimum(e[:, 0] - 1, 3).sum() + 1e-6)
    return float(np.median(e[:, 0])), len(el), float(coh), float(np.median(e[:, 1]))


def face_features(img, g, nv):
    h, w = g.shape
    s = 1600 / max(h, w)
    sm = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    _, fs = cv2.FaceDetectorYN.create(MODEL, '', (sm.shape[1], sm.shape[0]), 0.7, 0.3, 50).detect(sm)
    res = []
    for f in ([] if fs is None else fs):
        x, y, fw, fh = (f[:4] / s)
        if fw < 24:
            continue
        # inside of the face only: a sharp background must not vouch for a soft face
        x0, y0 = int(max(0, x + .08 * fw)), int(max(0, y + .08 * fh))
        x1, y1 = int(min(w, x + .92 * fw)), int(min(h, y + .95 * fh))
        if x1 - x0 < 16 or y1 - y0 < 16:
            continue
        c = g[y0:y1, x0:x1]
        # big faces are judged at portrait viewing size, small ones at 100 %
        k = min(1.0, 200 / fw)
        if k < 1:
            c = cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        nvk = nv * k * k
        b = bands(c)
        e = [float((q ** 2).mean()) for q in b]
        sh = float(log_ratio(np.float64(e[0]), np.float64(e[1]), nvk))
        s2 = float(0.5 * np.log2(max(e[1] - NG[1] * nvk, 1e-3) / max(e[2] - NG[2] * nvk, 1e-3)))
        res.append(dict(w=float(fw), score=float(f[14]), sharp=sh, sharp2=s2, mean=float(c.mean()),
                        cx=float((x + fw / 2) / w), cy=float((y + fh / 2) / h)))
    res.sort(key=lambda r: -r["w"])
    return res[:6]


def extract(job):
    path, night, scope = job
    cv2.setNumThreads(1)
    img = cv2.imread(path)
    if img is None:
        return dict(error="unreadable")
    k = LONG_EDGE / max(img.shape[:2])
    if abs(k - 1) > .01:
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
    g8 = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    g = g8.astype(np.float32)
    b1, b2, b3 = bands(g)
    e1, e2 = tile_mean(b1 * b1), tile_mean(b2 * b2)
    e3 = cv2.resize(tile_mean(b3 * b3, TILE // 2), e1.shape[::-1], interpolation=cv2.INTER_AREA)
    mean = tile_mean(g)
    # noise: quietest tiles that are neither black nor clipped
    ok = (mean > 12) & (mean < 235)
    nv = float(np.percentile(e1[ok], 3) / NG[0]) if ok.sum() > 10 else 1.0
    nv = float(np.clip(nv, .05, 30))
    lr = log_ratio(e1, e2, nv)
    lr2 = 0.5 * np.log2(np.maximum(e2 - NG[1] * nv, 1e-3) / np.maximum(e3 - NG[2] * nv, 1e-3))
    valid = e2 > 6 * NG[1] * nv + 0.8          # enough real structure to judge
    v = lr[valid]
    H, W = lr.shape
    yy, xx = np.mgrid[0:H, 0:W]
    centre = (abs((yy + .5) / H - .5) < .3) & (abs((xx + .5) / W - .5) < .3)
    vc = lr[valid & centre]
    pct = lambda a, q: float(np.percentile(a, q)) if a.size >= 4 else -9.0
    d1, d2 = directional(g)
    wgt = valid / (e2 + 1.0)
    D = (d1 * wgt).sum((1, 2)) / ((d2 * wgt).sum((1, 2)) + 1e-9)
    motion = float(0.5 * np.log2(D.max() / D.min())) if valid.sum() >= 4 else 0.0
    # share of tiles whose weakest direction agrees with the global one
    if valid.sum() >= 4:
        R = d1 / (d2 + 1e-9)
        a = R.argmin(0)[valid]
        dd = np.abs(a - int(D.argmin()))
        agree = float((np.minimum(dd, NDIR - dd) <= 1).mean())
    else:
        agree = 0.0
    trail = light_trails(g) if night else (0.0, 0, 0.0, 0.0)
    # telescope: optics are the limit, so judge structure at 1/4 scale
    q4, qv = -9.0, 0.0
    if scope:
        gs = cv2.resize(g, None, fx=.25, fy=.25, interpolation=cv2.INTER_AREA)
        c1, c2, _ = bands(gs)
        t1, t2 = tile_mean(c1 ** 2, 50), tile_mean(c2 ** 2, 50)
        o = t2 > 1.0
        qv = float(o.mean())
        if o.sum() >= 4:
            q4 = float(np.percentile(log_ratio(t1, t2, nv / 16)[o], 75))
    hist = cv2.calcHist([g8], [0], None, [256], [0, 256]).ravel() / g8.size
    cum = hist.cumsum()
    p = [int(np.searchsorted(cum, q)) for q in (.05, .5, .95, .995)]
    # similarity data
    t = cv2.resize(img, (48, 48), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(t, cv2.COLOR_BGR2LAB).astype(int).reshape(-1, 3)
    so = 900 / LONG_EDGE
    go = cv2.createCLAHE(3, (8, 8)).apply(cv2.resize(g8, None, fx=so, fy=so, interpolation=cv2.INTER_AREA))
    kp, des = cv2.ORB_create(700, fastThreshold=8).detectAndCompute(go, None)
    return dict(
        noise=nv, nvalid=int(valid.sum()), vfrac=float(valid.mean()),
        s50=pct(v, 50), s75=pct(v, 75), s90=pct(v, 90), s97=pct(v, 97), c75=pct(vc, 75),
        m90=pct(lr2[valid], 90), m50=pct(lr2[valid], 50),
        motion=motion, agree=agree, mdir=int(D.argmin()),
        trail=trail[0], ntrail=trail[1], tcoh=trail[2], tlen=trail[3],
        q4=q4, qv=qv,
        p05=p[0], p50=p[1], p95=p[2], p995=p[3],
        black=float(cum[8]), blown=float(1 - cum[251]),
        faces=face_features(img, g, nv),
        thumb=lab.tolist(),
        kp=[[round(q.pt[0], 1), round(q.pt[1], 1)] for q in kp],
        des=des.tobytes().hex() if des is not None else "",
        portrait=bool(img.shape[0] > img.shape[1]))


# --------------------------------------------------------------- decisions
TH = dict(
    s_rej=-0.75, s_look=-0.45,            # best-tile sharpness, no usable face
    f_rej=-0.98, f_look=-0.88,            # face sharpness, face >= 70 px
    f_min=-1.08, f_s90=-0.95,             # softer face only if the frame is not soft too
    fs_soft=-0.62, fs_s90=-0.35,          # small faces: face AND frame soft
    motion=0.28, agree=0.90,              # directional blur over the whole frame
    risk=4.0,                             # handheld this many stops too slow (daylight)
    trail=3.8, trail_len=12.0, look_len=10.2, coh=0.5,  # night: shape of point lights
    nmotion=0.33, nrisk=5.0,
    black=15, dark=40, blown=0.50, blown_flag=0.25,
    q_rej=-1.2, qv=0.08,                  # telescope
    gap=150.0, inl=40, burst_gap=2.0, thumb=30.0)


def quota(n):
    return 1 if n <= 5 else 2 if n <= 12 else 3 if n <= 19 else 4 if n <= 35 else 5


def main_faces(f):
    fs = [q for q in f["faces"] if q["score"] >= .75]
    return [q for q in fs if q["w"] >= .5 * fs[0]["w"]] if fs else []


def conf(f):
    return max((q["score"] for q in main_faces(f)), default=.7)


def judge(f, x):
    """Quality of one photo on its own -> (verdict, reason, exposure_flag, face_sharp)."""
    if "error" in f:
        return "look", "unreadable file", "", None
    exp = ("black" if f["p95"] < TH["black"] else "dark" if f["p95"] < TH["dark"]
           else "blown" if f["blown"] > TH["blown_flag"] else "ok")
    fs = main_faces(f)
    ff = max(((q["sharp"] + q["sharp2"]) / 2 for q in fs), default=None)
    if exp == "black":
        return "reject", "black frame", exp, ff
    if x["scope"]:
        if f["qv"] < TH["qv"]:
            return "reject", "telescope: defocused disc or empty frame", exp, None
        if f["q4"] < TH["q_rej"]:
            return "reject", f"telescope: out of focus ({f['q4']:.2f})", exp, None
        return "look", "telescope: usable, soft at 100 %", exp, None
    if f["blown"] > TH["blown"]:
        return "reject", f"{f['blown']:.0%} of the frame blown", exp, ff
    if x["bv"] < 1.5:                                  # dusk and night
        lights = f["ntrail"] >= 4 and f["tcoh"] >= TH["coh"]
        if lights and (f["trail"] >= TH["trail"] or f["tlen"] >= TH["trail_len"]):
            return "reject", f"shake: lights are streaks ({f['trail']:.1f}:1, {f['tlen']:.0f} px)", exp, ff
        if x["risk"] >= TH["nrisk"]:
            return "reject", f"shake: handheld {x['et']:g} s", exp, ff
        if f["s90"] < TH["s_rej"]:
            return "reject", f"blurred ({f['s90']:.2f})", exp, ff
        if exp == "dark":
            return "look", "very dark night photo", exp, ff
        if lights and f["tlen"] >= TH["look_len"]:
            return "look", f"night: mild shake ({f['tlen']:.0f} px)", exp, ff
        # water has its own direction, so directional blur alone never rejects at night
        if (f["ntrail"] < 4 and f["motion"] >= TH["nmotion"]) or f["s90"] < TH["s_look"]:
            return "look", "night: possible shake", exp, ff
        return "keep", "", exp, ff
    if exp == "dark":
        return "look", "very dark", exp, ff
    if x["risk"] >= TH["risk"]:
        return "reject", f"shake: handheld {x['et']:g} s", exp, ff
    if f["motion"] >= TH["motion"] and f["agree"] >= TH["agree"]:
        return "reject", f"motion blur in one direction ({f['motion']:.2f})", exp, ff
    if ff is not None:
        if fs[0]["w"] >= 70:
            if ff < TH["f_min"] or (ff < TH["f_rej"] and f["s90"] < TH["f_s90"]):
                return "reject", f"face blurred ({ff:.2f})", exp, ff
            if ff < TH["f_look"]:
                return "look", f"face slightly soft ({ff:.2f})", exp, ff
        else:
            if ff < TH["fs_soft"] and f["s90"] < TH["fs_s90"]:
                return "reject", f"out of focus (face {ff:.2f}, frame {f['s90']:.2f})", exp, ff
        return "keep", "", exp, ff
    if f["s90"] < TH["s_rej"]:
        return "reject", f"no sharp area ({f['s90']:.2f})", exp, ff
    if f["s90"] < TH["s_look"]:
        return "look", f"soft ({f['s90']:.2f})", exp, ff
    return "keep", "", exp, ff


def score(f, x, ff):
    """Higher is better, only compared inside one group."""
    if "error" in f:
        return -99.0
    if x["scope"]:
        s = f["q4"]
    elif ff is not None:
        # detector confidence is a cheap proxy for a frontal, uncovered face
        s = ff + .25 * max(f["s90"], -1.5) + 3 * (conf(f) - .9)
    else:
        s = max(f["s90"], -1.5) - (.6 if x["group_has_faces"] else 0)
    s -= .5 * max(0, f["motion"] - .15)
    if x["bv"] < 1.5:
        s -= .08 * max(0, f["trail"] - 2) + .15 * max(0, f["tlen"] - 8)
    s -= .12 * min(3, abs(math.log2(max(f["p50"], 4) / 110)))
    return s - .5 * f["blown"]


def similarity(a, b):
    """(ORB inliers after a rigid fit, mean Lab distance of 48 px thumbnails)."""
    if "error" in a or "error" in b or a["portrait"] != b["portrait"]:
        return 0, 99.0
    ta, tb = np.array(a["thumb"], float), np.array(b["thumb"], float)
    d = ta - tb
    d[:, 0] -= d[:, 0].mean()                          # ignore exposure
    dist = float(np.sqrt((d ** 2).sum(1)).mean())
    da = np.frombuffer(bytes.fromhex(a["des"]), np.uint8).reshape(-1, 32)
    db = np.frombuffer(bytes.fromhex(b["des"]), np.uint8).reshape(-1, 32)
    if len(da) < 12 or len(db) < 12:
        return 0, dist
    m = [p for p in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, db, k=2) if len(p) == 2]
    m = [p[0] for p in m if p[0].distance < .8 * p[1].distance]
    if len(m) < 8:
        return len(m), dist
    pa = np.float32([a["kp"][q.queryIdx] for q in m])
    pb = np.float32([b["kp"][q.trainIdx] for q in m])
    cv2.setRNGSeed(1)
    M, inl = cv2.estimateAffinePartial2D(pa, pb, ransacReprojThreshold=6)
    if M is None or not .75 < math.hypot(M[0, 0], M[1, 0]) < 1.33:   # other zoom = other photo
        return 0, dist
    return int(inl.sum()), dist


def decide(F, X):
    """F: features by name, X: exif by name. Returns rows by name."""
    default = dict(t=0.0, no=0, seq=0, bracket=False, et=.01, bv=5.0, scope=False, risk=0.0, burst=False, fl=0.0, bid="")
    X = {n: dict(X.get(n, default)) for n in F}
    names = sorted(F, key=lambda n: (X[n]["t"], X[n]["no"], n))
    J = {n: judge(F[n], X[n]) for n in names}
    # units: a bracket set or a single photo
    units, last = [], {}
    for n in names:
        b = X[n]["bid"]
        if b and b in last and X[n]["t"] - X[units[last[b]][-1]]["t"] <= 90:
            units[last[b]].append(n)
            continue
        if b:
            last[b] = len(units)
        units.append([n])
    # groups: link to a recent unit that shows the same view
    gid = list(range(len(units)))
    rep_ = [u[0] for u in units]
    for i in range(len(units)):
        for j in range(i - 1, max(-1, i - 9), -1):
            a, b = X[units[j][-1]], X[units[i][0]]
            dt = b["t"] - a["t"]
            if dt > TH["gap"] or a["scope"] != b["scope"]:
                break
            if gid[i] == gid[j]:
                continue
            inl, dist = similarity(F[rep_[j]], F[rep_[i]])
            same = inl >= TH["inl"]
            if dt <= TH["burst_gap"] and a["fl"] == b["fl"] and dist < TH["thumb"]:
                same = True                            # same moment, people moved
            if dt <= 1 and a["burst"] and b["burst"] and 0 < b["seq"] - a["seq"] <= 5 \
                    and b["no"] - a["no"] == b["seq"] - a["seq"]:
                same = True                            # shutter held down, camera may pan
            if same:
                old, new = max(gid[i], gid[j]), min(gid[i], gid[j])
                gid = [new if g == old else g for g in gid]
    groups = {}
    for i, g in enumerate(gid):
        groups.setdefault(g, []).append(i)
    rows = {}
    for k, (g, idx) in enumerate(sorted(groups.items()), 1):
        ns = [n for i in idx for n in units[i]]
        hf = sum(J[n][3] is not None for n in ns) * 3 > len(ns)
        for n in ns:
            X[n]["group_has_faces"] = hf
        S = {n: score(F[n], X[n], J[n][3]) - (.15 if J[n][0] == "look" else 0) for n in ns}
        good = {i: [n for n in units[i] if J[n][0] != "reject"] for i in idx}
        # a set is ranked by its mean; blurred frames push it down, complete sets win ties
        us = {i: float(np.mean([S[n] for n in (good[i] or units[i])]))
              - .5 * (1 - len(good[i]) / len(units[i])) + (.1 if len(units[i]) == 3 else 0) - (0 if good[i] else 9) for i in idx}
        ranked = sorted(idx, key=lambda i: -us[i])
        alive = [i for i in ranked if good[i]]
        q = quota(len(alive))                          # blurred frames do not earn extra places
        chosen = []
        order = {i: p for p, i in enumerate(idx)}
        sep = max(1, len(alive) // (2 * q))
        for relaxed in (False, True):                  # spread the picks over the burst
            for i in alive:
                if len(chosen) < q and i not in chosen and (
                        relaxed or all(abs(order[i] - order[c]) >= sep for c in chosen)):
                    chosen.append(i)
        # never lose a longer series silently: show its best frame
        rescue = ""
        if not alive and len(idx) >= 5 and F[units[ranked[0]][0]].get("p95", 0) >= TH["dark"]:
            rescue = max(ns, key=lambda n: S[n] + 3 * conf(F[n]))   # expression beats sharpness here
        if rescue:
            ranked.sort(key=lambda i: rescue not in units[i])
        ranked = chosen + [i for i in ranked if i not in chosen]
        best = units[ranked[0]][0]
        for r, i in enumerate(ranked, 1):
            broken = len(units[i]) > 1 and 0 < len(good[i]) < len(units[i])
            for n in units[i]:
                v, why, exp, ff = J[n]
                if v != "reject" and i not in chosen:
                    v, why = "reject", f"duplicate: rank {r} of {len(idx)}, best is {best}"
                elif v != "reject" and broken:
                    v, why = "look", "bracket set has blurred frames" + (f"; {why}" if why else "")
                elif n == rescue:
                    v, why = "look", f"best of a series that is blurred throughout; {why}"
                elif v == "keep":
                    why = f"best {len(chosen)} of {len(idx)}" if len(idx) > 1 else "single, sharp"
                f = F[n]
                rows[n] = dict(name=n, group_id=f"G{k:04d}", bracket_id=X[n]["bid"], rank_in_group=r,
                               sharp=round(f.get("s90", -9), 3), face_sharp="" if ff is None else round(ff, 3),
                               motion=round(f.get("motion", 0), 3), exposure_flag=exp, verdict=v, reason=why)
    return [rows[n] for n in names]


# --------------------------------------------------------------- index, overrides, output
COLUMNS = 'name unit group rank verdict bin reason photo_verdict photo_reason sharp face_sharp motion exposure by'.split()


def number(v, default=0.0):
    return float(v) if v not in ('', None) else default


def facts(r):
    """The camera data the rules need, from one index row."""
    et, fl, crop = number(r['et'], .01), number(r['focal']), number(r['crop'], 1.5)
    digits = ''.join(c for c in os.path.splitext(r['name'])[0] if c.isdigit())
    return dict(t=datetime.fromisoformat(r['time']).timestamp(), no=int(digits or 0), seq=int(r['seq'] or 0), bracket=bool(r['bracket']),
                bid=r['bracket'], et=et, bv=number(r['bv'], 5.0), fl=fl, scope=r['scope'] == '1', burst=r['burst'] == '1',
                risk=math.log2(max(et * max(fl, 1) * crop, 1e-6)))       # stops slower than 1/(35 mm equivalent focal length)


def load_features(paths, X, cache, workers):
    old = {}
    if os.path.exists(cache):
        with open(cache, encoding='utf-8') as f:
            c = json.load(f)
        if c.get('version') == FEATURE_VERSION:
            old = c['photos']
    F, jobs = {}, []
    for n, p in sorted(paths.items()):
        st = os.stat(p)
        key = [st.st_size, int(st.st_mtime)]
        if n in old and old[n].get('key') == key:
            F[n] = old[n]
        else:
            jobs.append((n, key, (p, X[n]['bv'] < 1.5, X[n]['scope'])))
    if jobs:
        with ProcessPoolExecutor(workers) as ex:
            for i, ((n, key, _), f) in enumerate(zip(jobs, ex.map(extract, [j[2] for j in jobs], chunksize=4)), 1):
                f['key'] = key
                F[n] = f
                if i % 100 == 0 or i == len(jobs):
                    print(f'{i}/{len(jobs)} photos measured', file=sys.stderr, flush=True)
        tmp = cache + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(dict(version=FEATURE_VERSION, photos={**old, **F}), f)
        os.replace(tmp, cache)
    return F


def unit_verdicts(rows, sets):
    """One verdict for all frames of a bracket: keep beats look beats reject. Bins follow from the verdict."""
    out, member = {}, {n: b for b, ns in sets.items() for n in ns}
    units = collections.defaultdict(list)
    for r in rows:
        units[member.get(r['name'], r['name'])].append(r)
    for unit, rs in units.items():
        have = {r['verdict'] for r in rs}
        verdict = next(v for v in ('keep', 'look', 'reject') if v in have)
        lead = next(r for r in rs if r['verdict'] == verdict)
        duplicate = any('duplicate' in r['reason'] for r in rs)
        for r in rs:
            out[r['name']] = dict(name=r['name'], unit=unit, group=r['group_id'], rank=r['rank_in_group'], verdict=verdict,
                                  bin={'keep': 0, 'look': 3, 'reject': 2 if duplicate else 1}[verdict], reason=lead['reason'],
                                  photo_verdict=r['verdict'], photo_reason=r['reason'], sharp=r['sharp'], face_sharp=r['face_sharp'],
                                  motion=r['motion'], exposure=r['exposure_flag'], by='script')
    return out


def apply_overrides(lib, out, index, where):
    path = lib.meta('overrides.csv')
    if not os.path.exists(path):
        return
    done = 0
    for r in read_csv(path):
        v, by = (r.get('verdict') or '').strip(), (r.get('by') or '').strip()
        if v not in ('keep', 'look', 'reject') or by not in ('model', 'owner'):
            die(f'overrides.csv: verdict must be keep, look or reject and by must be model or owner: {r}')
        for n in lib.names([r['name']], index, where) & set(out):
            for m in [k for k, q in out.items() if q['unit'] == out[n]['unit']]:
                q = out[m]
                if by == 'model' and q['verdict'] != 'look' and v != q['verdict'] and not (q['verdict'] == 'reject' and v == 'look'):
                    die(f'overrides.csv: a model may decide "look" cases or send a reject to "look", not {q["verdict"]} -> {v} ({n})')
                q.update(verdict=v, by=by, reason=r.get('why') or f'{by} decided', bin={'keep': 0, 'look': 3, 'reject': 2 if q['bin'] == 2 else 1}[v])
            done += 1
    print(f'{done} decisions from overrides.csv used')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_lib(ap)
    ap.add_argument('--folder', help='judge only this album folder (a trial before the whole library)')
    ap.add_argument('--workers', type=int, default=2)
    a = ap.parse_args()
    check_model()
    lib = Library(a.lib)
    index, where = lib.index(), lib.locate()
    kept, sets, stand_in = lib.owner_kept(index, where), brackets(index), replaced_by(lib, where)
    kept |= {m for n in kept for m in sets.get(index.get(n, {}).get('bracket'), [])}
    paths = {}
    for n in index:
        # sources of an accepted HDR are measured in their review folder; the verdict then moves the HDR file
        if n not in where or ext(n) not in JPEG or n in kept or bin_of(where[n]) in (1, 2, 3) or (bin_of(where[n]) == 4 and n not in stand_in):
            continue
        if n in stand_in and bin_of(where[stand_in[n]]):
            continue
        if where[n].startswith('_inbox/'):
            die('organise the inbox first (moves.py organise)')
        if a.folder and folder_of(where[n]) != a.folder.strip('/'):
            continue
        paths[n] = lib.abs(where[n])
    if not paths:
        die('no photos to judge here')
    X = {n: facts(index[n]) for n in paths}
    F = load_features(paths, X, lib.meta('features.json'), max(1, a.workers))
    out = unit_verdicts(decide(F, X), sets)
    apply_overrides(lib, out, index, where)
    rows = sorted(out.values(), key=lambda r: (r['group'], int(r['rank']), r['name']))
    write_csv(lib.meta('cull.csv'), COLUMNS, rows)
    units = {r['unit']: r for r in rows}.values()
    print(f"{len(rows)} photos in {len({r['group'] for r in rows})} scenes, {len(units)} units (a bracket counts as one). Not judged, kept by the owner: {len(kept)}")
    print('keep', sum(r['verdict'] == 'keep' for r in units), 'units')
    for b in (1, 2, 3):
        print(f'-> {BINS[b]}: {sum(r["bin"] == b for r in units)} units, {sum(r["bin"] == b for r in rows)} files')
    unreadable = [r['name'] for r in rows if 'unreadable' in r['photo_reason']]
    if unreadable:
        print(f'UNREADABLE: {unreadable}')
    print('Next: sheet.py cull, look at the sheets, answer the "not sure" cases, then moves.py stage')


if __name__ == '__main__':
    main()
