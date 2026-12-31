#!/usr/bin/env python3
"""Merge exposure brackets into natural, contrasty HDR photos. Results go to LIB/_preview/<version>, never into the album.

  hdr.py list   --lib LIB                               sets with the most contrast first (bright sky, dark foreground)
  hdr.py render --lib LIB --sets B00210 --version hdr-v1            one set first; show the owner the photo at full size
  hdr.py render --lib LIB --all --version hdr-v1 --owner-said "..." all sets of the album, after the owner's yes
  hdr.py edit   --lib LIB --sets B00210 --version edit-v1           a set that render refused: tone edit of its reference frame alone,
                                                                    named _edit, never an HDR; then --all with the owner's words

Every result gets a comparison sheet in _ingest/sheets/<version>. Look at all of them. Put accepted ones into the album with
moves.py accept. Options: --strength natural (default) or dramatic, --jobs 2 (each needs about 3 GB of memory).

How it works: exposure steps from EXIF -> sharpest frame becomes the reference -> SIFT homography + guarded optical flow ->
camera response (Debevec) -> radiance merge, moving things from the reference only -> guided-filter base/detail tone mapping ->
skin near faces goes back to the colour of the reference frame.
A set is refused, with the reason, when it cannot give a real HDR: too much movement, no sharp frame, wrong brightness.
"""
import argparse
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import cv2
import numpy as np

from common import PREVIEW, Library, add_lib, append_jsonl, brackets, die, drop_unrecorded, folder_of, in_album, now, read_jsonl, sha256, stem
from imaging import check_model, compare_sheet, detect_faces, load, save_sheets, write_jpeg

# hi: sky level, span: tonal range kept, subj/face: target levels (EV around mid grey), s: S-curve, vib: vibrance
STYLE = {
    'natural': dict(hi=1.75, span=4.1, subj=-.95, face=0., detail=1.12, clarity=.16, s=.42, vib=.16, black=.25, sharp=.35),
    'dramatic': dict(hi=1.32, span=4.1, subj=-1.2, face=.1, detail=1.25, clarity=.45, s=.72, vib=.26, black=.6, sharp=.45),
}

# highlight roll-off for the brightest strip of sky, approved by the owner: where the shoulder starts below the sky level and
# how much room it has (EV), plus extra fine detail and clarity in bright areas
ROLL = dict(knee=.6, room=.6, detail=.3, clarity=.35)

ROLES = ('base', 'dark', 'bright')
# typical camera JPEG curve for single-frame edits: code -> EV around mid grey (mean of the curves solved from 4 merged sets)
CURVE = ((0, 5, 16, 32, 64, 96, 118, 160, 200, 230, 245, 255), (-5.9, -5.08, -3.68, -2.7, -1.44, -.55, 0., .99, 1.96, 2.79, 3.24, 3.55))


class Refused(Exception):
    """This set must stay as it is."""


# ---------------------------------------------------------------- helpers
def lum(x):
    return cv2.transform(x, np.float32([[0.0722, 0.7152, 0.2126]]))


