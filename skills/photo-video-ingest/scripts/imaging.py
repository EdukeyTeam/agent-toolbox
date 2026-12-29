"""Shared image helpers: loading, writing with metadata, faces, labels and tiles for sheets."""
import hashlib
import os

import cv2
import numpy as np
import piexif
from PIL import Image, ImageDraw, ImageFont

from common import die

MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'assets', 'face_detection_yunet_2023mar.onnx')
MODEL_SHA = '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'
MODEL_URL = 'https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa/models/face_detection_yunet/face_detection_yunet_2023mar.onnx'


def check_model():
    """The face model protects heads and judges faces, so a missing or changed file stops the run."""
    if os.path.exists(MODEL):
        with open(MODEL, 'rb') as f:
            if hashlib.sha256(f.read()).hexdigest() == MODEL_SHA:
                return
    die(f'face model missing or damaged. Download {MODEL_URL} to {os.path.normpath(MODEL)} (SHA-256 {MODEL_SHA})')


def load(path, reduced=1):
    flag = {1: cv2.IMREAD_COLOR, 2: cv2.IMREAD_REDUCED_COLOR_2, 4: cv2.IMREAD_REDUCED_COLOR_4, 8: cv2.IMREAD_REDUCED_COLOR_8}[reduced]
    im = cv2.imread(path, flag)
    if im is None:
        raise ValueError(f'cannot read {path}')
    return im


def detect_faces(im, long_edge=1000):
    """YuNet rows (x, y, w, h, landmarks, score) in the pixels of im."""
    r = long_edge / max(im.shape[:2])
    s = cv2.resize(im, None, fx=r, fy=r, interpolation=cv2.INTER_AREA)
    _, f = cv2.FaceDetectorYN.create(MODEL, '', (s.shape[1], s.shape[0]), 0.7, 0.3, 50).detect(s)
    return [] if f is None else [np.concatenate([b[:14] / r, b[14:]]) for b in f]


def write_jpeg(path, img, src, software):
    """Quality 95, 4:4:4, upright, with the EXIF, colour profile and file time of src. Refuses to overwrite."""
    if os.path.lexists(path):
        die(f'{path} already exists; use a new --version')
    with Image.open(src) as o:
        icc = o.info.get('icc_profile')
    d = piexif.load(src)
    d['0th'][piexif.ImageIFD.Orientation] = 1                # OpenCV already turned the pixels upright
    d['0th'][piexif.ImageIFD.Software] = software.encode()
    d['Exif'][piexif.ExifIFD.PixelXDimension], d['Exif'][piexif.ExifIFD.PixelYDimension] = img.shape[1], img.shape[0]
    d['Exif'].pop(piexif.ExifIFD.MakerNote, None)            # its internal offsets break when it is moved
    d['1st'], d['thumbnail'] = {}, None
    if isinstance(d['Exif'].get(piexif.ExifIFD.SceneType), int):     # piexif reads this tag as a number but only writes bytes
        d['Exif'][piexif.ExifIFD.SceneType] = bytes([d['Exif'][piexif.ExifIFD.SceneType]])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = path + '.part'
    kw = {'icc_profile': icc} if icc else {}
    Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).save(part, 'JPEG', quality=95, subsampling=0, exif=piexif.dump(d), **kw)
    st = os.stat(src)
    os.utime(part, (st.st_atime, st.st_mtime))
    with open(part, 'rb+') as f:                             # on disk before it gets its name, so a crash leaves no half photo behind a record
        os.fsync(f.fileno())
    os.rename(part, path)


