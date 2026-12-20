// Ordinary Chrome with its own profile, started normally and only then connected to.
// Some shops block a Chrome that Playwright itself started, so never replace this with `playwright-cli open`.
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const win = process.platform === 'win32';
export const SESSION = process.env.RESEARCH_SHOPS_SESSION || 'research-shops';
export const ACCOUNT_SESSION = `${SESSION}-account`;
const PORT = Number(process.env.RESEARCH_SHOPS_PORT || 9333);
export const stateDir = process.env.RESEARCH_SHOPS_STATE || path.join(os.homedir(), '.local', 'share', 'research-shops');
const sleep = ms => new Promise(r => setTimeout(r, ms));

export function findChrome() {
  const pf = [process.env.PROGRAMFILES, process.env['PROGRAMFILES(X86)'], process.env.LOCALAPPDATA].filter(Boolean);
  const candidates = process.env.RESEARCH_SHOPS_CHROME ? [process.env.RESEARCH_SHOPS_CHROME] : win
    ? pf.map(d => path.join(d, 'Google', 'Chrome', 'Application', 'chrome.exe'))
    : process.platform === 'darwin' ? ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome']
      : ['google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'].flatMap(n => (process.env.PATH ?? '').split(':').map(d => path.join(d, n)));
  const found = candidates.find(c => fs.existsSync(c));
  if (!found) throw new Error('Chrome not found. Set RESEARCH_SHOPS_CHROME to its path.');
  return found;
}

let wrapped;
export function cli(args, { timeout = 120000, env } = {}) {
  const call = a => {
    const r = spawnSync('playwright-cli', win ? a.map(x => `"${x}"`) : a, { encoding: 'utf8', timeout, maxBuffer: 64 * 1024 * 1024, shell: win, cwd: workDir(), env: { ...process.env, ...env } });
    if (r.error?.code === 'ENOENT') throw new Error('playwright-cli is not installed. See references/browser-access.md.');
    return r;
  };
  // Some systems, such as Omarchy, wrap playwright-cli around the `playwright` package, whose commands need `cli` in front.
  let r = call(wrapped ? ['cli', ...args] : args);
  if (wrapped === undefined) {
    wrapped = args[0] !== 'cli' && r.status !== 0 && /unknown command/.test(r.stderr ?? '');
    if (wrapped) r = call(['cli', ...args]);
  }
  return { ok: r.status === 0, out: r.stdout ?? '', err: r.stderr ?? '' };
}
const workDir = () => { const d = path.join(stateDir, 'work'); fs.mkdirSync(d, { recursive: true, mode: 0o700 }); return d; };

// The id of the browser behind the port. It stays the same until that browser closes.
const browserId = async () => { try { return (await (await fetch(`http://127.0.0.1:${PORT}/json/version`, { signal: AbortSignal.timeout(2000) })).json()).webSocketDebuggerUrl ?? null; } catch { return null; } };
const sessionUp = name => cli(['-s=' + name, '--raw', 'eval', '1'], { timeout: 20000 }).ok;

export async function ensureBrowser() {
  const started = path.join(stateDir, 'browser-id');
  const id = await browserId();
  // Another Chrome on this port could be the user's own, logged-in one.
  if (id && !(fs.existsSync(started) && fs.readFileSync(started, 'utf8') === id)) throw new Error(`Port ${PORT} belongs to a browser this skill did not start. Set RESEARCH_SHOPS_PORT to a free port.`);
  if (!id) {
    const profile = path.join(stateDir, 'chrome-profile');
    fs.mkdirSync(profile, { recursive: true, mode: 0o700 });
    spawn(findChrome(), [`--user-data-dir=${profile}`, `--remote-debugging-port=${PORT}`, '--no-first-run', '--no-default-browser-check', 'about:blank'],
      { detached: true, stdio: 'ignore' }).unref();
    let now = null;
    for (let i = 0; i < 30 && !now; i++) { await sleep(500); now = await browserId(); }
    if (!now) throw new Error(`Chrome did not open its local port ${PORT}.`);
    fs.writeFileSync(started, now);
  }
  if (!sessionUp(SESSION)) {
    const r = cli(['attach', `--cdp=http://127.0.0.1:${PORT}`, `--session=${SESSION}`], { timeout: 60000 });
    if (!r.ok) throw new Error(`Could not connect to Chrome: ${(r.err || r.out).slice(0, 300)}`);
  }
  return SESSION;
}

// Account access takes two steps, with the user's confirmation in between: open the page in their own
// Chrome so they can check they are logged in, and only then ask for access to that tab.
export function openInUserChrome(url, profile = 'Default') {
  spawn(findChrome(), [`--profile-directory=${profile}`, url], { detached: true, stdio: 'ignore' }).unref();
}

export function shareUserTab({ profile = 'Default', waitMs = 900000 } = {}) {
  // The extension gives up after 30 seconds unless this variable raises the limit.
  const r = cli(['attach', profile === 'Default' ? '--extension=chrome' : `--cdp=extension://chrome/${profile}`, `--session=${ACCOUNT_SESSION}`, '--session-color=green'],
    { timeout: waitMs + 30000, env: { PLAYWRIGHT_MCP_CDP_TIMEOUT: String(waitMs) } });
  if (r.ok) return { shared: true, session: ACCOUNT_SESSION };
  const text = r.err + r.out;
  return { shared: false, reason: /closed the connect page/.test(text) ? 'declined: the user closed the sharing page' : text.replace(/\s+/g, ' ').slice(0, 300) };
}