def half(im):
    return cv2.resize(im, (im.shape[1] // 2, im.shape[0] // 2), interpolation=cv2.INTER_AREA)


def gray_half(im):
    return cv2.cvtColor(half(im), cv2.COLOR_BGR2GRAY)


def max_channel(im):
    return cv2.max(cv2.max(im[..., 0], im[..., 1]), im[..., 2])


def smooth(x, a, b):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def ellipse(n):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (n, n))


def hist_match(g, ref):
    c1 = np.cumsum(np.bincount(g.ravel(), minlength=256)) / g.size
    c2 = np.cumsum(np.bincount(ref.ravel(), minlength=256)) / ref.size
    return cv2.LUT(g, np.interp(c1, c2, np.arange(256)).astype(np.uint8))


def sharpness(g):
    """90th percentile of the local Laplacian energy (16 px tiles)."""
    l = cv2.Laplacian(cv2.GaussianBlur(g.astype(np.float32), (0, 0), .8), cv2.CV_32F)
    n = 16
    H, W = g.shape[0] // n, g.shape[1] // n
    return float(np.percentile(np.sqrt((l[:H * n, :W * n] ** 2).reshape(H, n, W, n).mean((1, 3))), 90))


# ---------------------------------------------------------------- alignment and merge
def features(g):
    """SIFT at 60% of the half-size frame: SIFT upsamples internally, so full half-size costs 1 GB per frame."""
    s = cv2.resize(cv2.createCLAHE(4, (8, 8)).apply(g), None, fx=.6, fy=.6, interpolation=cv2.INTER_AREA)
    k, d = cv2.SIFT_create(4000).detectAndCompute(s, None)
    return np.float32([(np.float32(p.pt) + .5) / .6 - .5 for p in k]), d


def align(ref_g, feat, g, full):
    """ref_g, g: half-size grey (g histogram-matched). Returns (warped full frame, inside mask, info)."""
    h, w = ref_g.shape
    (k0, d0), (k1, d1) = feat, features(g)
    H = np.eye(3)
    info = dict(matches=0, inliers=0.0, resid=99.0)
    if d0 is not None and d1 is not None and len(k0) > 20 and len(k1) > 20:
        m = cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=40)).knnMatch(d0, d1, k=2)
        m = [p[0] for p in m if len(p) == 2 and p[0].distance < .75 * p[1].distance]
        if len(m) >= 20:
            p = np.float32([k0[a.queryIdx] for a in m])
            q = np.float32([k1[a.trainIdx] for a in m])
            M, inl = cv2.findHomography(p, q, cv2.USAC_MAGSAC, 1.5, maxIters=5000, confidence=.999)
            if M is not None:
                inl = inl.ravel() > 0
                r = np.linalg.norm(cv2.perspectiveTransform(p[inl][None], M)[0] - q[inl], axis=1)
                info = dict(matches=len(m), inliers=float(inl.mean()), resid=float(np.median(r)) * 2)
                if inl.mean() > .4:
                    H = M                                   # maps ref -> frame
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    pts = cv2.perspectiveTransform(np.dstack([xx, yy]).reshape(1, -1, 2), H).reshape(h, w, 2)
    pre = cv2.remap(g, pts, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    dis.setFinestScale(1)
    raw = dis.calc(ref_g, pre, None)                        # parallax and small motion left over
    # trust the flow only where it is small and clearly lowers the mismatch; flat sky and water keep the homography
    blur = lambda x, k: cv2.GaussianBlur(x, (0, 0), k)
    moved = cv2.remap(pre, np.dstack([xx + raw[..., 0], yy + raw[..., 1]]), None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    e0 = blur(cv2.absdiff(ref_g, pre).astype(np.float32), 8)
    e1 = blur(cv2.absdiff(ref_g, moved).astype(np.float32), 8)
    good = ((e1 < .8 * e0) & (e0 > 1.5) & (cv2.magnitude(raw[..., 0], raw[..., 1]) < 14)).astype(np.float32)
    fl = blur(raw * good[..., None], 10) / np.maximum(blur(good, 10), .25)[..., None]
    m = np.dstack([xx + fl[..., 0], yy + fl[..., 1]])
    m = cv2.remap(pts, m, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    inside = ((m[..., 0] >= 0) & (m[..., 0] <= w - 1) & (m[..., 1] >= 0) & (m[..., 1] <= h - 1)).astype(np.uint8)
    m = cv2.resize(m, (full.shape[1], full.shape[0]), interpolation=cv2.INTER_LINEAR) * 2 + .5
    out = cv2.remap(full, m, None, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)     # the only resampling
    return out, inside, info


def response(ref, others, ev):
    """Camera curve g(code) -> log2 exposure (Debevec equation on comparagrams, shared by B, G, R)."""
    rows, rhs, wts = [], [], []
    a = ref[::6, ::6].reshape(-1)
    for o, e in zip(others, ev):
        b = o[::6, ::6].reshape(-1)
        for z in range(3, 252):
            s = b[a == z]
            if s.size < 60:
                continue
            q1, q3 = np.percentile(s, [25, 75])
            zz = float(s[(s >= q1) & (s <= q3)].mean())
            if not 3 <= zz <= 251:
                continue
            i, r = int(zz), np.zeros(256)
            r[z] += 1
            r[i] -= 1 - (zz - i)
            r[min(i + 1, 255)] -= zz - i
            rows.append(r)
            rhs.append(-e)
            wts.append(min(np.sqrt(s.size), 60) / 60 * min(z, 255 - z, 60) / 60 * 4)
    c = np.arange(256) / 255.
    prior = np.log2(np.maximum(np.where(c <= .04045, c / 12.92, ((c + .055) / 1.055) ** 2.4), 1e-4))
    D = np.zeros((254, 256))
    for i in range(254):
        D[i, i:i + 3] = (1, -2, 1)
    wts = np.array(wts)
    A = np.vstack([np.array(rows) * wts[:, None], D * 60, np.eye(256) * .03])
    B = np.concatenate([np.array(rhs) * wts, D @ prior * 60, prior * .03])
    g = np.linalg.lstsq(A, B, rcond=None)[0]
    g = np.maximum.accumulate(g + np.arange(256) * 1e-5)
    return (g - g[118]).astype(np.float32)                  # 0 EV = mid grey


def merge(ref, frames, insides, ev, g, soft):
    """Radiance merge. Whatever disagrees with ref (people, water, leaves that moved) comes from ref only.

    soft[i]: frame i is blurrier than ref, so it may only add to areas without structure (it denoises flat sky).
    """
    lut = np.exp2(g).astype(np.float32)
    H, W = ref.shape[:2]
    c = np.arange(256, dtype=np.float32)

    def weight(e):                                          # longer exposure = less noise; fades out near clipping
        hi = np.clip((250 - c) / 35, 0, 1)
        return (2. ** e * hi * hi * (3 - 2 * hi) + 1e-4).astype(np.float32)

    w0 = cv2.LUT(max_channel(ref), weight(0.))
    num = cv2.LUT(ref, lut) * w0[..., None]
    den = w0
    gr = gray_half(ref)
    lr = cv2.LUT(gr, g)
    tol = cv2.LUT(gr, np.clip(1.6 - c / 25., .22, 1.2).astype(np.float32))      # EV; wider in noisy shadows
    clipped = half(max_channel(ref)) > 246
    edge = cv2.dilate(cv2.morphologyEx(cv2.GaussianBlur(lr, (0, 0), 2), cv2.MORPH_GRADIENT, ellipse(5)), ellipse(15))
    flat = (1 - smooth(edge, .10, .28)).astype(np.float32)
    ghosts = []
    for im, ins, e, sf in zip(frames, insides, ev, soft):
        li = cv2.LUT(gray_half(im), g) - np.float32(e)
        bad = np.abs(cv2.GaussianBlur(li - lr, (0, 0), 1.5)) > tol
        bad &= ~(clipped & (li > lr - .5))                  # ref clipped: a different reading is expected there
        bad = cv2.morphologyEx(bad.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        # join speckles so that a whole person or patch of water comes from one frame
        q = cv2.copyMakeBorder(half(half(bad * 255)), 20, 20, 20, 20, cv2.BORDER_CONSTANT)
        q = cv2.morphologyEx((q > 40).astype(np.uint8), cv2.MORPH_CLOSE, ellipse(19))[20:-20, 20:-20]
        bad |= cv2.resize(q, (W // 2, H // 2), interpolation=cv2.INTER_NEAREST)
        bad = cv2.dilate(bad | (1 - ins), ellipse(17))
        ghosts.append(float(bad.mean()))
        ok = np.clip(1 - cv2.GaussianBlur(bad.astype(np.float32), (0, 0), 4) * 1.3, 0, 1)
        if sf:
            ok = ok * flat
        w = cv2.LUT(max_channel(im), weight(e)) * cv2.resize(ok, (W, H), interpolation=cv2.INTER_LINEAR)
        num += cv2.LUT(im, lut) * (w * np.float32(2. ** -e))[..., None]
        den = den + w
    num /= den[..., None]
    return num, ghosts


# ---------------------------------------------------------------- tone mapping and finish
def guided_base(L, radius, eps, scale=4):
    """Edge-aware base layer: guided-filter coefficients at 1/scale size, applied to the full-size guide."""
    s = cv2.resize(L, (L.shape[1] // scale, L.shape[0] // scale), interpolation=cv2.INTER_AREA)
    k = (2 * max(radius // scale, 1) + 1,) * 2
    box = lambda x: cv2.blur(x, k, borderType=cv2.BORDER_REFLECT)
    m = box(s)
    a = box(s * s) - m * m
    a = a / (a + eps)
    b = m - a * m
    size = (L.shape[1], L.shape[0])
    a, b = (cv2.resize(box(x), size, interpolation=cv2.INTER_LINEAR) for x in (a, b))
    return a * L + b


def srgb(l):
    return np.where(l <= .0031308, l * 12.92, 1.055 * np.power(np.maximum(l, 1e-9), 1 / 2.4) - .055).astype(np.float32)


def curve_table(st, black):
    """EV (0 = mid grey) -> display code 0..1: sRGB, soft shoulder, S-curve, black point."""
    ev = np.linspace(-12, 8, 4001)
    l = .18 * 2 ** ev
    k = .55
    l = np.where(l < k, l, k + (1 - k) * (1 - np.exp(-(l - k) / (1 - k))))       # highlight roll-off
    c = np.where(l <= .0031308, l * 12.92, 1.055 * l ** (1 / 2.4) - .055)
    p = .47                                                                        # S-curve pivot
    sc = np.where(c < p, p * (c / p) ** (1 + st['s']), 1 - (1 - p) * ((1 - np.minimum(c, 1)) / (1 - p)) ** (1 + st['s']))
    return ev, np.clip((sc - black) / (1 - black), 0, 1).astype(np.float32)


def find_faces(R):
    """Frontal faces (also tilted) as (cx, cy, width) in full-size pixels; a skin check removes false hits."""
    f = 2400 / max(R.shape[:2])
    x = cv2.resize(R, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    x = srgb(np.clip(x * .30 / max(float(np.percentile(lum(x), 35)), .15), 0, 1))
    u = (x * 255).astype(np.uint8)
    ycc = cv2.cvtColor(u, cv2.COLOR_BGR2YCrCb)
    skin = ((ycc[..., 1] > 135) & (ycc[..., 1] < 180) & (ycc[..., 2] > 85) & (ycc[..., 2] < 130)).astype(np.float32)
    det = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_alt2.xml')
    h, w = skin.shape
    out = []
    for ang in (0, 25, -25):
        M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1)
        Mi = cv2.invertAffineTransform(M)
        g = cv2.warpAffine(ycc[..., 0], M, (w, h)) if ang else ycc[..., 0]
        for (a, b, c, d) in det.detectMultiScale(g, 1.1, 4, minSize=(28, 28)):
            cx, cy = Mi @ np.array([a + c / 2, b + d / 2, 1])
            r = max(int(c * .28), 2)
            p = skin[int(max(cy - r, 0)):int(cy + r), int(max(cx - r, 0)):int(cx + r)]
            if p.size and p.mean() > .55 and all(np.hypot(cx / f - q[0], cy / f - q[1]) > .6 * max(c / f, q[2]) for q in out):
                out.append((cx / f, cy / f, c / f))
    return out


def render(R, bv, strength, log=None):
    """R: linear BGR, 1.0 = mid grey of the base frame. Returns uint8 BGR."""
    st = STYLE[strength]
    size, full = max(R.shape[:2]), (R.shape[1], R.shape[0])
    up = lambda x: cv2.resize(x, full, interpolation=cv2.INTER_LINEAR)
    # white balance: pull bright, nearly colourless areas (overcast sky) part of the way to neutral
    q = R[::8, ::8].reshape(-1, 3)
    qy = q @ np.float32([.0722, .7152, .2126])
    b = q[(qy > np.percentile(qy, 60)) & (qy < np.percentile(qy, 99))]
    m = np.median(b, 0)
    spread = float(np.percentile(b.max(1) / np.maximum(b.min(1), 1e-4), 90))
    wb = np.clip((m[1] / m) ** (.45 * (1 - smooth(spread, 1.8, 2.6))), .92, 1.06)  # colourful light is left alone
    wb = np.float32(wb / (wb @ np.float32([.0722, .7152, .2126])))
    L = cv2.log(np.maximum(lum(R), 2. ** -11)) * np.float32(1 / np.log(2))
    B = guided_base(L, size // 24, .35)
    # scene statistics on the base layer
    s = B[::8, ::8].ravel()
    lo, hi = (float(v) for v in np.percentile(s, [2, 97]))
    lowkey = float(1 - smooth(bv, 0., 4.))                                        # dusk and night stay dark
    blown = float((s > 3.3).mean())                                              # brighter than the base frame can hold
    hi = min(hi, 3.3)
    c = float(np.clip((st['span'] + 1.0 * lowkey) / max(hi - lo, .1), .56, 1.))
    top = st['hi'] - (st['hi'] - .85) * lowkey
    top += .9 * float(smooth(blown, .05, .25))                                   # nothing to save there: clean white, not grey
    f = lambda x: top + (x - hi) * c
    dark = s[s < hi - 1.4]
    subj = float(np.median(f(dark))) if dark.size > .08 * s.size else 0.
    lift = float(np.clip(st['subj'] - 1.0 * lowkey - subj, 0, .75))
    Bt = f(B)
    Bt += np.float32(lift) * (1 - smooth(Bt, -1.2, 1.2))                          # shadows only, sky untouched
    # soft shoulder on the base layer: the brightest strip of sky keeps its place below white; its texture lives in L - B
    knee, room = top - ROLL['knee'], ROLL['room']
    x = np.maximum(Bt - knee, 0)
    real = (1 - smooth(B, 2.9, 3.5)) * np.float32(1 - smooth(blown, .05, .25))   # truly clipped light stays white
    Bt -= (x - room * (1 - np.exp(-x / room))) * real
    del x, real
    # faces: dodge them (and softly the person below) to a portrait level; the edge-aware base keeps the sky out
    D = L - B
    sc, levels, faces = 8, [], find_faces(R)
    if faces:
        gy, gx = np.mgrid[0:full[1] // sc, 0:full[0] // sc].astype(np.float32) * sc
        need = np.zeros_like(gx)
        for cx, cy, w in faces:
            r = int(w * .3)
            box = np.s_[max(int(cy) - r, 0):int(cy) + r, max(int(cx) - r, 0):int(cx) + r]
            now = float(np.median(Bt[box] + D[box]))
            want = float(np.clip(st['face'] - .8 * lowkey - now, 0, 1.3))
            levels.append([int(cx), int(cy), int(w), round(now, 2), round(want, 2)])
            dy = gy - cy
            dy = np.where(dy > 0, dy / 3.2, dy / 1.5)
            need = np.maximum(need, want * np.exp(-.5 * (((gx - cx) / (1.25 * w)) ** 2 + (dy / w) ** 2)))
        need = cv2.GaussianBlur(need.astype(np.float32), (0, 0), max(faces[0][2] / sc * .3, 1))
        Bt += up(need) * (1 - smooth(Bt, .2, 1.2))
    # local contrast: fine detail + a mid-size clarity band; skin keeps its original texture
    mid = B - up(cv2.GaussianBlur(cv2.resize(B, None, fx=.125, fy=.125, interpolation=cv2.INTER_AREA), (0, 0), size / 8 / 18))
    rb = R[..., 2] / np.maximum(R[..., 0], 1e-4)
    rg = R[..., 2] / np.maximum(R[..., 1], 1e-4)
    skin = (smooth(rg, 1.15, 1.4) * (1 - smooth(rg, 2.2, 3.0)) * smooth(rb, 1.3, 1.8) * (1 - smooth(rb, 5., 8.))).astype(np.float32)
    del rb, rg
    skin = up(cv2.GaussianBlur(cv2.resize(skin, None, fx=.25, fy=.25, interpolation=cv2.INTER_AREA), (0, 0), size / 4 / 500))
    sky = smooth(Bt, .3, 1.3) * np.float32(1 - lowkey) * (1 - .8 * skin)                      # bright areas: more cloud structure
    gain = 1 + np.float32(st['detail'] - 1) * (1 - .8 * skin) * smooth(L, -6.5, -4.)      # not in deep-shadow noise
    E = Bt + D * (gain + ROLL['detail'] * sky) + (np.float32(st['clarity']) * (1 - .7 * skin) + ROLL['clarity'] * sky) * np.clip(mid, -1, 1)
    del Bt, B, D, mid, gain, sky
    # curve: half on luminance (keeps colour), half per channel (natural highlight desaturation)
    ev, code = curve_table(st, 0.)
    black = float(np.clip(np.percentile(np.interp(E[::8, ::8], ev, code), st['black']) - .012, 0, .12))
    ev, code = curve_table(st, black)
    zero = np.zeros_like(E)
    lut = lambda x: cv2.remap(code[None], np.clip((x + 12) * 200, 0, 4000), zero, cv2.INTER_LINEAR)
    yc = lut(E)
    E -= L
    del L
    out = np.empty(R.shape, np.float32)
    for i in range(3):
        out[..., i] = lut(cv2.log(np.maximum(R[..., i] * wb[i], 2. ** -12)) * np.float32(1 / np.log(2)) + E)
    del E, zero
    yo = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
    out *= (1 + .5 * np.clip(yc / np.maximum(yo, 1e-3) - 1, -.5, .5))[..., None]
    # vibrance: weak colours gain more than strong ones
    yo = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
    mx, mn = max_channel(out), cv2.min(cv2.min(out[..., 0], out[..., 1]), out[..., 2])
    sat = (mx - mn) / np.maximum(mx, .02)
    k = 1 + np.float32(st['vib']) * (1 - smooth(sat, .25, .75)) * (1 - .6 * skin) * smooth(yo, .02, .12)
    del mx, mn, sat
    # light luminance sharpening, not in noise or on skin
    hf = yo - cv2.GaussianBlur(yo, (0, 0), 1.1)
    hf = np.sign(hf) * np.maximum(np.abs(hf) - .004, 0)
    hf = np.clip(hf, -.06, .06) * np.float32(st['sharp']) * (1 - .6 * skin) * smooth(yo, .04, .2)
    for i in range(3):
        out[..., i] = yo + (out[..., i] - yo) * k + hf
    if log is not None:
        log.update(lo=lo, hi=hi, compress=c, top=top, subj=subj, lift=lift, lowkey=lowkey, blown=blown, black=black,
                   spread=spread, wb=[round(float(v), 3) for v in wb], faces=levels)
    return (np.clip(out, 0, 1) * 255 + .5).astype(np.uint8)


def keep_skin(img, ref, faces):
    """Skin keeps the colour of the camera's own frame `ref` (same geometry as img); its lightness may rise a little, never fall.

    Tone mapping turns sunlit skin orange, pink or blotchy, and nobody sees it on a thumbnail. The mask is skin colour x the
    surroundings of the face boxes. Without a face nothing changes: sand, wood and sunsets have skin colours too.
    Returns (image, share of the photo that was protected).
    """
    if not len(faces):
        return img, 0.
    H, W = img.shape[:2]
    near = np.zeros((H // 8, W // 8), np.float32)
    for x, y, w, h in (f[:4] / 8 for f in faces):
        a = np.zeros_like(near)
        cv2.ellipse(a, (int(x + w / 2), int(y + h / 2)), (int(w * 1.5), int(h * 1.5)), 0, 0, 360, 1, -1)
        near = np.maximum(near, cv2.GaussianBlur(a, (0, 0), max(w * .3, 1)))
    small = cv2.resize(ref, (W // 4, H // 4), interpolation=cv2.INTER_AREA)
    y, cr, cb = cv2.split(cv2.cvtColor(small, cv2.COLOR_BGR2YCrCb).astype(np.float32))
    ramp = lambda v, a, b, c, d: np.clip((v - a) / (b - a), 0, 1) * np.clip((d - v) / (d - c), 0, 1)
    m = cv2.GaussianBlur(ramp(cr, 131, 137, 168, 176) * ramp(cb, 92, 100, 126, 130) * np.clip((y - 35) / 25, 0, 1), (0, 0), 5)
    g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    box = lambda v: cv2.blur(v, (25, 25), borderType=cv2.BORDER_REFLECT)     # guided filter: the mask follows the edges of the photo
    mg, mm = box(g), box(m)
    a = (box(g * m) - mg * mm) / (box(g * g) - mg * mg + 1e-3)
    m = np.clip(box(a) * g + box(mm - a * mg), 0, 1) * (.35 + .65 * cv2.resize(near, (W // 4, H // 4)))
    m = cv2.resize(m, (W, H), interpolation=cv2.INTER_LINEAR)
    out = np.empty_like(img)
    for i in range(0, H, 500):                               # in strips: Lab floats of the whole photo need 1 GB
        s = np.s_[i:i + 500]
        old, new = (cv2.cvtColor(v[s].astype(np.float32) / 255, cv2.COLOR_BGR2LAB) for v in (ref, img))
        k = m[s][..., None]
        new[..., 1:] += .9 * k * (old[..., 1:] - new[..., 1:])
        up = new[..., :1] > old[..., :1]
        new[..., :1] += np.where(up, .35 * k, np.minimum(1.5 * k, 1)) * (old[..., :1] - new[..., :1])
        out[s] = np.clip(cv2.cvtColor(new, cv2.COLOR_LAB2BGR) * 255 + .5, 0, 255).astype(np.uint8)
    return out, float((m > .5).mean())


def exposure_steps(ex):
    """EV of every frame (base, dark, bright) relative to the first. The bias is exact; shutter and ISO in EXIF are rounded to 1/3 EV."""
    if any(not e.get(k) for e in ex for k in ('t', 'iso')):
        raise Refused('missing exposure data in EXIF')
    v = [np.log2(e['t'] * e['iso'] / (e['f'] or 1) ** 2) for e in ex]
    b = [e['bias'] for e in ex]
    if None not in b and b[1] != b[0] != b[2] and all(abs((b[i] - b[0]) - (v[i] - v[0])) < .4 for i in (1, 2)):
        v = b
    return [float(x - v[0]) for x in v]


# ---------------------------------------------------------------- one set
def faces_level(img, faces):
    """Median brightness inside each face box."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    out = []
    for f in faces:
        x, y, w, h = (int(v) for v in f[:4])
        c = g[max(y + h // 5, 0):y + h, max(x + w // 6, 0):x + w - w // 6]
        out.append(float(np.median(c)) if c.size else 0.)
    return out


def read_set(paths, ex):
    """The three frames, their exposure steps, sharpness and grey copies, and which frame is the reference."""
    ev = exposure_steps(ex)
    if not (ev[1] < -.2 and ev[2] > .2):
        raise Refused(f'frame roles do not match EXIF: dark {ev[1]:+.2f} EV, bright {ev[2]:+.2f} EV')
    img = [load(p) for p in paths]
    if len({i.shape for i in img}) != 1:
        raise Refused('the frames have different sizes')
    g = [gray_half(i) for i in img]
    g = [g[0]] + [hist_match(x, g[0]) for x in g[1:]]
    sh = [sharpness(x) for x in g]
    if max(sh) < 2.:
        raise Refused(f'no sharp frame (best sharpness {max(sh):.2f}, needs 2.0)')
    return img, g, ev, sh, int(np.argmax(sh)) if max(sh) > 1.12 * sh[0] else 0


def finish(R, refimg, curve, ev_ref, bv, strength):
    """Tone, skin and the checks on the result. R: linear light on the scale of the reference frame. Returns (uint8 BGR, report)."""
    R *= np.float32(2. ** -ev_ref)                           # 1.0 = mid grey of the base frame
    # the reference frame as the camera would have shown it at the base exposure: the yardstick for skin and brightness
    before = refimg if ev_ref == 0 else cv2.LUT(refimg, np.interp(curve - ev_ref, curve, np.arange(256)).round().astype(np.uint8))
    faces, log = detect_faces(before, 1600), {}
    out, skin = keep_skin(render(R, 5. if bv is None else bv, strength, log), before, faces)
    pair = [cv2.resize(x, None, fx=.125, fy=.125, interpolation=cv2.INTER_AREA) for x in (before, out)]
    mean, black = [float(x.mean()) for x in pair], [float((x.max(2) < 8).mean()) for x in pair]
    face = [faces_level(x, faces) for x in (before, out)]
    if mean[1] < .6 * mean[0] or black[1] > black[0] + .1:
        raise Refused(f'the result is too dark: mean {mean[0]:.0f} -> {mean[1]:.0f}, black area {black[0]:.0%} -> {black[1]:.0%}')
    if any(b < .9 * a and b < 85 for a, b in zip(*face)):    # a well lit face may lose a little
        raise Refused(f'a dark face became darker: {[round(v) for v in face[0]]} -> {[round(v) for v in face[1]]}')
    return out, dict(mean=mean, black=black, faces=face, face_boxes=[[int(v) for v in f[:4]] for f in faces], skin=skin, tone=log)


def merge_set(paths, ex, strength):
    """paths and ex in the order base, dark, bright. Returns (uint8 BGR, report) or raises Refused."""
    img, g, ev, sh, ref = read_set(paths, ex)
    oth = [i for i in range(3) if i != ref]
    feat = features(g[ref])
    with ThreadPoolExecutor(2) as pool:
        res = list(pool.map(lambda i: align(g[ref], feat, g[i], img[i]), oth))
    for i, (_, _, n) in zip(oth, res):
        if not (n['matches'] >= 60 and n['inliers'] > .4 and n['resid'] < 2.5):
            raise Refused(f"the scene moved too much for a real merge: {ROLES[i]} against {ROLES[ref]} has {n['matches']} matches, "
                          f"{n['inliers']:.0%} inliers, {n['resid']:.1f} px left")
    rev = [ev[i] - ev[ref] for i in oth]
    frames, insides, refimg = [r[0] for r in res], [r[1] for r in res], img[ref]
    soft = [sh[i] < .88 * sh[ref] for i in oth]
    info = [r[2] for r in res]
    del img, res
    curve = response(refimg, frames, rev)
    R, ghosts = merge(refimg, frames, insides, rev, curve, soft)
    if min(ghosts) > .85:
        raise Refused(f'only one frame is usable ({min(ghosts):.0%} of the others disagrees); that would be a fake HDR')
    # the plain merge must be as bright as the reference frame: a scaling error shows here, before tone mapping can hide it
    expected = cv2.LUT(cv2.cvtColor(refimg[::8, ::8], cv2.COLOR_BGR2GRAY), curve)
    off = float(np.median(np.log2(np.maximum(lum(R[::8, ::8]), 1e-6)) - expected))
    if abs(off) > .5:
        raise Refused(f'the plain merge is {off:+.1f} EV away from the reference frame; the input scale is wrong')
    del frames
    out, report = finish(R, refimg, curve, ev[ref], ex[0]['bv'], strength)
    return out, dict(report, ref=ROLES[ref], sharp=sh, ev=ev, align=info, from_reference_only=ghosts, soft=soft, plain_merge_ev=off)


def edit_set(paths, ex, strength):
    """Tone edit of the reference frame alone, for a set that cannot merge. No HDR: nothing comes from the other two frames."""
    img, _, ev, sh, ref = read_set(paths, ex)
    refimg = img[ref]
    del img
    curve = np.interp(np.arange(256), *CURVE).astype(np.float32)     # frames that moved cannot tell the camera's own curve
    out, report = finish(cv2.LUT(refimg, np.exp2(curve)), refimg, curve, ev[ref], ex[0]['bv'], strength)
    return out, dict(report, ref=ROLES[ref], sharp=sh, ev=ev)


# ---------------------------------------------------------------- command line
def tidy(v):
    return round(v, 3) if isinstance(v, float) else {k: tidy(x) for k, x in v.items()} if isinstance(v, dict) else [tidy(x) for x in v] if isinstance(v, (list, tuple)) else v


def job(args):
    name, kind, paths, ex, strength, out, sheets = args
    t0 = time.time()
    try:
        img, report = (merge_set if kind == 'hdr' else edit_set)(paths, ex, strength)
        src = paths[ROLES.index(report['ref'])]
        write_jpeg(out, img, paths[0] if kind == 'hdr' else src, 'photo-video-ingest ' + ('hdr' if kind == 'hdr' else 'single-frame edit'))
        title = f'HDR {strength}' if kind == 'hdr' else f'EDIT of this one frame, no HDR, {strength}'
        sheet = compare_sheet(load(src), img, (f"{stem(src)} ORIGINAL ({report['ref']} frame)", title), report['face_boxes'])
        save_sheets([sheet], sheets, name, 1, 1)
        return name, dict(report, seconds=time.time() - t0), None
    except Refused as e:
        return name, None, str(e)
    except Exception as e:                                   # one broken file must not stop the batch, but it is reported
        return name, None, f'ERROR {type(e).__name__}: {e}'


def number_or_none(v):
    return float(v) if v not in ('', None) else None


def usable(lib, index, where):
    """set -> (base, dark, bright) for complete sets that are still in the inbox or album."""
    out, left = {}, {}
    for b, names in brackets(index).items():
        role = {index[n]['role']: n for n in names}
        if any(n not in where or where[n].startswith('_review') for n in names):
            left[b] = 'its frames are in a review folder'
        elif not {'base', 'dark', 'bright'} <= set(role):
            left[b] = f'only {len(names)} frames'
        else:
            out[b] = tuple(role[k] for k in ('base', 'dark', 'bright'))
    return out, left


def refused_sets(lib):
    """set -> reason, for sets that render refused and that never gave an HDR."""
    merged = {r['set'] for r in read_jsonl(lib.meta('derived.jsonl')) if r['kind'] == 'hdr'}
    return {r['set']: r['why'] for r in read_jsonl(lib.meta('refused.jsonl')) if r['set'] not in merged}


def contrast(path):
    """Stops between the brightest tenth and the darkest fifth of the frame, and the share of burnt-out white."""
    g = cv2.cvtColor(load(path, 8), cv2.COLOR_BGR2GRAY)
    hi, lo = (float(v) for v in np.percentile(g, [90, 20]))
    linear = lambda v: v / 255 / 12.92 if v < 10 else ((v / 255 + .055) / 1.055) ** 2.4
    return float(np.log2(linear(max(hi, 1)) / linear(max(lo, 1)))), float((g > 250).mean())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('list', 'render', 'edit'))
    add_lib(ap)
    ap.add_argument('--sets', nargs='+', help='bracket IDs, or the name of any frame of a set')
    ap.add_argument('--all', action='store_true', help='render: every usable set; edit: every refused set. Needs --owner-said')
    ap.add_argument('--version', help='name of the new folder inside _preview, for example hdr-v1; a changed look gets a new version')
    ap.add_argument('--strength', choices=list(STYLE), default='natural')
    ap.add_argument('--owner-said', help='the owner\'s own words about the first full-size result')
    ap.add_argument('--jobs', type=int, default=1, help='sets at the same time, about 3 GB of memory each (default 1)')
    a = ap.parse_args()
    lib = Library(a.lib)
    index, where = lib.index(), lib.locate()
    sets, left = usable(lib, index, where)
    path = lambda n: lib.abs(where[n])
    if a.command == 'list':
        rows = sorted(((c - 10 * max(burnt - .1, 0), c, burnt, b) for b in sets for c, burnt in [contrast(path(sets[b][0]))]), reverse=True)
        print('set      base frame        contrast  burnt out  folder        (best candidates first)')
        for _, c, burnt, b in rows:
            print(f'{b:8} {sets[b][0]:16} {c:4.1f} stops {burnt:9.0%}   {folder_of(where[sets[b][0]]) or "_inbox"}')
        for b, why in left.items():
            print(f'{b:8} not usable: {why}')
        for b, why in refused_sets(lib).items():
            if b in sets:
                print(f'{b:8} render refused it: {why}')
        return
    kind = 'hdr' if a.command == 'render' else 'edit'
    check_model()
    if not a.version or not a.version.replace('-', '').replace('_', '').replace('.', '').isalnum():
        die(f'--version needs a simple name such as {kind}-v1')
    made = read_jsonl(lib.meta('derived.jsonl'))
    if any(r['version'] == a.version and r['kind'] != kind for r in made):
        die(f'{a.version} holds other results; HDR photos and single-frame edits need separate versions')
    if a.all:
        if not a.owner_said:
            die(f'{a.command} one set first, show the owner the photo at full size, then repeat with --all --owner-said "their words"')
        if not any(r['kind'] == kind and r['strength'] == a.strength for r in made):
            die(f'no {a.strength} {kind} result exists yet, so the owner cannot have seen one. Run {a.command} for one set first')
        lib.approve(f'{kind} look {a.strength}, all sets, {a.version}', a.owner_said)
        todo = {b: s for b, s in sets.items() if in_album(where[s[0]])}
    elif a.sets:
        ids = {index[n]['bracket'] for n in lib.names(a.sets, index, where) if n in index} - {''}
        for b in ids - set(sets):
            print(f'{b}: not usable, {left[b]}')
        todo = {b: sets[b] for b in ids & set(sets)}
    else:
        die('--sets or --all is needed')
    if kind == 'edit':
        waiting = refused_sets(lib)
        for b in sorted(set(todo) - set(waiting)):
            if a.sets:
                print(f'{b}: no edit, because render has not refused this set. A set that can merge gets a real HDR')
        todo = {b: s for b, s in todo.items() if b in waiting}
    ready = {r['set'] for r in made if r['version'] == a.version}
    if ready & set(todo):
        print(f'{len(ready & set(todo))} sets of {a.version} are finished already and are skipped')
    todo = {b: s for b, s in sorted(todo.items()) if b not in ready}
    if not todo:
        die(f'nothing to {a.command}')
    jobs, sheets = [], lib.meta('sheets', a.version)
    for b, s in todo.items():
        ex = [dict(t=number_or_none(index[n]['et']), f=number_or_none(index[n]['f']), iso=number_or_none(index[n]['iso']),
                   bias=number_or_none(index[n]['bias']), bv=number_or_none(index[n]['bv'])) for n in s]
        out = f"{PREVIEW}/{a.version}/{folder_of(where[s[0]])}/{stem(s[0])}_{'HDR' if kind == 'hdr' else 'edit'}.jpg".replace('//', '/')
        jobs.append((b, kind, [path(n) for n in s], ex, a.strength, lib.abs(out), sheets))
        drop_unrecorded(lib, [out])
    good, refused = 0, []
    with ProcessPoolExecutor(max(1, a.jobs)) as pool:
        for (name, report, why), j in zip(pool.map(job, jobs), jobs):
            if why:
                refused.append((name, why))
                print(f"{name}: NO {'HDR' if kind == 'hdr' else 'EDIT'} - {why}", flush=True)
                if kind == 'hdr' and not why.startswith('ERROR'):
                    append_jsonl(lib.meta('refused.jsonl'), dict(ts=now(), set=name, why=why))
                continue
            good += 1
            out = os.path.relpath(j[5], lib.root).replace(os.sep, '/')
            append_jsonl(lib.meta('derived.jsonl'), dict(ts=now(), kind=kind, version=a.version, strength=a.strength, set=name, out=out,
                                                          replaces=brackets(index)[name], sha256=sha256(j[5]), report=tidy(report)))
            print(f"{name}: {'' if kind == 'hdr' else 'SINGLE-FRAME EDIT, no HDR: '}{out}  ({report['seconds']:.0f} s, reference {report['ref']}, mean {report['mean'][0]:.0f} -> {report['mean'][1]:.0f})", flush=True)
    what = 'HDR photos' if kind == 'hdr' else 'single-frame edits (no HDR; tell the owner so)'
    print(f'\n{good} {what} in {lib.abs(PREVIEW + "/" + a.version)}\ncomparison sheets in {sheets}\nLook at every sheet, faces at 100 % too, then show the owner the photos.')
    if refused:
        print(f'{len(refused)} sets stay as they are: {[n for n, _ in refused]}')
        if kind == 'hdr':
            print('Offer the owner a tone edit of one frame for them: hdr.py edit')
    sys.exit(1 if not good or any(w.startswith('ERROR') for _, w in refused) else 0)


if __name__ == '__main__':
    main()
