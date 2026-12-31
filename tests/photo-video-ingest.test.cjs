const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { before, after, describe, test } = require('node:test');

const root = path.resolve(__dirname, '..');
const skill = path.join(root, 'skills/photo-video-ingest');
const scripts = path.join(skill, 'scripts');
const requirements = path.join(scripts, 'requirements.txt');
const windows = process.platform === 'win32';
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'photo-ingest-'));
const home = path.join(work, 'home');                        // an empty home: the copy script looks into the Trash
const env = { ...process.env, PYTHONDONTWRITEBYTECODE: '1', PYTHONIOENCODING: 'utf-8', HOME: home, USERPROFILE: home };
after(() => fs.rmSync(work, { recursive: true, force: true }));

// The image scripts need the pinned packages. Use PHOTO_INGEST_PYTHON when set; otherwise install them once into
// node_modules/.cache, so `npm ci && npm test` really runs these tests on a clean checkout, also in CI.
function pinnedPython() {
  const imports = ['-c', 'import cv2, numpy, piexif, PIL'];
  if (process.env.PHOTO_INGEST_PYTHON) return process.env.PHOTO_INGEST_PYTHON;
  const key = crypto.createHash('sha256').update(fs.readFileSync(requirements)).digest('hex').slice(0, 12);
  const dir = path.join(root, 'node_modules/.cache', `photo-video-ingest-${key}`);
  const python = path.join(dir, windows ? 'Scripts/python.exe' : 'bin/python');
  if (spawnSync(python, imports).status === 0) return python;
  const install = (cmd, args) => spawnSync(cmd, args, { encoding: 'utf8', timeout: 600000 });
  if (install('uv', ['--version']).status === 0) {
    install('uv', ['venv', '-q', '--clear', '--python', '3.12', dir]);
    install('uv', ['pip', 'install', '-q', '--python', python, '-r', requirements]);
  } else {
    install(process.env.PYTHON || (windows ? 'python' : 'python3'), ['-m', 'venv', '--clear', dir]);
    install(python, ['-m', 'pip', 'install', '-q', '--disable-pip-version-check', '-r', requirements]);
  }
  const check = spawnSync(python, imports, { encoding: 'utf8' });
  assert.equal(check.status, 0, `could not install ${requirements}; set PHOTO_INGEST_PYTHON to a Python that has it\n${check.stderr}`);
  return python;
}

// A synthetic memory card. Good for file safety and arithmetic; it says nothing about how good a real photo looks.
const CARD = String.raw`
import datetime, os, struct, sys
import cv2, numpy as np, piexif
W, H = 3000, 2000

def noise(rng, cell):
    return cv2.resize(rng.random((H // cell + 2, W // cell + 2), np.float32), (W, H), interpolation=cv2.INTER_CUBIC)

def scene(seed, tilt=0., sea=True):
    """Linear light, 1 = white of the base exposure: bright sky with clouds above water or dark textured ground."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    line = H * .45 - (xx - W / 2) * np.tan(np.radians(tilt))      # a photo turned anticlockwise needs a clockwise correction
    sky = (.55 + .5 * noise(rng, 400) + .12 * noise(rng, 90))[..., None] * np.float32([1.05, 1., .93])
    fine = sum(noise(rng, c) for c in (3, 6, 12, 40)) / 4
    ground = (.10 + .12 * fine)[..., None] * (np.float32([1.6, 1.15, .7]) if sea else np.float32([.6, 1., 1.05]))
    if not sea:
        ground = np.ascontiguousarray(ground * .5)
        for _ in range(250):
            x, y, r = int(rng.integers(0, W)), int(rng.integers(H // 2, H)), int(rng.integers(8, 60))
            cv2.rectangle(ground, (x, y), (x + r, y + r), [float(v) for v in rng.random(3) * .25], -1)
    edge = 1 / (1 + np.exp(-np.clip(yy - line, -30, 30) / .7))
    return sky * (1 - edge[..., None]) + ground * edge[..., None]

def shoot(light, ev=0., seed=0, shift=(0, 0), blur=0., smear=0):
    x = light * 2. ** ev
    if shift != (0, 0):
        x = cv2.warpAffine(x, np.float32([[1, 0, shift[0]], [0, 1, shift[1]]]), (W, H), borderMode=cv2.BORDER_REFLECT)
    if blur:
        x = cv2.GaussianBlur(x, (0, 0), blur)
    if smear:
        k = np.eye(smear, dtype=np.float32) / smear               # diagonal: edges of buildings do not hide it
        x = cv2.filter2D(x, -1, k)
    x = np.clip(x, 0, 1)
    x = np.where(x <= .0031308, x * 12.92, 1.055 * np.maximum(x, 1e-6) ** (1 / 2.4) - .055) * 255
    return np.clip(x + np.random.default_rng(seed).normal(0, 1.2, x.shape), 0, 255).astype(np.uint8)

def save(path, im, when, seq=0, release=0, bias=0., et=(1, 250), f=(4, 1), bv=6., sony=True, mode=0, lens=b'E 18-105mm'):
    E = piexif.ExifIFD
    # Sony maker note with ReleaseMode and SequenceNumber (big-endian, as piexif writes the rest)
    note = b'SONY DSC \0\0\0' + struct.pack('>H', 2) + b''.join(struct.pack('>HHIHH', t, 3, 1, v, 0) for t, v in ((0xb049, release), (0xb04a, seq))) + b'\0' * 4
    x = {E.DateTimeOriginal: when.strftime('%Y:%m:%d %H:%M:%S').encode(), E.OffsetTimeOriginal: b'+01:00', E.ExposureTime: et, E.FNumber: f,
         E.ISOSpeedRatings: 100, E.ExposureBiasValue: (round(bias * 10), 10), E.BrightnessValue: (round(bv * 100), 100), E.FocalLength: (28, 1),
         E.FocalLengthIn35mmFilm: 42, E.LensModel: lens, E.ExposureMode: mode}
    if sony:
        x[E.MakerNote] = note
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cv2.imwrite(path, im, [1, 93])
    piexif.insert(piexif.dump({'0th': {271: b'SONY' if sony else b'OTHER', 272: b'TEST', 274: 1}, 'Exif': x}), path)
    os.utime(path, (when.timestamp(), when.timestamp()))

def small(path, value, when, **kw):
    im = np.full((60, 90, 3), value % 256, np.uint8)
    im[:, value % 80:value % 80 + 5] = 255
    save(path, im, when, **kw)
`;