// Runs fn(page, args) in the browser session. fn is serialised, so it must not use outer variables.
export function run(session, fn, args) {
  const file = path.join(workDir(), `run-${process.pid}-${Date.now()}.js`);
  fs.writeFileSync(file, `async page => await (${fn})(page, ${JSON.stringify(args)})`);
  try {
    const r = cli([`-s=${session}`, '--raw', 'run-code', `--filename=${file}`], { timeout: 300000 });
    try { return JSON.parse(r.out); } catch { throw new Error(`Browser step failed: ${(r.out + r.err).slice(0, 400)}`); }
  } finally {
    fs.rmSync(file, { force: true });
    fs.rmSync(path.join(workDir(), '.playwright-cli'), { recursive: true, force: true });
  }
}

// One tab per host, reused. On a CAPTCHA: one automatic retry in a new tab, then leave it open for the user.
/* c8 ignore start - runs inside playwright-cli */
export async function loadInTab(page, { url, host, navigate, retryWaitMs, settleMs, mode }) {
  const ctx = page.context();
  const hostOf = p => { try { return new URL(p.url()).host; } catch { return ''; } };
  const blocked = async p => /captcha|request could not be satisfied|^just a moment/i.test(await p.title().catch(() => '')) ||
    p.frames().some(f => /captcha-delivery\.com|allegrocaptcha\.com/.test(f.url())) ||
    await p.locator('form[action*="validateCaptcha"]').count().catch(() => 0) > 0;
  let failed = null;
  const open = async p => {
    failed = null;
    try { const code = (await p.goto(url, { waitUntil: 'domcontentloaded' }))?.status() ?? 200; if (code >= 400) failed = `http ${code}`; }
    catch (e) { failed = `error: ${String(e.message).split('\n')[0].slice(0, 200)}`; }
    await p.waitForTimeout(settleMs);
  };
  let tab = ctx.pages().find(p => hostOf(p) === host);
  if (!tab) { tab = ctx.pages().find(p => p.url() === 'about:blank') ?? await ctx.newPage(); navigate = true; }
  if (navigate) await open(tab);
  let retried = false;
  if (await blocked(tab)) {
    retried = true;
    await tab.waitForTimeout(retryWaitMs);
    const fresh = await ctx.newPage();
    await tab.close();
    tab = fresh;
    await open(tab);
    if (await blocked(tab)) return { status: 'captcha', retried, url: tab.url() };
  }
  // Amazon answers with an error page and code 200 when it refuses or fails.
  if (/^(lo sentimos|sorry|desculpe|tut uns leid)/i.test(await tab.title().catch(() => ''))) failed = 'site error';
  if (failed) return { status: failed, retried, url: tab.url() };
  const reject = tab.locator('[data-role="reject-rodo"]');
  if (await reject.isVisible().catch(() => false)) { await reject.click().catch(() => {}); await tab.waitForTimeout(1000); }
  if (mode.kind === 'allegro-search') {
    const elements = await tab.evaluate(() => {
      for (const s of document.querySelectorAll('script[type="application/json"]')) {
        try { const j = JSON.parse(s.textContent); const e = j.__listing_StoreState?.items?.elements ?? j.items?.elements; if (e) return e; } catch { /* other script */ }
      }
      return null;
    });
    return { status: elements ? 'ok' : 'changed', retried, elements: elements ?? [] };
  }
  if (mode.kind === 'wallapop-search') {
    const res = await tab.evaluate(async ({ query, maxPrice, pages, lat, lon, nearKm, paceMs }) => {
      const api = 'https://api.wallapop.com/api/v3/search/section?';
      const headers = { 'x-deviceos': '0', deviceos: '0' };
      const p = new URLSearchParams({ keywords: query, source: 'deep_link', order_by: 'most_relevance', search_id: crypto.randomUUID(), latitude: lat, longitude: lon,
        search_country: 'PT', search_section: 'organic_search_results', section_type: 'keyword_search' });
      if (maxPrice) p.set('max_sale_price', maxPrice);
      if (nearKm) p.set('distance_in_km', nearKm);
      const items = []; let next = p.toString(); let status = 200; let empty = 0;
      // Sorting by newest returns nothing for some searches of several words, so sort by relevance and use `created`.
      for (let i = 0; i < pages && next && empty < 3; i++) {
        if (i) await new Promise(r => setTimeout(r, paceMs));
        const r = await fetch(api + next, { headers }); status = r.status;
        if (!r.ok) break;
        const j = await r.json(); const got = j.data?.section?.items ?? [];
        items.push(...got); empty = got.length ? 0 : empty + 1;
        next = j.meta?.next_page ? new URLSearchParams({ next_page: j.meta.next_page }).toString() : null;
      }
      return { status, items };
    }, mode);
    return { status: res.status === 200 ? 'ok' : `http ${res.status}`, retried, elements: res.items };
  }
  return { status: 'ok', retried, html: await tab.content(), url: tab.url() };
}
/* c8 ignore stop */