# ---------------------------------------------------------------- sheets
def fit(im, w, h):
    """Scale to fit and centre on dark grey; never crops."""
    s = min(w / im.shape[1], h / im.shape[0])
    x = cv2.resize(im, (max(1, round(im.shape[1] * s)), max(1, round(im.shape[0] * s))), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    out = np.full((h, w, 3), 24, np.uint8)
    y0, x0 = (h - x.shape[0]) // 2, (w - x.shape[1]) // 2
    out[y0:y0 + x.shape[0], x0:x0 + x.shape[1]] = x
    return out


def crop(im, cx, cy, w, h):
    """w x h pixels at 100 % around a point, shifted to stay inside the photo."""
    w, h = int(min(w, im.shape[1])), int(min(h, im.shape[0]))
    x = int(min(max(cx - w / 2, 0), im.shape[1] - w))
    y = int(min(max(cy - h / 2, 0), im.shape[0] - h))
    return im[y:y + h, x:x + w]


def sharpest_spot(im):
    """Centre of the 1/8 x 1/8 tile with the most fine detail."""
    g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype(np.float32)
    e = cv2.resize(cv2.Laplacian(cv2.GaussianBlur(g, (0, 0), .8), cv2.CV_32F) ** 2, (8, 8), interpolation=cv2.INTER_AREA)
    j, i = divmod(int(e.argmax()), 8)
    return (i + .5) * im.shape[1] / 8, (j + .5) * im.shape[0] / 8


def label(im, text, colour=(255, 255, 255), size=20):
    """A text bar above the tile (any script, unlike OpenCV's own fonts)."""
    bar = Image.new('RGB', (im.shape[1], size + 10), (0, 0, 0))
    font = ImageFont.load_default(size)
    draw = ImageDraw.Draw(bar)
    while size > 11 and draw.textlength(text, font=font) > im.shape[1] - 10:
        size -= 1
        font = ImageFont.load_default(size)
    draw.text((5, 3), text, fill=colour, font=font)
    return np.vstack([cv2.cvtColor(np.asarray(bar), cv2.COLOR_RGB2BGR), im])


def grid(tiles, cols):
    h, w = max(t.shape[0] for t in tiles), max(t.shape[1] for t in tiles)
    pad = [cv2.copyMakeBorder(t, 3, h - t.shape[0] + 3, 3, w - t.shape[1] + 3, cv2.BORDER_CONSTANT, value=(60, 60, 60)) for t in tiles]
    while len(pad) % cols:
        pad.append(np.full_like(pad[0], 60))
    return np.vstack([np.hstack(pad[i:i + cols]) for i in range(0, len(pad), cols)])


def save_sheets(tiles, folder, name, cols, rows):
    """Write name-01.jpg, name-02.jpg ... and return the paths. Sheets are working files and may be replaced."""
    os.makedirs(folder, exist_ok=True)
    paths, per = [], cols * rows
    for i in range(0, len(tiles), per):
        p = os.path.join(folder, f'{name}-{i // per + 1:02d}.jpg')
        with open(p, 'wb') as f:                             # cv2.imwrite fails on non-ASCII paths on Windows
            f.write(cv2.imencode('.jpg', grid(tiles[i:i + per], cols), [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes())
        paths.append(p)
    return paths


def compare_sheet(a, b, names, faces=()):
    """Two versions of one photo: whole frames on top, then the largest face, the brightest and the darkest textured area at 100 %.

    faces: boxes (x, y, w, h) in the pixels of a and b. Damaged skin does not show on the whole frames.
    """
    H, W = a.shape[:2]
    if b.shape[:2] != (H, W):
        return np.hstack([label(fit(a, 900, 700), names[0]), label(fit(b, 900, 700), names[1])])
    g = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    mean = cv2.resize(g, (6, 4), interpolation=cv2.INTER_AREA)
    dev = np.sqrt(np.maximum(cv2.resize(g * g, (6, 4), interpolation=cv2.INTER_AREA) - mean * mean, 0))
    rows = [np.hstack([label(fit(x, 900, 620), n) for x, n in zip((a, b), names)])]
    if len(faces):
        x, y, w, h = (int(v) for v in max(faces, key=lambda f: f[2] * f[3])[:4])
        high = min(max(480, int(h * 1.3)), 1200, H)
        rows.append(np.hstack([label(fit(crop(i, x + w / 2, y + h / 2, 900, high), 900, high), f'{n}: largest face, 100 %') for i, n in zip((a, b), names)]))
    for title, score in (('brightest area, 100 %', np.where((dev > 4) & (np.arange(4)[:, None] < 2), mean, -1)),
                         ('darkest area, 100 %', np.where(dev > 8, 255 - mean, -1))):
        j, i = divmod(int(score.argmax()), 6)
        rows.append(np.hstack([label(fit(crop(x, (i + .5) * W / 6, (j + .5) * H / 4, 900, 480), 900, 480), f'{n}: {title}') for x, n in zip((a, b), names)]))
    return np.vstack(rows)