let python;
function py(code, args = []) {
  const r = spawnSync(python, ['-c', CARD + code, ...args], { encoding: 'utf8', env, timeout: 300000 });
  assert.equal(r.status, 0, r.stderr);
  return r.stdout;
}
function run(script, args, status = 0) {
  const r = spawnSync(python, [path.join(scripts, script), ...args], { encoding: 'utf8', env, timeout: 300000 });
  assert.ifError(r.error);
  assert.equal(r.status, status, `${script} ${args.join(' ')}\n${r.stdout}${r.stderr}`);
  return r.stdout + r.stderr;
}
const lines = file => fs.readFileSync(file, 'utf8').trim().split(/\r?\n/);
function cells(line) {                                       // enough CSV for these files: no line breaks inside quotes
  return [...`${line},`.matchAll(/("(?:[^"]|"")*"|[^,]*),/g)].map(m => m[1].replace(/^"|"$/g, '').replaceAll('""', '"'));
}
function rows(file) {
  const [head, ...body] = lines(file).map(cells);
  return body.map(values => Object.fromEntries(head.map((k, i) => [k, values[i]])));
}
const write = (file, list) => fs.writeFileSync(file, [Object.keys(list[0]).join(','), ...list.map(r => Object.values(r).map(v => `"${v}"`).join(','))].join('\n') + '\n');
function tree(dir) {                                         // relative path -> hash, without the state and preview folders
  const out = {};
  for (const e of fs.readdirSync(dir, { recursive: true, withFileTypes: true })) {
    const p = path.join(e.parentPath ?? e.path, e.name), rel = path.relative(dir, p).split(path.sep).join('/');
    if (e.isFile() && !/^_(ingest|preview)\//.test(rel)) out[rel] = crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex');
  }
  return out;
}
const at = (lib, name) => Object.keys(tree(lib)).find(p => p.endsWith(`/${name}`));

// 12 tiny files: singles 1-4, bracket 5-7, singles 8-9, bracket 10-12 on the next day
function tinyLibrary(name, { organised = true } = {}) {
  const card = path.join(work, name, 'card'), lib = path.join(work, name, 'My library');
  py(`
c = sys.argv[1] + '/DCIM/100MSDCF/'; t = datetime.datetime(2026, 3, 1, 10)
for i in range(1, 13):
    s = i - 4 if 5 <= i <= 7 else i - 9 if i >= 10 else 0
    small(c + f'DSC{i:05d}.JPG', i * 19, t + datetime.timedelta(days=int(i >= 10), seconds=i * 5), seq=s, release=5 if s else 0, bias=(0, 0, -.7, .7)[s])
`, [card]);
  run('copy_card.py', ['--lib', lib, '--card', card, '--apply']);
  run('index.py', ['--lib', lib]);
  const meta = f => path.join(lib, '_ingest', f);
  if (organised) {
    write(meta('folders.csv'), rows(meta('folders.csv')).map(r => ({ ...r, folder: `${r.start.slice(0, 10)} Town - walk` })));
    run('moves.py', ['organise', '--lib', lib, '--apply']);
  }
  return { card, lib, meta };
}
const verdicts = (l, bins) => write(l.meta('cull.csv'), rows(l.meta('index.csv')).map(r => ({ name: r.name, unit: r.bracket || r.name, bin: bins[r.name] ?? 0 })));

before(() => { fs.mkdirSync(home, { recursive: true }); python = pinnedPython(); });

describe('photo-video-ingest instructions', () => {
  const text = fs.readFileSync(path.join(skill, 'SKILL.md'), 'utf8');
  const docs = [text, ...fs.readdirSync(path.join(skill, 'references')).map(f => fs.readFileSync(path.join(skill, 'references', f), 'utf8'))];

  test('SKILL.md is short and its links exist', () => {
    assert.ok(text.trimEnd().split('\n').length < 140, 'keep SKILL.md under 140 lines');
    const links = [...text.matchAll(/\]\(((?:references|scripts)\/[^)#]+)/g)];
    assert.ok(links.length >= 7);
    for (const [, target] of links) assert.ok(fs.existsSync(path.join(skill, target)), target);
  });

  test('every command in the documents uses options its script accepts', () => {
    let seen = 0;
    for (const doc of docs) for (const [, script, rest] of doc.matchAll(/([a-z_]+\.py)"?((?: +(?:"[^"]*"|[^\s`"|]+))*)/g)) {
      if (!fs.existsSync(path.join(scripts, script))) continue;
      const help = run(script, ['--help']);
      const command = rest.trim().split(/\s+/)[0];
      const known = help.match(/positional arguments:\s+\{([a-z,]+)\}/);
      if (known && rest.includes('--') && /^[a-z]+$/.test(command)) assert.ok(known[1].split(',').includes(command), `${script} ${command}`);
      for (const [flag] of rest.matchAll(/(?<=\s)--[a-z][a-z-]+/g)) { seen += 1; assert.ok(help.includes(flag), `${script} does not accept ${flag}`); }
    }
    assert.ok(seen > 20, `only ${seen} options found`);
  });

  test('the upload step checks the connection first and warns about secrets before the setup starts', () => {
    const step = text.slice(text.indexOf('### 10.'), text.indexOf('### 11.'));
    const order = ['First run the connection check', 'Never paste', 'google-photos-setup.md', '--check', 'upload_plan.py'].map(x => step.indexOf(x));
    assert.ok(order.every(i => i >= 0), String(order));
    assert.deepEqual([...order].sort((a, b) => a - b), order);
    assert.match(step, /never pipe an upload/);
  });

  test('the bundled face model is the pinned file', () => {
    const hash = crypto.createHash('sha256').update(fs.readFileSync(path.join(skill, 'assets/face_detection_yunet_2023mar.onnx'))).digest('hex');
    assert.ok(fs.readFileSync(path.join(scripts, 'imaging.py'), 'utf8').includes(hash));
  });
});

describe('photo-video-ingest file safety', () => {
  test('copy leaves the card alone, resumes, notices a changed and a missing copy', () => {
    const { card, lib, meta } = tinyLibrary('copy', { organised: false });
    const master = tree(card);
    assert.equal(Object.keys(tree(lib)).length, 12);
    assert.match(run('copy_card.py', ['--lib', lib, '--card', card, '--apply']), /already copied: 12/);
    run('copy_card.py', ['--lib', lib, '--verify']);
    fs.appendFileSync(path.join(lib, '_inbox/DSC00001.JPG'), 'x');
    fs.rmSync(path.join(lib, '_inbox/DSC00002.JPG'));
    assert.match(run('copy_card.py', ['--lib', lib, '--verify'], 1), /1 changed.*1 missing/);
    assert.match(run('copy_card.py', ['--lib', lib, '--card', card]), /gone from the library/);
    run('moves.py', ['status', '--lib', lib], 1);
    assert.deepEqual(tree(card), master);
    assert.equal(lines(meta('manifest.jsonl')).length, 12);
  });

  test('copy refuses a second card with the same names and never overwrites', () => {
    const a = tinyLibrary('two-cards', { organised: false }), other = path.join(work, 'two-cards/other');
    py(`small(sys.argv[1] + '/DSC00001.JPG', 200, datetime.datetime(2026, 5, 1))`, [other]);
    const first = tree(a.lib);
    assert.match(run('copy_card.py', ['--lib', a.lib, '--card', other, '--apply'], 2), /--prefix/);
    run('copy_card.py', ['--lib', a.lib, '--card', other, '--prefix', 'B_', '--apply']);
    assert.ok(at(a.lib, 'B_DSC00001.JPG'));
    for (const [p, h] of Object.entries(first)) assert.equal(tree(a.lib)[p], h);
  });

  test('copy never writes to the card, also when the library is the card itself or a link to it', () => {
    const card = path.join(work, 'same/card'), link = path.join(work, 'same/link');
    py(`small(sys.argv[1] + '/DSC00001.JPG', 200, datetime.datetime(2026, 5, 1))`, [card]);
    fs.symlinkSync(card, link, 'junction');
    for (const lib of [card, card + path.sep, link, path.join(card, 'new/lib'), path.join(link, 'lib')]) {
      assert.match(run('copy_card.py', ['--lib', lib, '--card', card, '--prefix', 'B_', '--apply'], 2), /must not be on the card/, lib);
    }
    assert.deepEqual(fs.readdirSync(card), ['DSC00001.JPG']);
    run('copy_card.py', ['--lib', `${card}-library`, '--card', card, '--apply']);     // a neighbour with a similar name is fine
  });

  test('verify fails on a copy that failed, and lists files of later batches separately', () => {
    const card = path.join(work, 'failed/card'), lib = path.join(work, 'failed/lib'), args = ['--lib', lib, '--card', card, '--apply'];
    const verify = status => run('copy_card.py', ['--lib', lib, '--verify'], status);
    py(`
for i in range(1, 5): small(sys.argv[1] + f'/DSC{i:05d}.JPG', i * 30, datetime.datetime(2026, 5, 1 + i // 4, 10, 0, i))
`, [card]);
    const blocked = path.join(lib, '_inbox/DSC00002.JPG'), size = i => fs.statSync(path.join(card, `DSC0000${i}.JPG`)).size;
    fs.mkdirSync(blocked, { recursive: true });                // a folder in the way makes exactly this copy fail
    assert.match(run('copy_card.py', [...args, '--batch-gib', String((size(1) + size(2) + 10) / 2 ** 30)], 1), /Failed: 1\. Waiting for a later run: 2\./);
    const first = verify(1);
    assert.match(first, /NOT COPIED DSC00002\.JPG: target exists/);
    assert.match(first, /2 files wait for a later batch.*DSC00003\.JPG.*DSC00004\.JPG.*Do not clear the card/);
    fs.rmdirSync(blocked);
    assert.match(run('copy_card.py', [...args, '--batch-gib', String((size(2) + 10) / 2 ** 30)], 1), /Failed: 0\. Waiting for a later run: 2\./);
    const second = verify(0);                                  // a good batch passes, but never as the whole card
    assert.doesNotMatch(second, /NOT COPIED/);
    assert.match(second, /2 files wait for a later batch.*Do not clear the card/);
    run('copy_card.py', [...args, '--to-date', '2026-05-01']);
    assert.match(verify(0), /1 files wait.*DSC00004\.JPG/, 'a run with a smaller scope does not forget the rest');
    run('copy_card.py', args);
    assert.doesNotMatch(verify(0), /wait|NOT COPIED|clear/);
  });

  test('with RAW + JPEG a photo counts as deleted only when no file with its number is left', () => {
    const card = path.join(work, 'raw/card'), lib = path.join(work, 'raw/lib'), mine = path.join(work, 'raw/mine');
    for (const d of [card, mine]) fs.mkdirSync(d, { recursive: true });
    const put = (dir, ...names) => { for (const n of names) fs.writeFileSync(path.join(dir, n), n); };
    for (const i of [1, 2, 3, 4, 5]) put(card, `DSC0000${i}.JPG`, `DSC0000${i}.ARW`);
    put(card, 'C0002.MP4', 'C0002M01.XML', 'C0003.MP4', 'C0003M01.XML');
    put(mine, 'DSC00001.JPG', 'DSC00002.JPG', 'DSC00004.ARW', 'DSC00005.JPG', 'DSC00003.xmp', 'C0001M01.XML', 'C0009M01.XML');
    const args = ['--lib', lib, '--card', card, '--existing', mine];
    assert.match(run('copy_card.py', args), /OWNER DELETED BEFORE\? 2 files .*\['DSC00003\.ARW', 'DSC00003\.JPG'\]/);
    run('copy_card.py', [...args, '--owner-deleted', 'skip', '--apply']);
    assert.deepEqual(fs.readdirSync(path.join(lib, '_inbox')).sort(),
      ['C0002.MP4', 'C0002M01.XML', 'C0003.MP4', 'C0003M01.XML', 'DSC00001.ARW', 'DSC00002.ARW', 'DSC00004.JPG', 'DSC00005.ARW']);
  });

  test('copy works in batches and asks about photos the owner deleted before', () => {
    const card = path.join(work, 'batch/card'), lib = path.join(work, 'batch/lib'), mine = path.join(work, 'batch/mine');
    py(`
for i in range(1, 7): small(sys.argv[1] + f'/DSC{i:05d}.JPG', i * 30, datetime.datetime(2026, 5, 1, 10, 0, i))
`, [card]);
    run('copy_card.py', ['--lib', lib, '--card', card, '--batch-gib', '0.000001', '--apply'], 1);
    assert.equal(Object.keys(tree(lib)).length, 1);
    fs.mkdirSync(mine);
    for (const i of [2, 3, 6]) fs.copyFileSync(path.join(card, `DSC0000${i}.JPG`), path.join(mine, `DSC0000${i}.JPG`));
    const args = ['--lib', lib, '--card', card, '--existing', mine];
    assert.match(run('copy_card.py', args), /OWNER DELETED BEFORE\? 2 files/);
    run('copy_card.py', [...args, '--apply'], 2);
    run('copy_card.py', [...args, '--owner-deleted', 'skip', '--apply']);
    assert.deepEqual(Object.keys(tree(lib)), ['_inbox/DSC00001.JPG']);
  });

  test('index locks brackets: a new set starts at 1 and roles follow exposure', () => {
    const card = path.join(work, 'index/card'), lib = path.join(work, 'index/lib');
    py(`
t = datetime.datetime(2026, 3, 1, 10); c = sys.argv[1] + '/'
order = [(1, 0), (2, -.7), (3, .7), (1, .3), (2, -.4), (3, 1.0), (2, -.7), (3, .7)]     # two whole sets, then one that lost its first frame
for i, (s, b) in enumerate(order, 1): small(c + f'DSC{i:05d}.JPG', i * 20, t + datetime.timedelta(seconds=i // 3), seq=s, release=5, bias=b)
for i, b in enumerate((0, -1, 1, 0, -1, 1), 20): small(c + f'IMG{i:05d}.JPG', i * 9, t + datetime.timedelta(hours=2, seconds=i), sony=False, mode=2, bias=b)
small(c + 'IMG00040.JPG', 77, t + datetime.timedelta(hours=3), sony=False)
`, [card]);
    run('copy_card.py', ['--lib', lib, '--card', card, '--apply']);
    const out = run('index.py', ['--lib', lib]);
    const by = {};
    for (const r of rows(path.join(lib, '_ingest/index.csv'))) (by[r.bracket] ??= []).push(`${r.name}:${r.role}`);
    assert.deepEqual(by.B00001, ['DSC00001.JPG:base', 'DSC00002.JPG:dark', 'DSC00003.JPG:bright']);
    assert.deepEqual(by.B00004, ['DSC00004.JPG:base', 'DSC00005.JPG:dark', 'DSC00006.JPG:bright']);
    assert.equal(by.B00006.length, 2);
    assert.equal(by.B00020.length, 3);
    assert.equal(by.B00023.length, 3);
    assert.deepEqual(by[''], ['IMG00040.JPG:']);
    assert.match(out, /INCOMPLETE.*B00006/);
    assert.match(out, /CHECK: brackets were found with the general EXIF rule/);
  });

  test('a bracket that lost a middle frame stays one unit, and the summary names the missing frame', () => {
    const card = path.join(work, 'gap/card'), lib = path.join(work, 'gap/lib');
    py(`
t = datetime.datetime(2026, 3, 1, 10); c = sys.argv[1] + '/'
bias = (0, 0, -.7, .7, -1.4, 1.4)
# 1 _ 3, then a set of five without its third frame, then 1 2 _ and _ 2 3 of two different sets
for n, s in ((1, 1), (3, 3), (4, 1), (5, 2), (7, 4), (8, 5), (11, 1), (12, 2), (15, 2), (16, 3)):
    small(c + f'DSC{n:05d}.JPG', n * 13, t + datetime.timedelta(seconds=n), seq=s, release=5, bias=bias[s])
`, [card]);
    run('copy_card.py', ['--lib', lib, '--card', card, '--apply']);
    const out = run('index.py', ['--lib', lib]), by = {};
    for (const r of rows(path.join(lib, '_ingest/index.csv'))) (by[r.bracket] ??= []).push(Number(r.name.slice(3, 8)));
    assert.deepEqual(by, { B00001: [1, 3], B00004: [4, 5, 7, 8], B00011: [11, 12], B00014: [15, 16] });
    assert.match(out, /B00001 \(2 frames, missing: frame 2\)/);
    assert.match(out, /B00004 \(4 frames, missing: frame 3\)/);
    assert.match(run('moves.py', ['stage', '--lib', lib, '--names', 'DSC00003', '--bin', '3'], 0), /nothing to move/);
    const plan = path.join(lib, '_ingest/folders.csv');
    write(plan, rows(plan).map(r => ({ ...r, folder: '2026-03-01 Town' })));
    run('moves.py', ['organise', '--lib', lib, '--apply']);
    run('moves.py', ['stage', '--lib', lib, '--names', 'DSC00003', '--bin', '3', '--apply']);
    for (const i of [1, 3]) assert.match(at(lib, `DSC0000${i}.JPG`), /^_review\/3 /);
  });

  test('accept logs the approval only when the moves passed their checks', () => {
    const l = tinyLibrary('approval'), folder = '2026-03-01 Town - walk', out = `_preview/v1/${folder}/DSC00001_level.jpg`, log = l.meta('approvals.jsonl');
    fs.mkdirSync(path.dirname(path.join(l.lib, out)), { recursive: true });
    fs.writeFileSync(path.join(l.lib, out), 'new version');
    fs.writeFileSync(l.meta('derived.jsonl'), `${JSON.stringify({ kind: 'level', version: 'v1', set: 'DSC00001', out, replaces: ['DSC00001.JPG'] })}\n`);
    const args = ['accept', '--lib', l.lib, '--version', 'v1', '--owner-said', 'yes, good', '--apply'], target = path.join(l.lib, folder, 'DSC00001_level.jpg');
    fs.mkdirSync(target);
    assert.match(run('moves.py', args, 2), /already exists/);
    assert.ok(!fs.existsSync(log), 'a refused accept is no approval');
    fs.rmdirSync(target);
    run('moves.py', [...args.slice(0, 5), '--apply'], 2);
    assert.ok(at(l.lib, 'DSC00001.JPG').startsWith(folder), 'without the owner\'s words nothing moves');
    run('moves.py', args);
    assert.equal(lines(log).length, 1);
    assert.equal(JSON.parse(lines(log)[0]).owner_said, 'yes, good');
  });

  test('organise is a dry run first, needs a name for every session and keeps days apart', () => {
    const { lib, meta } = tinyLibrary('organise', { organised: false });
    const start = tree(lib), plan = meta('folders.csv'), list = rows(plan);
    const named = list.map(r => ({ ...r, folder: `${r.start.slice(0, 10)} Town` }));
    assert.equal(list.length, 2);
    assert.match(run('moves.py', ['organise', '--lib', lib], 2), /no folder name/);
    write(plan, list.map(r => ({ ...r, folder: '2026-03-01 Town' })));
    assert.match(run('moves.py', ['organise', '--lib', lib], 2), /One folder per place and day/);
    write(plan, [...named, { ...list[0], what: 'DSC00006..DSC00008', folder: '2026-03-01 Beach' }]);
    assert.match(run('moves.py', ['organise', '--lib', lib, '--apply'], 2), /split bracket/);
    write(plan, [...named, { ...list[0], what: 'DSC00005..DSC00008', folder: '2026-03-01 Beach' }]);
    assert.match(run('moves.py', ['organise', '--lib', lib]), /DRY RUN/);
    assert.deepEqual(tree(lib), start);
    run('moves.py', ['organise', '--lib', lib, '--apply']);
    assert.equal(at(lib, 'DSC00008.JPG'), '2026-03-01 Beach/DSC00008.JPG');
    run('index.py', ['--lib', lib]);
    assert.ok(rows(plan).every(r => r.folder), 'a second index run keeps the names');
  });

  test('stage never splits a bracket, never touches owner-kept photos, and undo restores everything', () => {
    const l = tinyLibrary('stage'), start = tree(l.lib);
    fs.writeFileSync(l.meta('owner-kept.txt'), 'DSC00001..DSC00002  # chosen by the owner\n');
    assert.match(run('moves.py', ['stage', '--lib', l.lib, '--names', 'DSC00002', '--bin', '1', '--apply'], 2), /owner's own culling/);
    verdicts(l, { 'DSC00001.JPG': 1 });
    run('moves.py', ['stage', '--lib', l.lib, '--apply'], 2);
    verdicts(l, { 'DSC00005.JPG': 1, 'DSC00003.JPG': 1 });
    assert.match(run('moves.py', ['stage', '--lib', l.lib, '--apply'], 2), /split bracket B00005/);
    assert.deepEqual(tree(l.lib), start);
    run('moves.py', ['stage', '--lib', l.lib, '--names', 'DSC00006', '--bin', '3', '--apply']);
    for (const i of [5, 6, 7]) assert.match(at(l.lib, `DSC0000${i}.JPG`), /^_review\/3 /);
    verdicts(l, { 'DSC00003.JPG': 1, 'DSC00004.JPG': 2 });
    run('moves.py', ['stage', '--lib', l.lib, '--apply']);
    run('moves.py', ['restore', '--lib', l.lib, '--names', 'DSC00007', '--apply']);
    assert.equal(at(l.lib, 'DSC00005.JPG'), '2026-03-01 Town - walk/DSC00005.JPG');
    assert.match(run('moves.py', ['status', '--lib', l.lib]), /0 missing/);
    run('moves.py', ['undo', '--lib', l.lib, '--all', '--apply']);
    const names = t => Object.entries(t).map(([p, h]) => `${path.basename(p)} ${h}`).sort();
    assert.deepEqual(names(tree(l.lib)), names(start));
    assert.ok(Object.keys(tree(l.lib)).every(p => p.startsWith('_inbox/')));
  });

  test('moves refuse to overwrite, and undo reports what it cannot restore', () => {
    const l = tinyLibrary('overwrite');
    run('moves.py', ['stage', '--lib', l.lib, '--names', 'DSC00003', 'DSC00004', '--bin', '1', '--apply']);
    const place = path.join(l.lib, '2026-03-01 Town - walk/DSC00003.JPG');
    fs.writeFileSync(place, 'something else');
    assert.match(run('moves.py', ['restore', '--lib', l.lib, '--names', 'DSC00003', '--apply'], 2), /twice/);
    assert.match(run('moves.py', ['undo', '--lib', l.lib, '--apply'], 1), /DSC00003.JPG.*occupied/);
    assert.equal(fs.readFileSync(place, 'utf8'), 'something else');
    assert.equal(at(l.lib, 'DSC00004.JPG'), '2026-03-01 Town - walk/DSC00004.JPG');
  });

  test('delete needs the approved list, matching hashes, another copy, a finished upload and the owner\'s words', () => {
    const l = tinyLibrary('delete'), base = ['run', '--lib', l.lib];
    run('moves.py', ['stage', '--lib', l.lib, '--names', 'DSC00003', 'DSC00004', 'B00005', '--bin', '1', '--apply']);
    run('delete_approved.py', [...base, '--copy-at', l.card, '--not-uploading'], 2);
    run('delete_approved.py', ['list', '--lib', l.lib, '--bins', '1']);
    const uploaded = path.join(work, 'delete/uploaded.txt'), final = Object.keys(tree(l.lib)).filter(p => !p.startsWith('_'));
    fs.writeFileSync(uploaded, final.slice(1).join('\n'));
    assert.match(run('delete_approved.py', [...base, '--copy-at', l.card], 2), /verify the upload/);
    assert.match(run('delete_approved.py', [...base, '--copy-at', l.card, '--uploaded', uploaded], 2), /1 album files are not uploaded/);
    fs.writeFileSync(uploaded, final.join('\n'));
    const args = [...base, '--copy-at', l.card, '--uploaded', uploaded];
    assert.match(run('delete_approved.py', [...base, '--copy-at', home, '--uploaded', uploaded], 2), /no identical copy/);
    const [, plan] = run('delete_approved.py', args).match(/--plan ([0-9a-f]+)/);
    run('delete_approved.py', [...args, '--apply', '--plan', plan], 2);
    run('delete_approved.py', [...args, '--apply', '--plan', 'feed', '--owner-said', 'yes, delete'], 2);
    const victim = path.join(l.lib, at(l.lib, 'DSC00003.JPG')), bytes = fs.readFileSync(victim);
    fs.appendFileSync(victim, 'edited');
    assert.match(run('delete_approved.py', [...args, '--apply', '--plan', plan, '--owner-said', 'yes, delete'], 2), /changed after the list/);
    fs.writeFileSync(victim, bytes);
    assert.equal(Object.keys(tree(l.lib)).length, 12);
    run('delete_approved.py', [...args, '--apply', '--plan', plan, '--owner-said', 'yes, delete']);
    assert.deepEqual(Object.keys(tree(l.lib)).sort(), final.sort());
    assert.match(run('moves.py', ['status', '--lib', l.lib]), /5 deleted with approval \+ 0 missing/);
    assert.match(run('moves.py', ['undo', '--lib', l.lib], 1), /deleted with approval/);
    assert.equal(Object.keys(tree(l.card)).length, 12);
  });

  test('archive proves every copy before the computer and then the card are cleared', () => {
    const l = tinyLibrary('archive'), to = path.join(work, 'archive/disk');
    const archive = (command, args = [], status = 0) => run('archive.py', [command, '--lib', l.lib, '--to', to, ...args], status);
    const plan = out => out.match(/--plan ([0-9a-f]+)/)[1], yes = h => ['--apply', '--plan', h, '--owner-said', 'yes, clear it'];
    archive('copy', [], 2);                                    // the disk is not connected
    fs.mkdirSync(to);
    archive('copy');
    assert.deepEqual(fs.readdirSync(to), [], 'a dry run copies nothing');
    archive('clean', [], 2);
    archive('copy', ['--apply']);
    const albums = Object.keys(tree(l.lib)).filter(p => !p.startsWith('_'));
    assert.deepEqual(Object.keys(tree(to)).sort(), albums.sort());

    // an older event on the card that was never imported, and a rejected photo the owner approved for deletion
    py("small(sys.argv[1] + '/DCIM/100MSDCF/DSC00099.JPG', 400, datetime.datetime(2025, 9, 19, 10))", [l.card]);
    const old = path.join(l.card, 'DCIM/100MSDCF/DSC00099.JPG'), when = new Date(2025, 8, 19, 10);
    fs.utimesSync(old, when, when);
    const listed = archive('clear-card', ['--card', l.card], 2);
    assert.match(listed, /ONLY ON THE CARD 2025-09-19: 1 files/);
    assert.equal(listed.match(/ONLY ON THE CARD/g).length, 1);
    archive('copy', ['--card', l.card, '--day', '2025-09-19', '--folder', '2025-09-19 Workshop', '--apply']);
    assert.ok(fs.existsSync(path.join(to, '2025-09-19 Workshop/DSC00099.JPG')));

    // a damaged archive copy stops both, and is never overwritten
    const copy = path.join(to, albums[0]), bytes = fs.readFileSync(copy);
    fs.writeFileSync(copy, Buffer.alloc(bytes.length));
    archive('copy', ['--apply'], 1);
    assert.match(archive('clean', [], 2), /1 files have no identical copy/);
    archive('clear-card', ['--card', l.card], 2);
    fs.writeFileSync(copy, bytes);

    run('moves.py', ['stage', '--lib', l.lib, '--names', 'DSC00003', '--bin', '1', '--apply']);
    assert.match(archive('clean', [], 2), /still wait in _review/);
    run('delete_approved.py', ['list', '--lib', l.lib, '--bins', '1']);
    const del = ['run', '--lib', l.lib, '--copy-at', l.card, '--not-uploading'];
    run('delete_approved.py', [...del, ...yes(plan(run('delete_approved.py', del)))]);
    fs.rmSync(path.join(to, albums.find(p => p.endsWith('DSC00003.JPG'))));      // rejected: approved deletion is enough for the card

    fs.writeFileSync(path.join(l.lib, '.directory'), 'written by a file manager');
    const h = plan(archive('clean'));
    archive('clean', ['--apply', '--plan', h], 2);             // no words of the owner
    archive('clean', ['--apply', '--plan', 'feed', '--owner-said', 'yes'], 2);
    assert.equal(Object.keys(tree(l.lib)).length, 12);              // 11 photos and the file manager's own file
    archive('clean', yes(h));
    assert.deepEqual(fs.readdirSync(l.lib), ['_ingest']);
    assert.ok(fs.existsSync(path.join(to, '_ingest/My library/manifest.jsonl')));

    fs.writeFileSync(path.join(l.card, 'notes.txt'), 'not a photo');
    const args = ['--card', l.card], dry = archive('clear-card', args), c = plan(dry);
    assert.match(dry, /12 with an identical copy/);
    assert.match(dry, /1 WITHOUT a copy: rejected/);
    archive('clear-card', [...args, '--apply', '--plan', 'feed', '--owner-said', 'yes'], 2);
    assert.equal(Object.keys(tree(l.card)).length, 14);
    archive('clear-card', [...args, ...yes(c)]);
    assert.deepEqual(Object.keys(tree(l.card)), ['notes.txt']);
  });

  test('clear-card gives up a file without a copy only when it is named', () => {
    const l = tinyLibrary('discard'), to = path.join(work, 'discard/disk'), list = path.join(work, 'discard/names.txt');
    fs.mkdirSync(to);
    const names = Object.keys(tree(l.card)).map(p => path.basename(p));
    const args = ['clear-card', '--lib', l.lib, '--to', to, '--card', l.card, '--discard', list];
    fs.writeFileSync(list, names.slice(1).join('\n'));
    assert.match(run('archive.py', args, 2), /1 files were imported but/);
    fs.writeFileSync(list, 'DSC09999.JPG');
    assert.match(run('archive.py', args, 2), /not on the card/);
    fs.writeFileSync(list, names.join('\n'));
    assert.match(run('archive.py', args), /12 WITHOUT a copy: named in --discard/);
    // the approval names the files: another list of the same length is another plan
    const hash = out => out.match(/--plan ([0-9a-f]+)/)[1];
    run('archive.py', ['copy', '--lib', l.lib, '--to', to, '--card', l.card, '--day', '2026-03-01', '--folder', '../out'], 2);
    fs.copyFileSync(path.join(l.card, 'DCIM/100MSDCF', names[0]), path.join(to, names[0]));
    fs.writeFileSync(list, names.slice(1).join('\n'));
    const first = hash(run('archive.py', args));
    fs.rmSync(path.join(to, names[0]));
    fs.copyFileSync(path.join(l.card, 'DCIM/100MSDCF', names[1]), path.join(to, names[1]));
    fs.writeFileSync(list, [names[0], ...names.slice(2)].join('\n'));
    assert.notEqual(hash(run('archive.py', args)), first);
    run('archive.py', [...args.slice(0, 4), l.lib, ...args.slice(5)], 2);        // an archive inside the library is no archive
    assert.equal(Object.keys(tree(l.card)).length, 12);
  });
});

describe('photo-video-ingest archive of clips', () => {
  test('a clip keeps its sidecar, a link is no copy, and equal names and sizes are told apart by content', { skip: windows && 'needs links' }, () => {
    const l = tinyLibrary('clips'), to = path.join(work, 'clips/disk'), clip = path.join(l.card, 'PRIVATE/CLIP');
    fs.mkdirSync(to); fs.mkdirSync(clip, { recursive: true });
    const album = Object.keys(tree(l.lib)).find(p => !p.startsWith('_')).split('/')[0], bin4 = path.join(l.lib, '_review/4 replaced by HDR or levelled version', album);
    fs.mkdirSync(bin4, { recursive: true });
    for (const n of ['C0001.MP4', 'C0001M01.XML']) fs.writeFileSync(path.join(bin4, n), n);
    const copy = (args = [], status = 0) => run('archive.py', ['copy', '--lib', l.lib, '--to', to, ...args], status);
    const photo = Object.keys(tree(l.lib)).find(p => !p.startsWith('_'));
    fs.mkdirSync(path.join(to, album));
    fs.symlinkSync(path.join(l.lib, photo), path.join(to, photo));
    assert.match(copy(['--clip-originals', '--apply'], 1), /a link or a folder with this name/);
    assert.deepEqual(fs.readdirSync(path.join(to, '_camera originals of the stabilised clips', album)).sort(), ['C0001.MP4', 'C0001M01.XML']);

    // same name and size as an imported photo, other content; and a sidecar written after midnight
    const twin = path.join(l.card, 'DCIM/100MSDCF/DSC00001.JPG'), bytes = fs.readFileSync(twin), late = new Date(2025, 8, 20, 0, 0, 5), day = new Date(2025, 8, 19, 23, 59);
    bytes[bytes.length - 3] ^= 1; fs.writeFileSync(twin, bytes); fs.utimesSync(twin, day, day);
    for (const [n, when] of [['C0002.MP4', day], ['C0002M01.XML', late]]) { fs.writeFileSync(path.join(clip, n), n); fs.utimesSync(path.join(clip, n), when, when); }
    const trash = path.join(l.card, '.Trash-1000'); fs.mkdirSync(trash); fs.writeFileSync(path.join(trash, 'C0002.MP4'), 'deleted earlier');
    assert.match(run('archive.py', ['clear-card', '--lib', l.lib, '--to', to, '--card', l.card], 2), /2025-09-19: 3 files/);
    copy(['--card', l.card, '--day', '2025-09-19', '--folder', 'Old', '--apply']);
    assert.deepEqual(fs.readdirSync(path.join(to, 'Old')).sort(), ['C0002.MP4', 'C0002M01.XML', 'DSC00001.JPG']);

    // the card under a second name is still the card
    fs.symlinkSync(l.card, path.join(work, 'clips/again'));
    assert.match(run('archive.py', ['clear-card', '--lib', l.lib, '--to', path.join(work, 'clips/again/DCIM'), '--card', l.card], 2), /outside the library and the card/);
  });
});

describe('photo-video-ingest upload', { skip: windows && 'needs bash and Unix stand-ins for rclone and gcloud' }, () => {
  const SECRET = 'fake-client-secret', TOKEN = 'fake-login-token', setup = path.join(scripts, 'setup_google_photos.sh');
  let bin, calls, conf;
  // stand-ins that leak as much as they can: rclone prints the secret and the token wherever the real one might
  before(() => {
    bin = path.join(work, 'upload/bin'); calls = path.join(work, 'upload/calls.txt'); conf = path.join(work, 'upload/rclone.conf');
    fs.mkdirSync(bin, { recursive: true });
    const tool = (name, body) => fs.writeFileSync(path.join(bin, name), `#!/usr/bin/env bash\necho "${name} $*" >> "$CALLS"\n${body}\n`, { mode: 0o755 });
    tool('rclone', `case "$1" in
  version) echo "rclone v\${VERSION:-1.70.0}"; echo "- os/version: test" ;;
  listremotes) sed -n 's/^\\[\\(.*\\)\\]$/\\1:/p' "$RCLONE_CONFIG" 2>/dev/null; seq -f 'more%g:' 20000 ;;     # long, so that a reader which stops early shows
  lsd) echo "token ${TOKEN}"; echo "token ${TOKEN}" >&2; exit "\${LSD:-0}" ;;
  config) env | grep -q "${SECRET}" && echo "secret in the environment" >> "$CALLS"
    case "$2" in
      file) echo "Configuration file is stored at:"; echo "$RCLONE_CONFIG" ;;
      delete) sed "/^\\[$3\\]/,\\$d" "$RCLONE_CONFIG" > "$RCLONE_CONFIG.new"; mv "$RCLONE_CONFIG.new" "$RCLONE_CONFIG" ;;
      *) echo "client_secret = ${SECRET}"; echo "token = ${TOKEN}"; exit "\${LOGIN:-0}" ;;
    esac ;;
  lsf) echo "Town/DSC00001.JPG" ;;
  copy) while [ $# -gt 0 ]; do [ "$1" = --log-file ] && echo "copied" > "$2"; shift; done; exit "\${COPY:-0}" ;;
esac`);
    tool('gcloud', 'case "$*" in "config get-value account") echo owner@example.com ;; esac');
  });
  const OTHER = '[other]\ntype = drive\nclient_secret = not-yours\n\n', OURS = `[gphotos]\ntype = google photos\nclient_id = my-client-id\nclient_secret = leaked\ntoken = {"access_token":"${TOKEN}"}\n`;
  const config = () => fs.readFileSync(conf, 'utf8'), mode = () => fs.statSync(conf).mode & 0o777;
  function shell(args, { input = '', remote = false, text = OTHER + (remote ? OURS : ''), ...extra } = {}) {
    fs.rmSync(calls, { force: true });
    fs.writeFileSync(conf, text, { mode: 0o600 });
    const r = spawnSync('bash', args, { encoding: 'utf8', input, timeout: 60000, env: { ...env, SETUP_TEST: '', ...extra, CALLS: calls, RCLONE_CONFIG: conf, PATH: `${bin}${path.delimiter}${env.PATH}` } });
    assert.ifError(r.error);
    const out = r.stdout + r.stderr;
    for (const s of [SECRET, TOKEN]) assert.ok(!out.includes(s), `a secret was printed: ${out}`);
    return { status: r.status, out, calls: fs.existsSync(calls) ? fs.readFileSync(calls, 'utf8') : '' };
  }

  test('setup needs a terminal, never overwrites a remote and prints no secret', () => {
    const answers = ['y', '', '', '', '', 'my-client-id', SECRET, ''].join('\n');
    const agent = shell([setup], { input: answers });
    assert.equal(agent.status, 1);
    assert.match(agent.out, /in a normal terminal/);
    assert.doesNotMatch(agent.calls, /config|projects/);
    for (const VERSION of ['1.60.1-DEV', '1.69.3', '0.99.0']) {     // regression: 1.60 failed only after the secret was typed in
      const old = shell([setup], { input: answers, SETUP_TEST: '1', VERSION });
      assert.equal(old.status, 1);
      assert.match(old.out, /needs rclone 1\.70 or newer/);
      assert.doesNotMatch(old.calls, /config|projects/);
    }
    assert.equal(shell([setup, '--check'], { remote: true, VERSION: '2.0.0' }).status, 0);
    const twice = shell([setup], { input: answers, remote: true, SETUP_TEST: '1' });
    assert.equal(twice.status, 1);
    assert.match(twice.out, /already exists/);
    assert.doesNotMatch(twice.calls, /rclone config (?!file)|gcloud/);
    const done = shell([setup], { input: answers, SETUP_TEST: '1' });
    assert.equal(done.status, 0, done.out);
    assert.match(done.out, /OK: Google Photos answers/);
    assert.match(done.calls, /gcloud services enable photoslibrary/);
    assert.match(done.calls, /rclone config update gphotos config_refresh_token=true --no-output/);
    assert.equal(config(), `${OTHER}\n[gphotos]\ntype = google photos\nclient_id = my-client-id\nclient_secret = ${SECRET}\n`);
    assert.equal(mode(), 0o600);
    const failed = shell([setup, '--project', 'mine'], { input: answers.slice(2), SETUP_TEST: '1', LOGIN: '1' });
    assert.equal(failed.status, 1);
    assert.match(failed.out, /could not log in/);
    assert.doesNotMatch(failed.calls, /projects create/);
    assert.doesNotMatch(config(), /gphotos/, 'a failed login leaves no remote behind');
    // regression: the secret was an argument of rclone, which every user of the computer can read
    for (const r of [done, failed]) assert.ok(!r.calls.includes(SECRET) && !/in the environment/.test(r.calls), r.calls);
  });

  test('setup replaces a leaked secret only on an existing remote, and --check tells good from bad', () => {
    const input = `${SECRET}\n`;
    assert.equal(shell([setup, '--replace-secret'], { input, remote: true }).status, 1);
    assert.match(shell([setup, '--replace-secret'], { input, SETUP_TEST: '1' }).out, /no remote called gphotos/);
    const r = shell([setup, '--replace-secret'], { input, remote: true, SETUP_TEST: '1' });
    assert.equal(r.status, 0, r.out);
    assert.match(r.calls, /config update gphotos .*config_refresh_token=true/);
    assert.ok(!r.calls.includes(SECRET) && !/in the environment/.test(r.calls), r.calls);
    assert.equal(config(), OTHER + OURS.replace('client_secret = leaked\n', '').replace('[gphotos]\n', `[gphotos]\nclient_secret = ${SECRET}\n`));
    assert.equal(mode(), 0o600);
    assert.deepEqual(fs.readdirSync(path.dirname(conf)).filter(f => f.startsWith('rclone.conf')), ['rclone.conf'], 'no copy with the secret stays behind');
    const text = '# Encrypted rclone configuration File\n\nRCLONE_ENCRYPT_V0:\nAAAA\n';
    for (const args of [[setup], [setup, '--replace-secret']]) {
      const locked = shell(args, { input, text, SETUP_TEST: '1' });
      assert.equal(locked.status, 1);
      assert.match(locked.out, /config is encrypted/);
      assert.doesNotMatch(locked.calls, /config (update|create)|gcloud/);
      assert.equal(config(), text);
    }
    assert.equal(shell([setup, '--check'], { remote: true }).status, 0);
    assert.equal(shell([setup, '--check']).status, 1);
    const bad = shell([setup, '--check'], { remote: true, LSD: '1' });
    assert.equal(bad.status, 1);
    assert.match(bad.out, /config reconnect/);
  });

  test('the printed upload commands keep a log and show the exit code of rclone itself', () => {
    const { lib, meta } = tinyLibrary('upload-plan'), printed = run('upload_plan.py', ['plan', '--lib', lib, '--remote', 'gphotos:', '--min-album', '0']);
    const commands = printed.split('\n').map(x => x.trim()).filter(x => x.startsWith('rclone '));
    assert.equal(commands.length, 4, printed);                 // the test, two albums, the listing
    assert.match(printed, /never pipe/);
    for (const c of commands) assert.doesNotMatch(c, /\|/);
    const sample = c => lines(c.match(/--files-from-raw '([^']+)'/)[1]);
    assert.deepEqual(sample(commands[0]), ['DSC00001.JPG', 'DSC00002.JPG', 'DSC00003.JPG']);
    assert.deepEqual(sample(commands[1]).length, 9);
    for (const c of commands.slice(0, 3)) {
      const log = c.match(/--log-file '([^']+)'/)[1];
      const good = shell(['-c', c]);
      assert.equal(good.status, 0);
      assert.match(good.out, /rclone exit code: 0/);
      assert.match(good.calls, /rclone copy .*gphotos:album\/2026-03-0\d Town - walk --transfers 2/);
      assert.ok(fs.existsSync(log) && log.startsWith(meta('upload')), log);
      const bad = shell(['-c', c], { COPY: '7' });
      assert.equal(bad.status, 7);
      assert.match(bad.out, /rclone exit code: 7/);
    }
    assert.equal(shell(['-c', commands[3]]).status, 0);
    assert.match(run('upload_plan.py', ['check', '--lib', lib, '--uploaded', meta('uploaded.txt')], 1), /NOT UPLOADED/);
  });

  test('a folder with a few files is uploaded without an album and checked in the upload log', () => {
    const { lib, meta } = tinyLibrary('upload-small');
    const plan = (...more) => run('upload_plan.py', ['plan', '--lib', lib, '--remote', 'gphotos:', ...more]);
    assert.doesNotMatch(plan('--min-album', '0'), /gphotos:upload/);
    const printed = plan('--min-album', '100');
    assert.match(printed, /WITHOUT AN ALBUM/);
    assert.doesNotMatch(printed, /gphotos:album\//);
    const uploaded = meta('uploaded.txt'), check = code => run('upload_plan.py', ['check', '--lib', lib, '--uploaded', uploaded], code);
    fs.writeFileSync(uploaded, '');
    assert.match(check(1), /NOT UPLOADED/);
    for (const list of fs.readdirSync(meta('upload')).filter(x => x.endsWith('.txt'))) {
      const names = fs.readFileSync(meta('upload/' + list), 'utf8').trim().split('\n');
      fs.writeFileSync(meta('upload/' + list.replace(/txt$/, 'log')), names.map(n => `2026/03/01 10:00:00 INFO  : ${n}: Copied (new)\n`).join(''));
    }
    check(0);
  });
});

describe('photo-video-ingest upload test', () => {
  // regression: an album of clips without a chosen file gave a command without a filter, which uploads the whole album
  test('every command of the test names its files, also when the first album holds only clips', () => {
    const { lib, meta } = tinyLibrary('upload-clips');
    const put = (folder, ...names) => { fs.mkdirSync(path.join(lib, folder), { recursive: true }); for (const n of names) fs.writeFileSync(path.join(lib, folder, n), n); };
    const chosen = () => {
      const printed = run('upload_plan.py', ['plan', '--lib', lib, '--remote', 'gphotos:']);
      const part = printed.slice(printed.indexOf('TEST FIRST'), printed.indexOf('AFTER THE OWNER')).split('\n').filter(x => x.trim().startsWith('rclone '));
      return part.flatMap(c => { const m = c.match(/--files-from-raw '([^']+)'/); assert.ok(m, `no file list: ${c}`); return lines(m[1]); });
    };
    put('2026-02-01 Clips', ...[2, 3, 4, 5, 6, 7].map(i => `C000${i}.MP4`));
    put('2026-01-01 One clip', 'C0001.MP4');
    assert.deepEqual(chosen().sort(), ['C0001.MP4', 'DSC00001.JPG', 'DSC00002.JPG']);
    assert.equal(lines(meta('upload/2026-02-01 Clips.txt')).length, 6);
    for (const p of Object.keys(tree(lib)).filter(p => p.endsWith('.JPG'))) fs.rmSync(path.join(lib, p));
    assert.deepEqual(chosen(), ['C0001.MP4']);
  });
});

describe('photo-video-ingest video', () => {
  const missing = windows ? 'the stand-in for Gyroflow is a Unix script' : spawnSync('ffmpeg', ['-version']).status !== 0 && 'ffmpeg is not installed';

  test('stabilise writes one new file per method and only the version the owner named enters the album', { skip: missing }, () => {
    const card = path.join(work, 'video/card'), lib = path.join(work, 'video/lib'), tool = path.join(work, 'video/gyroflow');
    py(`small(sys.argv[1] + '/DSC00001.JPG', 50, datetime.datetime(2026, 5, 1, 10))`, [card]);
    const made = spawnSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', 'testsrc=s=320x180:r=25:d=2', '-metadata', 'creation_time=2026-05-01T09:00:00Z', path.join(card, 'C0001.MP4')]);
    assert.equal(made.status, 0, String(made.stderr));
    fs.writeFileSync(path.join(card, 'C0001M01.XML'), '<x/>');
    fs.writeFileSync(tool, `#!${python}\nimport json, shutil, sys\nshutil.copyfile(sys.argv[1], json.loads(sys.argv[sys.argv.index('-p') + 1])['output_path'])\n`, { mode: 0o755 });
    run('copy_card.py', ['--lib', lib, '--card', card, '--apply']);
    run('index.py', ['--lib', lib]);
    const plan = path.join(lib, '_ingest/folders.csv');
    write(plan, rows(plan).map(r => ({ ...r, folder: '2026-05-01 Harbour' })));
    run('moves.py', ['organise', '--lib', lib, '--apply']);
    const args = ['stabilise', '--lib', lib, '--clip', 'C0001', '--version', 'video-v1', '--methods', 'gyro', 'lock', '--gyroflow', tool];
    run('video.py', args);
    assert.match(run('video.py', args, 2), /already exists/);
    assert.match(run('moves.py', ['accept', '--lib', lib, '--version', 'video-v1', '--owner-said', 'yes'], 2), /several versions/);
    run('moves.py', ['accept', '--lib', lib, '--version', 'video-v1', '--names', 'C0001_lock.mp4', '--owner-said', 'the second one', '--apply']);
    assert.equal(at(lib, 'C0001_lock.mp4'), '2026-05-01 Harbour/C0001_lock.mp4');
    for (const n of ['C0001.MP4', 'C0001M01.XML']) assert.match(at(lib, n), /^_review\/4 /);
    assert.match(run('moves.py', ['status', '--lib', lib]), /0 missing/);
  });
});

describe('photo-video-ingest image arithmetic on synthetic photos', () => {
  let l;
  before(() => {
    const card = path.join(work, 'images/card'), lib = path.join(work, 'images/lib'), meta = f => path.join(lib, '_ingest', f);
    py(`
c = sys.argv[1] + '/'; t = datetime.datetime(2026, 3, 1, 10); m = lambda x: t + datetime.timedelta(minutes=x)
a, b = scene(1, sea=False), scene(2, sea=False)
save(c + 'DSC00001.JPG', shoot(a), m(0))
save(c + 'DSC00002.JPG', shoot(a, seed=1, shift=(9, 5)), m(.1))
save(c + 'DSC00003.JPG', shoot(a, seed=2, blur=7), m(.2))
save(c + 'DSC00004.JPG', shoot(scene(3, sea=False), smear=25), m(10))
save(c + 'DSC00005.JPG', np.zeros((H, W, 3), np.uint8), m(20))
for i, (ev, s) in enumerate(((0, (0, 0)), (-.7, (6, -4)), (.7, (-5, 7))), 1):
    save(c + f'DSC{5 + i:05d}.JPG', shoot(b, ev, i, s), m(30), seq=i, release=5, bias=ev, et=(1, (250, 400, 160)[i - 1]))
save(c + 'DSC00009.JPG', shoot(scene(4, tilt=2.)), m(40))
save(c + 'DSC00010.JPG', shoot(scene(5)), m(50))
other = scene(6, sea=False)                                    # a "bracket" whose frames show different places
for i, (ev, x) in enumerate(((0, b), (-.7, other), (.7, a)), 1):
    save(c + f'DSC{10 + i:05d}.JPG', shoot(x, ev, i), m(60), seq=i, release=5, bias=ev, et=(1, (250, 400, 160)[i - 1]))
`, [card]);
    run('copy_card.py', ['--lib', lib, '--card', card, '--apply']);
    run('index.py', ['--lib', lib]);
    write(meta('folders.csv'), rows(meta('folders.csv')).map(r => ({ ...r, folder: '2026-03-01 Test' })));
    run('moves.py', ['organise', '--lib', lib, '--apply']);
    l = { card, lib, meta };
  });

  test('cull rejects blur, shake and black frames, keeps one of two twins and treats a bracket as one unit', () => {
    run('cull.py', ['--lib', l.lib]);
    const r = Object.fromEntries(rows(l.meta('cull.csv')).map(x => [Number(x.name.slice(3, 8)), x]));
    assert.equal(r[3].verdict, 'reject');
    assert.equal(r[4].bin, '1', r[4].reason);
    assert.match(r[4].reason, /motion blur in one direction/);
    assert.match(r[5].reason, /black/);
    assert.deepEqual([r[1].verdict, r[2].verdict].sort(), ['keep', 'reject']);
    assert.equal(r[1].group, r[2].group);
    assert.equal(new Set([6, 7, 8].map(i => r[i].verdict + r[i].bin)).size, 1);
    write(l.meta('overrides.csv'), [{ name: 'DSC00004.JPG', verdict: 'keep', by: 'model', why: 'unique moment' }]);
    assert.match(run('cull.py', ['--lib', l.lib], 2), /a model may decide/);
    fs.rmSync(l.meta('overrides.csv'));
  });

  test('horizon finds a 2 degree tilt, leaves a level sea alone and removes the tilt', () => {
    run('horizon.py', ['propose', '--lib', l.lib]);
    const file = l.meta('horizon.csv'), all = rows(file), r = Object.fromEntries(all.map(x => [x.name, x]));
    assert.ok(Math.abs(Number(r['DSC00009.JPG'].angle) - 2) < .15, JSON.stringify(r['DSC00009.JPG']));
    assert.equal(r['DSC00010.JPG'].action, 'leave', JSON.stringify(r['DSC00010.JPG']));
    assert.ok(!r['DSC00006.JPG'], 'bracket frames wait for their HDR');
    write(file, all.map(x => ({ ...x, decision: x.name === 'DSC00009.JPG' ? x.decision || x.angle : 'none', by: 'model' })));
    const render = status => run('horizon.py', ['render', '--lib', l.lib, '--version', 'level-v1'], status);
    const stopped = path.join(l.lib, '_preview/level-v1/2026-03-01 Test/DSC00009_level.jpg');
    fs.mkdirSync(path.dirname(stopped), { recursive: true });
    fs.writeFileSync(stopped, 'half a photo');                 // regression: a run that was stopped before the record blocked the next one
    assert.match(render(0), /DSC00009_level\.jpg was left by a stopped run/);
    const [rec] = lines(l.meta('derived.jsonl')).map(x => JSON.parse(x));
    const hash = () => crypto.createHash('sha256').update(fs.readFileSync(stopped)).digest('hex');
    assert.equal(rec.sha256, hash());
    assert.match(render(2), /1 photos of level-v1 are finished already[^]*nothing to level/);
    assert.equal(rec.sha256, hash(), 'a finished photo is never made again');
    const left = py(`
sys.path.insert(0, sys.argv[2]); import horizon
print(horizon.analyse(cv2.imread(sys.argv[1]))[0]['angle'])
`, [path.join(l.lib, '_preview/level-v1/2026-03-01 Test/DSC00009_level.jpg'), scripts]);
    assert.ok(Math.abs(Number(left)) < .15, left);
  });

  test('HDR needs the owner before a batch, keeps the brightness right, refuses a set that is not one scene', () => {
    assert.match(run('hdr.py', ['render', '--lib', l.lib, '--all', '--version', 'hdr-v1'], 2), /render one set first/);
    run('hdr.py', ['render', '--lib', l.lib, '--all', '--version', 'hdr-v1', '--owner-said', 'yes'], 2);
    const stopped = path.join(l.lib, '_preview/hdr-v1/2026-03-01 Test/DSC00006_HDR.jpg');
    fs.mkdirSync(path.dirname(stopped), { recursive: true });
    fs.writeFileSync(stopped, 'half a photo');                 // regression: a run that was stopped before the record blocked the next one
    const out = run('hdr.py', ['render', '--lib', l.lib, '--sets', 'DSC00007', 'B00011', '--version', 'hdr-v1', '--jobs', '2']);
    assert.match(out, /DSC00006_HDR\.jpg was left by a stopped run/);
    assert.match(out, /B00011: NO HDR - the scene moved too much/);
    const [rec, ...more] = lines(l.meta('derived.jsonl')).map(x => JSON.parse(x)).filter(x => x.kind === 'hdr');
    assert.equal(more.length, 0);
    const hash = () => crypto.createHash('sha256').update(fs.readFileSync(stopped)).digest('hex');
    assert.equal(rec.sha256, hash());
    assert.match(run('hdr.py', ['render', '--lib', l.lib, '--sets', 'B00006', '--version', 'hdr-v1'], 2), /finished already/);
    assert.equal(rec.sha256, hash(), 'a finished photo is never made again');
    assert.ok(Math.abs(rec.report.plain_merge_ev) < .1, `plain merge off by ${rec.report.plain_merge_ev} EV`);
    assert.ok(rec.report.black[1] < .02, 'no black silhouettes');
    // regression: frames scaled to 0-1 before the merge gave a nearly black picture that auto-levels hid
    const guard = py(`
sys.path.insert(0, sys.argv[1]); import hdr
real = hdr.merge
def scaled(*a):
    r, g = real(*a)
    return r / 255, g
hdr.merge = scaled
p = [f'{sys.argv[2]}/2026-03-01 Test/DSC0000{i}.JPG' for i in (6, 7, 8)]
try:
    hdr.merge_set(p, [dict(t=t, f=4., iso=100, bias=b, bv=6.) for t, b in ((1 / 250, 0), (1 / 400, -.7), (1 / 160, .7))], 'natural')
    print('accepted')
except hdr.Refused as e:
    print(e)
`, [scripts, l.lib]);
    assert.match(guard, /input scale is wrong/);
  });

  test('accepted versions replace their sources, a cull moves the HDR file, and undo brings all back', () => {
    const start = tree(l.lib);
    run('moves.py', ['accept', '--lib', l.lib, '--version', 'hdr-v1', '--apply'], 2);
    // a second look with the same file name must not hide the first one
    run('hdr.py', ['render', '--lib', l.lib, '--sets', 'B00006', '--version', 'hdr-v2', '--strength', 'dramatic']);
    run('moves.py', ['accept', '--lib', l.lib, '--version', 'hdr-v1', '--owner-said', 'yes, lovely', '--apply']);
    assert.equal(at(l.lib, 'DSC00006_HDR.jpg'), '2026-03-01 Test/DSC00006_HDR.jpg');
    for (const i of [6, 7, 8]) assert.match(at(l.lib, `DSC0000${i}.JPG`), /^_review\/4 /);
    verdicts(l, { 'DSC00006.JPG': 2, 'DSC00007.JPG': 2, 'DSC00008.JPG': 2 });
    run('moves.py', ['stage', '--lib', l.lib, '--apply']);
    assert.match(at(l.lib, 'DSC00006_HDR.jpg'), /^_review\/2 /);
    for (const i of [6, 7, 8]) assert.match(at(l.lib, `DSC0000${i}.JPG`), /^_review\/4 /);
    assert.match(run('moves.py', ['undo', '--lib', l.lib, '--batch', '002-accept', '--apply'], 2), /newer batch first/);
    run('moves.py', ['undo', '--lib', l.lib, '--apply']);
    run('moves.py', ['undo', '--lib', l.lib, '--apply']);
    assert.deepEqual(tree(l.lib), start);
  });

  test('a refused set gets a labelled edit of one frame through the same gates, never an HDR', () => {
    const start = tree(l.lib), edit = (args, status = 0) => run('hdr.py', ['edit', '--lib', l.lib, ...args], status);
    assert.match(edit(['--sets', 'B00006', '--version', 'edit-v1'], 2), /B00006: no edit, because render has not refused/);
    assert.match(edit(['--all', '--version', 'edit-v1'], 2), /edit one set first/);
    assert.match(edit(['--all', '--version', 'edit-v1', '--owner-said', 'yes'], 2), /cannot have seen one/);
    assert.match(edit(['--sets', 'B00011', '--version', 'hdr-v1'], 2), /separate versions/);
    assert.match(edit(['--sets', 'B00011', '--version', 'edit-v1']), /SINGLE-FRAME EDIT, no HDR: _preview\/edit-v1\/2026-03-01 Test\/DSC00011_edit.jpg/);
    const rec = lines(l.meta('derived.jsonl')).map(x => JSON.parse(x)).at(-1);
    assert.equal(rec.kind, 'edit');
    assert.deepEqual(rec.replaces, ['DSC00011.JPG', 'DSC00012.JPG', 'DSC00013.JPG']);
    const software = py('print(piexif.load(sys.argv[1])["0th"][305].decode())', [path.join(l.lib, rec.out)]);
    assert.match(software, /single-frame edit/);
    assert.doesNotMatch(software + rec.out, /hdr/i);
    run('moves.py', ['accept', '--lib', l.lib, '--version', 'edit-v1', '--apply'], 2);
    assert.deepEqual(tree(l.lib), start);
    run('moves.py', ['accept', '--lib', l.lib, '--version', 'edit-v1', '--owner-said', 'fine as an edit', '--apply']);
    assert.equal(at(l.lib, 'DSC00011_edit.jpg'), '2026-03-01 Test/DSC00011_edit.jpg');
    for (const i of [11, 12, 13]) assert.match(at(l.lib, `DSC000${i}.JPG`), /^_review\/4 /);
    assert.match(run('moves.py', ['status', '--lib', l.lib]), /0 missing/);
  });

  test('a new photo is on disk before it gets its final name, and an existing one is never replaced', () => {
    py(`
sys.path.insert(0, sys.argv[1]); import imaging
src, dst = sys.argv[2] + '/src.jpg', sys.argv[2] + '/new/out.jpg'
small(src, 90, datetime.datetime(2026, 5, 1))
im, steps, sync, rename = cv2.imread(src), [], os.fsync, os.rename
os.fsync = lambda f: (steps.append(('sync', os.fstat(f).st_size)), sync(f))
os.rename = lambda a, b: (steps.append(('rename', os.path.getsize(a))), rename(a, b))
imaging.write_jpeg(dst, im, src, 'test')
assert steps == [('sync', os.path.getsize(dst)), ('rename', os.path.getsize(dst))], steps
try:
    imaging.write_jpeg(dst, im, src, 'test')
except SystemExit:
    sys.exit(0)
sys.exit('overwritten')
`, [scripts, path.join(work, 'write')]);
  });

  // regression: sunlit skin came out orange and pink, and nobody saw it on the thumbnails
  test('skin near a face keeps the camera colour, nothing changes without a face, and the sheet shows the face at 100 %', () => {
    py(`
sys.path.insert(0, sys.argv[1]); import hdr, imaging
lab = lambda im, s: cv2.cvtColor(im[s].astype(np.float32) / 255, cv2.COLOR_BGR2LAB).reshape(-1, 3).mean(0)
ref = np.full((1600, 2400, 3), 120, np.uint8)
ref[400:1000, 700:1200] = (135, 160, 205)                      # skin
ref[1200:1500, 1900:2300] = (200, 120, 40)                     # something blue
face, inside, blue, grey = [np.array([750, 450, 400, 500], np.float32)], np.s_[550:850, 850:1050], np.s_[1250:1450, 1950:2250], np.s_[50:300, 1900:2300]
for shade in (.8, 1.15):                                       # the tone mapping made it darker or lighter, and orange
    out = np.clip(ref * np.float32([.6, .9, 1.1]) * shade, 0, 255).astype(np.uint8)
    fixed, share = hdr.keep_skin(out.copy(), ref, face)
    a, b, c = (lab(x, inside) for x in (ref, out, fixed))
    assert np.abs(b - a)[1:].max() > 12 and np.abs(c - a)[1:].max() < 3.5, (a, b, c)
    assert c[0] > a[0] - .5 and c[0] <= max(a[0], b[0]) + .5, ('lightness', a, b, c)
    assert share > .02
    for s in (blue, grey):
        assert np.abs(fixed[s].astype(int) - out[s]).max() <= 1
    assert np.array_equal(hdr.keep_skin(out.copy(), ref, [])[0], out)
sheet = imaging.compare_sheet(ref, out, ('a', 'b'), face)
for x, left in ((ref, 0), (out, 900)):
    assert np.array_equal(sheet[680:680 + 650, left:left + 900], imaging.crop(x, 950, 700, 900, 650))
assert imaging.compare_sheet(ref, out, ('a', 'b')).shape[0] == sheet.shape[0] - 680
`, [scripts]);
  });
});
