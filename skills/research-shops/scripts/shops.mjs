#!/usr/bin/env node
// Search shops and classifieds, skip listings already judged, filter, fetch photos. See SKILL.md.
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { parseArgs, promisify } from 'node:util';
import { fileURLToPath } from 'node:url';
import { SERVICES, serviceForUrl, parsePage, parseProduct, allegroGallery, triage, isNew, seenEntry, matchesQuery } from './services.mjs';
import { addOnTotal, compare, defaultPlaces, inCurrency, leftOut, locationScore, photoFolder, placeOf, priceScore, problems, rank, reachable, toGallery, toHtml, toMarkdown, unverified } from './report.mjs';
import { ACCOUNT_SESSION, ensureBrowser, loadInTab, openInUserChrome, run, shareUserTab, stateDir } from './browser.mjs';

// Settings live outside the skill folder, because installing a new version replaces that folder.
const CONFIG = process.env.RESEARCH_SHOPS_CONFIG || path.join(os.homedir(), '.agents', 'research-shops.json');
const UA = 'Mozilla/5.0 (compatible; research-shops/1.0)';
const sleep = ms => new Promise(r => setTimeout(r, ms));
const readJson = (f, fallback) => (fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, 'utf8')) : fallback);
const writeJson = (f, v) => { fs.mkdirSync(path.dirname(f), { recursive: true }); fs.writeFileSync(`${f}.tmp`, `${JSON.stringify(v, null, 2)}\n`); fs.renameSync(`${f}.tmp`, f); };
const expand = p => path.resolve(p.replace(/^~(?=$|[\\/])/, os.homedir()));

export function researchDir() {
  const dir = process.env.RESEARCH_SHOPS_HOME || readJson(CONFIG, {}).dir;
  if (!dir) throw new Error(`First use: ask the user where to keep their research (suggest ~/Documents/research-shops), then run: setup --dir "<folder>". Settings are saved in ${CONFIG}.`);
  return expand(dir);
}

const inGit = dir => { for (let d = dir; ; d = path.dirname(d)) { if (fs.existsSync(path.join(d, '.git'))) return true; if (d === path.dirname(d)) return false; } };

// Keeps photos, search runs and the list of judged offers out of Git. Other rules in an existing .gitignore stay.
function setup(dir, location) {
  const saved = readJson(CONFIG, {});
  if (location?.country && !/^[A-Z]{2}$/.test(location.country)) throw new Error('Give --country as two letters, for example ES.');
  if (dir || location) writeJson(CONFIG, { ...saved, ...(dir ? { dir: expand(dir) } : {}), ...(location ? { location: { ...saved.location, ...location } } : {}) });
  const root = researchDir(), ignore = path.join(root, '.gitignore');
  fs.mkdirSync(root, { recursive: true });
  const rules = fs.existsSync(ignore) ? fs.readFileSync(ignore, 'utf8') : '';
  if (inGit(root) && !/^!?\/?(\*\*\/)?data\/?\s*$/m.test(rules)) fs.writeFileSync(ignore, `${rules}${rules && !rules.endsWith('\n') ? '\n' : ''}# Photos, search runs and judged offers from research-shops\ndata/\n`);
  const where = readJson(CONFIG, {}).location;
  return { config: CONFIG, dir: root, location: where ?? 'not saved: ask the user for country, town and the regions they would drive to, then run setup with --country, --city, --regions, --lat=, --lon= and --near-km', insideGitRepository: inGit(root), gitignore: fs.existsSync(ignore) ? ignore : null };
}

export function topicDir(topic) {
  if (!/^[\w-]+$/.test(topic ?? '')) throw new Error('Give a topic name made of letters, digits, - or _.');
  return path.join(researchDir(), topic);
}
const files = topic => {
  const dir = topicDir(topic), data = path.join(dir, 'data');
  return { dir, brief: path.join(dir, 'brief.json'), offers: path.join(dir, 'offers.json'), seen: path.join(data, 'seen.json'), runs: path.join(data, 'runs'), photos: path.join(data, 'photos') };
};

// Waits so that requests to one host stay `ms` apart, also across separate runs of this script.
async function pace(host, ms) {
  const f = path.join(stateDir, 'pace.json');
  const wait = (readJson(f, {})[host] ?? 0) + ms + Math.random() * ms * 0.3 - Date.now();
  if (wait > 0) await sleep(Math.min(wait, ms * 1.3));
  writeJson(f, { ...readJson(f, {}), [host]: Date.now() });
}

// curl instead of fetch: OLX answers curl and refuses Node's client with 403. Retries once after "too many requests".
async function http(url, paceMs, retry = true) {
  await pace(new URL(url).host, paceMs);
  const mark = '\n#status:';
  const { stdout } = await promisify(execFile)('curl', ['-sSL', '--compressed', '--max-time', '40', '-A', UA, '-H', 'Accept-Language: pt-PT,pl;q=0.9,en;q=0.8', '-w', `${mark}%{http_code}`, '--', url],
    { maxBuffer: 64 * 1024 * 1024, windowsHide: true });
  const at = stdout.lastIndexOf(mark), status = Number(stdout.slice(at + mark.length));
  if (status === 429 && retry) { await sleep(60000); return http(url, paceMs, false); }
  return { status, body: stdout.slice(0, at) };
}

async function inTab(name, url, mode, { account } = {}) {
  const s = SERVICES[name] ?? { hosts: [new URL(url).host], paceMs: 5000 }; // no name: any other site
  await pace(s.hosts[0], s.paceMs);
  const session = account ? ACCOUNT_SESSION : await ensureBrowser();
  return run(session, loadInTab, { url, host: s.hosts[0], navigate: mode.kind !== 'wallapop-search', retryWaitMs: 60000, settleMs: 4000, mode: { paceMs: s.paceMs, ...mode } });
}

// A shop that is announced but not open redirects to another address.
async function isOpen(url) {
  const { stdout } = await promisify(execFile)('curl', ['-sSL', '-o', os.devNull, '--max-time', '30', '-A', UA, '-w', '%{url_effective}', '--', url], { windowsHide: true });
  return new URL(stdout).host === new URL(url).host;
}

export async function searchService(name, { query = '', maxPrice, used, pages = 3, lat, lon, nearKm, account } = {}) {
  const s = SERVICES[name];
  if (!s) throw new Error(`Unknown service ${name}. Known: ${Object.keys(SERVICES).join(', ')}`);
  const items = new Map();
  const add = list => list.forEach(i => items.set(i.key, i));
  let retried = false;
  const done = (status, text) => {
    const note = [retried && status === 'ok' ? 'a CAPTCHA cleared after reopening the page' : null, text].filter(Boolean).join('; ');
    return { service: name, query, status, ...(query ? { matching: [...items.values()].filter(i => matchesQuery(i, query)).length } : {}), ...(note ? { note } : {}), items: [...items.values()] };
  };
  if (name === 'wallapop') {
    const home = readJson(CONFIG, {}).location ?? {};
    if (lat === undefined || lon === undefined) ({ lat, lon } = home.lat === undefined ? { lat: 40.42, lon: -3.7 } : home);
    nearKm ??= home.nearKm;
    // Most listings are Spanish and crowd out the few nearby ones, so search the user's area first, then everywhere.
    for (const near of nearKm ? [String(nearKm), null] : [null]) {
      const r = await inTab(name, s.home, { kind: 'wallapop-search', query, maxPrice, pages, lat: String(lat), lon: String(lon), nearKm: near }, { account });
      retried ||= r.retried;
      add(s.parse(r.elements ?? []));
      if (r.status !== 'ok') return done(r.status);
    }
    return done('ok');
  }
  if (s.opensAt && !(await isOpen(s.opensAt))) return done('not open yet');
  for (let page = 0; page < (s.feed ? 1 : pages); page++) {
    const url = s.url({ query, maxPrice, used, page });
    const before = items.size;
    if (s.transport === 'browser') {
      const r = await inTab(name, url, { kind: name === 'allegro' ? 'allegro-search' : 'page' }, { account });
      retried ||= r.retried;
      if (r.status !== 'ok') return done(r.status);
      add(s.parse(r.elements ?? r.html));
      if (s.more && !s.more(r.html)) break;
    } else {
      const r = await http(url, s.paceMs);
      if (r.status !== 200) return done(`http ${r.status}`);
      add(s.parse(r.body));
      if (s.more && !s.more(r.body)) break;
    }
    if (items.size === before) break;
  }
  return done('ok', items.size ? undefined : 'no results: try other wordings sellers use, then check in a browser before trusting this');
}

async function details(url, { account } = {}) {
  const name = serviceForUrl(url);
  const s = SERVICES[name];
  // Some sites refuse the browser and answer a plain request, or the reverse, so try both.
  if (s?.plainDetails) {
    const r = await http(url, s.paceMs).catch(() => null);
    let facts = r?.status === 200 ? s.details(r.body) : null;
    if (facts && facts.price === null) { const o = await http(s.offersUrl(facts.id), s.paceMs).catch(() => null); if (o?.status === 200) facts = s.details(r.body, o.body); }
    if (facts) return { status: 'ok', ...facts };
  }
  if (s?.transport === 'browser') {
    const r = await inTab(name, url, { kind: 'page' }, { account });
    if (r.status !== 'ok') return { url, status: r.status };
    const page = parsePage(r.html, url);
    const facts = s.details?.(r.html);
    if (facts) return { status: 'ok', ...facts };
    if (name.startsWith('allegro')) page.images = allegroGallery(r.html);
    return { status: 'ok', ...page };
  }
  const r = await http(url, s?.paceMs ?? 3000);
  // Forums and small shops often refuse plain requests and open normally in Chrome.
  if (!s && [401, 403, 429, 503].includes(r.status)) {
    const page = await inTab(null, url, { kind: 'page' }, { account });
    return page.status === 'ok' ? { status: 'ok', via: 'research window', ...parsePage(page.html, url, 30000), product: parseProduct(page.html) } : { url, status: page.status };
  }
  if (r.status !== 200) return { url, status: `http ${r.status}` };
  return { status: 'ok', ...(s?.details?.(r.body) ?? { ...parsePage(r.body, url, s ? undefined : 30000), product: parseProduct(r.body) }) };
}

const blocked = status => status === 'captcha' || status === 'site error' || /^http (403|429|503)/.test(status);

async function runTopic(topic, { services, pages, account }) {
  const f = files(topic), brief = readJson(f.brief);
  if (!brief) throw new Error(`No brief at ${f.brief}. Run init first.`);
  const places = placesOf(brief), seen = readJson(f.seen, {}), status = [], found = new Map(), dropped = {};
  // Returns the queries left undone when the service blocks, so that one block never stops the others.
  const searchAll = async (name, conf, queries) => {
    for (const [i, query] of queries.entries()) {
      let r;
      try { r = await searchService(name, { ...conf, query, pages: pages ?? conf.pages ?? 2, account }); }
      catch (e) { r = { service: name, query, status: `error: ${e.message.slice(0, 200)}`, items: [] }; }
      const rules = { require: brief.require, reject: brief.reject, rejectTitle: brief.rejectTitle, maxPrice: conf.maxPrice, minPrice: conf.minPrice };
      let fresh = 0;
      for (const item of r.items) {
        const n = isNew(item, seen);
        const why = !n.fresh ? 'already seen' : !brief.pickupAnywhere && !reachable(item, placeOf(item, places)) ? 'pickup only, too far' : triage(item, rules);
        if (why) { (dropped[why] ??= new Map()).set(item.key, item.title); continue; }
        if (!found.has(item.key)) fresh++;
        found.set(item.key, n.priceWas ? { ...item, priceWas: n.priceWas } : item);
      }
      status.push({ service: name, query, status: r.status, results: r.items.length, ...(query ? { matching: r.items.filter(i => matchesQuery(i, query)).length } : {}), fresh, ...(r.note ? { note: r.note } : {}) });
      if (blocked(r.status)) return queries.slice(i);
      if (r.status === 'not open yet') return [];
    }
    return [];
  };
  const later = [];
  for (const [name, conf] of Object.entries(brief.services)) {
    if (services && !services.includes(name)) continue;
    const left = await searchAll(name, conf, SERVICES[name]?.feed ? [''] : conf.queries ?? []);
    if (!left.length) continue;
    later.push([name, conf, left]);
    console.error(`${name}: ${status.at(-1).status}, ${left.length} searches waiting. Continuing with the other services.`);
  }
  // Short limits often pass while the other services are searched, so try each blocked one once more at the end.
  const needsUser = [];
  for (const [name, conf, queries] of later) {
    const left = await searchAll(name, conf, queries);
    if (!left.length) continue;
    needsUser.push({ service: name, status: status.at(-1).status, searchesNotDone: left });
    console.error(`${name}: still ${status.at(-1).status}, needs the user.`);
  }
  const out = path.join(f.runs, `${new Date().toISOString().replace(/[:.]/g, '-')}.json`);
  // The user's regular services that this run left out, so that a forgotten one is noticed.
  const notSearched = services ? [] : Object.keys(readJson(CONFIG, {}).alwaysCheck ?? {}).filter(n => !status.some(s => s.service === n));
  const result = { topic, status, needsUser, notSearched, dropped: Object.fromEntries(Object.entries(dropped).map(([k, v]) => [k, { count: v.size, ...(/rule|match/.test(k) ? { examples: [...v.values()].slice(0, 5) } : {}) }])), candidates: [...found.values()] };
  writeJson(out, result);
  return { out, ...result };
}

const placesOf = brief => brief?.places ?? readJson(CONFIG, {}).places ?? defaultPlaces(readJson(CONFIG, {}).location);
const latestListing = (f, key) => {
  for (const r of (fs.existsSync(f.runs) ? fs.readdirSync(f.runs) : []).sort().reverse()) { const c = readJson(path.join(f.runs, r)).candidates.find(i => i.key === key); if (c) return { ...c, run: r.replace('.json', '') }; }
  return null;
};
const localPhotos = (f, key) => { const d = path.join(f.photos, photoFolder(key)); return fs.existsSync(d) ? fs.readdirSync(d).filter(n => /\.(jpe?g|png|webp)$/i.test(n)).sort() : []; };

// Adds the agent's judgements to offers.json. Nothing is saved unless every offer in the file is complete.
function judge(topic, input) {
  const f = files(topic), brief = readJson(f.brief), seen = readJson(f.seen, {});
  const criteria = brief?.criteria ?? [];
  if (criteria.some(c => c.id === 'location') && !placesOf(brief).length) throw new Error(`The criterion "location" needs "places" in ${CONFIG}. Ask the user which areas they prefer. Format: references/report.md.`);
  if (!criteria.length) throw new Error('brief.json has no "criteria". Agree them with the user first: id, label, weight, hint.');
  const all = readJson(f.offers, { offers: {} }), errors = [], replaced = [];
  const earlier = Object.fromEntries(Object.entries(all.offers).map(([key, o]) => [key, Object.fromEntries(Object.entries(o.scores ?? {}).map(([id, s]) => [id, s?.score]))]));
  for (const o of input.offers ?? []) {
    const found = latestListing(f, o.key);
    const facts = found && { service: found.service, title: found.title, url: found.url, price: found.price, currency: found.currency, city: found.city, region: found.region, country: found.country, shipping: found.shipping, created: found.created, refreshed: found.refreshed, views: found.views ?? null, favourites: found.favourites ?? null, reserved: found.reserved, photos: found.photos.length };
    const { live: _, ...judged } = o, { listing: stored, live, ...before } = all.offers[o.key] ?? {};
    // What `verify` read on the page is newer than the search, unless the search ran again since.
    const checked = live && !(found?.run > live.at.replace(/[:.]/g, '-'));
    const known = checked ? { ...facts, ...stored, ...live.now } : { ...stored, ...facts, ...(stored?.shipping === false ? { shipping: false } : {}) };
    if (SERVICES[o.key.split(':')[0]]?.compares && ['recommend', 'consider'].includes(o.verdict ?? before.verdict)) { errors.push(`${o.key}: a comparison site is only a lead and is often out of date. Open the shop it names with details, and judge the shop's own page`); continue; }
    // A second pass may send only what it adds, such as a quality score. The page check stays valid unless the facts changed.
    const offer = { ...before, ...judged, ...(before.scores || o.scores ? { scores: { ...before.scores, ...o.scores } } : {}), ...(live && !live.judgeAgain && !o.listing && !o.confirmed ? { live } : {}), listing: { ...known, ...o.listing } };
    const missing = problems(offer, criteria, localPhotos(f, o.key).length);
    if (offer.listing.currency && offer.listing.currency !== (brief.currency ?? 'EUR') && !brief.rates?.[offer.listing.currency]) missing.push(`brief.json rates.${offer.listing.currency}: look up today's rate to ${brief.currency ?? 'EUR'}`);
    if (missing.length) { errors.push(`${o.key}: ${missing.join('; ')}`); continue; }
    for (const [id, s] of Object.entries(o.scores ?? {})) {
      const was = before.scores?.[id]?.score;
      if (typeof was === 'number' && s?.score !== was) replaced.push({ key: o.key, criterion: id, was, now: s?.score ?? null });
    }
    all.offers[o.key] = offer;
    seen[o.key] = { verdict: offer.verdict, reason: offer.comment, price: offer.listing.price ?? null, date: new Date().toISOString().slice(0, 10) };
  }
  if (errors.length) throw new Error(`Nothing saved. Complete these first:\n${errors.join('\n')}`);
  if (input.needsUser?.some(n => typeof n !== 'string')) throw new Error('needsUser: write each point as one sentence for the user.');
  for (const k of ['title', 'summary', 'coverage', 'needsUser']) if (input[k] !== undefined) all[k] = input[k];
  writeJson(f.offers, all);
  writeJson(f.seen, seen);
  // Every offer meant for the report counts, also one this pass left alone: it can now share a score with one that changed.
  const rows = [...new Set(replaced.map(r => r.criterion))].flatMap(id => Object.entries(all.offers)
    .filter(([, o]) => ['recommend', 'consider'].includes(o.verdict))
    .map(([key, o]) => ({ key, criterion: id, was: earlier[key]?.[id], now: o.scores?.[id]?.score })));
  return { all, replaced, evened: evened(rows) };
}

const withDelivery = (price, delivery) => (price === null ? null : Math.round((price + (delivery ?? 0)) * 100) / 100);

// Offers whose scores in one criterion differed before this pass and are now equal, where the pass changed at least one.
// A source about a brand or series tends to give its members one score, which can erase what their specifications tell apart.
export function evened(rows) {
  const groups = new Map();
  for (const r of rows) if (typeof r.was === 'number' && typeof r.now === 'number') {
    const id = `${r.criterion}=${r.now}`;
    groups.set(id, [...(groups.get(id) ?? []), r]);
  }
  return [...groups.values()].filter(g => new Set(g.map(r => r.was)).size > 1 && g.some(r => r.was !== r.now))
    .map(g => `${g[0].criterion}: ${g.map(r => `${r.key} ${r.was}`).join(', ')} -> all ${g[0].now}`);
}

// Every judged offer stays in offers.json. Only the best of them get photos, a check of the live page and a place in the report.
function ranking(topic, top) {
  const f = files(topic), brief = readJson(f.brief), all = readJson(f.offers);
  if (!all) throw new Error('No judged offers yet. Run judge first.');
  const currency = brief.currency ?? 'EUR', places = placesOf(brief), byPlace = brief.criteria.some(c => c.id === 'location');
  const entries = Object.entries(all.offers).map(([key, o]) => { const s = SERVICES[key.split(':')[0]];
    return { ...o, key, shop: Boolean(s?.shop || o.listing.shop), compares: Boolean(s?.compares), place: placeOf(o.listing, places), converted: withDelivery(inCurrency(o.listing, currency, brief.rates), inCurrency({ ...o.listing, price: o.listing.delivery }, currency, brief.rates)) }; });
  const why = new Map(entries.map(o => [o.key, leftOut(brief.pickupAnywhere ? { ...o, place: null } : o, brief.minQuality)]));
  const prices = entries.filter(o => !why.get(o.key)).map(o => o.converted);
  const scored = rank(entries.map(o => ({ ...o, scores: { ...o.scores, ...(o.scores?.price ? { price: priceScore(o.scores.price, o.converted, prices) } : {}),
    ...(byPlace ? { location: locationScore(o.listing, o.place, o.shop) } : {}) } })), brief.criteria);
  const fit = scored.filter(o => !why.get(o.key)), count = top ?? brief.top ?? 15;
  return { f, brief, all, currency, places, best: fit.slice(0, count), rest: [...fit.slice(count).map(o => ({ ...o, why: `below the best ${count}` })), ...scored.filter(o => why.get(o.key)).map(o => ({ ...o, why: why.get(o.key) }))] };
}

// Opens the offers meant for the report and compares them with what was judged. Skips those checked already.
async function verify(topic, { top, again } = {}) {
  const { f, all, best } = ranking(topic, top), rows = [];
  for (const { key, shop } of best) {
    const o = all.offers[key];
    if (!again && !unverified([{ ...o, key, shop }]).length) continue;
    const d = await details(o.listing.url).catch(e => ({ status: `error: ${e.message.slice(0, 200)}` }));
    const at = new Date().toISOString();
    if (d.status !== 'ok') o.live = { at, status: d.status, changes: [] };
    else if (!d.key && !d.product) o.live = { at, status: 'ok', changes: [], byHand: true };
    else { const c = compare(o.listing, d.key ? d : { price: d.product.price, currency: d.product.currency ?? o.listing.currency, active: d.product.active }); o.listing = c.listing; o.live = { at, status: 'ok', ...(d.product?.active === null ? { byHand: true } : {}), changes: c.changes, judgeAgain: c.judgeAgain, now: c.now }; }
    const l = o.listing;
    rows.push({ key, ...o.live, at: undefined, title: l.title, price: l.price, created: l.created, refreshed: l.refreshed, views: l.views, favourites: l.favourites, seller: l.seller,
      ...(o.live.byHand ? { note: 'no structured facts on this site: compare price, dates and availability with this text', text: d.text?.slice(0, 2500) } : {}) });
    writeJson(f.offers, all);
  }
  return { checked: rows, alreadyChecked: best.length - rows.length, ...(rows.length ? { next: 'Judge again what changed or ended. Other offers may then move up: run photos and verify until report accepts.' } : {}) };
}

function report(topic, top) {
  const { f, brief, all, currency, places, best, rest } = ranking(topic, top);
  const missing = best.flatMap(o => { const p = problems(o, brief.criteria, localPhotos(f, o.key).length, true); return p.length ? [`${o.key}: ${p.join('; ')}`] : []; });
  if (missing.length) throw new Error(`Complete these with photos and judge first:\n${missing.join('\n')}`);
  const open = unverified(best);
  if (open.length) throw new Error(`Run verify first, then correct what changed:\n${open.join('\n')}`);
  const offers = best.map(o => ({ ...o, photos: localPhotos(f, o.key).map(n => ['data', 'photos', photoFolder(o.key), n].map(encodeURIComponent).join('/')) }));
  const others = rest.filter(o => !o.compares).map(o => ({ title: o.listing.title, url: o.listing.url, price: o.listing.price === null || o.listing.price === undefined ? 'no price' : `${o.listing.price} ${o.listing.currency ?? ''}`.trim(), why: o.why === 'rejected' ? o.comment : o.why }));
  const r = { topic, title: all.title ?? topic, summary: all.summary, coverage: all.coverage, needsUser: all.needsUser, neededBy: brief.neededBy, generated: new Date().toISOString().slice(0, 10), currency, criteria: brief.criteria, places: places.map(p => p.label), offers, leftOut: others };
  const md = path.join(f.dir, 'report.md'), html = path.join(f.dir, 'report.html');
  fs.writeFileSync(md, toMarkdown(r));
  fs.writeFileSync(html, toHtml(r));
  return { markdown: md, html, ranking: offers.map(o => ({ key: o.key, score: o.total.score, title: o.listing.title })) };
}

const ext = type => ({ 'image/png': 'png', 'image/webp': 'webp' }[type?.split(';')[0]] ?? 'jpg');
async function photos(topic, key, urls) {
  const f = files(topic);
  let list = urls?.map(url => ({ url }));
  list ??= latestListing(f, key)?.photos;
  if (!list?.length) throw new Error(`No photos known for ${key}. Run details on its URL and pass the images with --url.`);
  const dir = path.join(f.photos, photoFolder(key));
  fs.mkdirSync(dir, { recursive: true });
  const saved = [];
  for (const [i, p] of list.entries()) {
    const r = await fetch(p.url, { headers: { 'user-agent': UA }, signal: AbortSignal.timeout(60000) });
    if (!r.ok || !/^image\//.test(r.headers.get('content-type') ?? '')) { saved.push({ url: p.url, status: r.status }); continue; }
    const file = path.join(dir, `${String(i + 1).padStart(2, '0')}.${ext(r.headers.get('content-type'))}`);
    fs.writeFileSync(file, Buffer.from(await r.arrayBuffer()));
    saved.push({ file, ...(p.width ? { stored: `${p.width}x${p.height}` } : {}) });
    await sleep(300);
  }
  return saved;
}

// Photos only for the offers meant for the report. Those of other offers are deleted: they can be downloaded again.
async function reportPhotos(topic, top) {
  const { f, best } = ranking(topic, top), keep = new Set(best.map(o => photoFolder(o.key))), saved = {};
  const removed = (fs.existsSync(f.photos) ? fs.readdirSync(f.photos, { withFileTypes: true }) : []).filter(d => d.isDirectory() && !keep.has(d.name)).map(d => d.name);
  for (const name of removed) fs.rmSync(path.join(f.photos, name), { recursive: true });
  for (const o of best) {
    if (localPhotos(f, o.key).length || o.listing.photos === 0) continue;
    const page = await details(o.listing.url).catch(() => ({})), urls = (page.photos ?? []).map(p => p.url);
    try { saved[o.key] = (await photos(topic, o.key, urls.length ? urls : undefined)).filter(p => p.file).length; } catch (e) { saved[o.key] = e.message; }
  }
  return { downloaded: saved, removed, look: best.map(o => path.join(f.photos, photoFolder(o.key))) };
}

// A checklist to take to the meeting, filled with what the research knows. It never overwrites one the user or agent edited.
function checklist(topic, key) {
  const f = files(topic), all = readJson(f.offers), o = all?.offers?.[key];
  if (!o) throw new Error(`${key} is not in offers.json. Judge it first.`);
  const out = path.join(f.dir, `checklist-${photoFolder(key)}.md`);
  if (fs.existsSync(out)) return { file: out, created: false };
  const brief = readJson(f.brief) ?? {}, l = o.listing, currency = brief.currency ?? l.currency ?? '', bullets = items => (items?.length ? items.map(i => `- [ ] ${i}`).join('\n') : '- (none known)');
  const price = typeof l.price === 'number' ? `${l.price} ${l.currency ?? ''}`.trim() : 'unknown';
  const fill = { title: l.title, url: l.url, price, place: [l.city, l.region, l.country].filter(Boolean).join(', ') || 'unknown',
    seller: [l.seller?.name, l.seller?.rating && `rated ${l.seller.rating}`].filter(Boolean).join(', ') || 'see the listing',
    // Add-ons are priced in the report currency, so the listing price is converted first; without a rate the total stays unknown.
    total: (() => { if (!o.addOns?.length) return price; const base = inCurrency(l, currency, brief.rates); return typeof base === 'number' ? `about ${Math.round(base + addOnTotal(o))} ${currency}${o.addOns.some(a => typeof a.price !== 'number') ? ', not counting unknown prices' : ''}` : `unknown: no rate from ${l.currency} to ${currency}`; })(),
    unknowns: bullets(o.unknowns), included: bullets(o.included), addOns: o.addOns?.length ? o.addOns.map(a => `- ${a.item}${typeof a.price === 'number' ? `: about ${a.price} ${currency}` : ''}${a.why ? ` (${a.why})` : ''}`).join('\n') : '- Nothing known yet.' };
  const template = fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'assets', 'checklist.md'), 'utf8');
  fs.writeFileSync(out, template.replace(/\{\{(\w+)\}\}/g, (_, k) => String(fill[k] ?? '')));
  return { file: out, created: true };
}

// Downloads the manifest's pictures into data/gallery once and writes gallery.html beside the report.
async function gallery(topic, manifest) {
  const f = files(topic), dir = path.join(f.dir, 'data', 'gallery'), failed = [], local = new Map();
  fs.mkdirSync(dir, { recursive: true });
  const items = (manifest.sections ?? []).flatMap(s => (s.rows ?? []).flatMap(r => (r.cells ?? []).flat()));
  for (const it of items) {
    const url = it?.image;
    if (!url || local.has(url)) continue;
    if (!/^https?:\/\//.test(url)) {
      // A local picture must stay inside the topic folder, also through links, so one research never shows another's photos.
      let real = null;
      try { real = fs.realpathSync(path.resolve(f.dir, url)); } catch {}
      const inside = real && real.startsWith(fs.realpathSync(f.dir) + path.sep);
      // Only raster pictures: an SVG opened full size is a document that can run scripts.
      const raster = /\.(?:jpe?g|png|webp|gif|avif)$/i.test(real ?? '');
      // Each path segment is encoded, so a name such as "Moon #1.png" is not read as a URL fragment.
      local.set(url, inside && raster ? path.relative(f.dir, real).split(path.sep).map(encodeURIComponent).join('/') : null);
      if (!inside || !raster) failed.push({ image: url, reason: !real ? 'no such file' : !inside ? 'outside the topic folder' : 'not a raster image' });
      continue;
    }
    const name = crypto.createHash('sha256').update(url).digest('hex').slice(0, 16), done = fs.readdirSync(dir).find(n => n.startsWith(`${name}.`));
    if (done) { local.set(url, `data/gallery/${done}`); continue; }
    try {
      const r = await fetch(url, { headers: { 'user-agent': UA }, signal: AbortSignal.timeout(60000) });
      const type = r.headers.get('content-type') ?? '', size = Number(r.headers.get('content-length') ?? 0);
      if (!r.ok || !/^image\/(?:jpeg|png|webp|gif|avif)\b/.test(type) || size > 15e6) { failed.push({ image: url, reason: r.ok ? `not an image or too large (${type})` : `http ${r.status}` }); local.set(url, null); continue; }
      // Count bytes as they arrive: a server need not announce the size.
      const chunks = [];
      let bytes = 0;
      for await (const chunk of r.body) {
        bytes += chunk.length;
        if (bytes > 15e6) break;
        chunks.push(chunk);
      }
      if (bytes > 15e6) { failed.push({ image: url, reason: 'too large' }); local.set(url, null); continue; }
      const body = Buffer.concat(chunks);
      const file = `${name}.${ext(type)}`;
      fs.writeFileSync(path.join(dir, file), body);
      local.set(url, `data/gallery/${file}`);
      await sleep(1000);
    } catch (e) { failed.push({ image: url, reason: e.message.slice(0, 120) }); local.set(url, null); }
  }
  const out = path.join(f.dir, 'gallery.html');
  fs.writeFileSync(out, toGallery(manifest, it => local.get(it.image) ?? null));
  return { html: out, pictures: [...local.values()].filter(Boolean).length, failed };
}

const BRIEF = {
  purpose: '', services: {}, require: [], reject: [], rejectTitle: [],
  currency: 'EUR', rates: {}, criteria: [{ id: 'price', label: 'Price', weight: 50, hint: 'against a fair price' }, { id: 'quality', label: 'Quality and reviews', weight: 50, hint: 'materials, reliability and results, from reviews and owners' }],
  top: 15, minQuality: 5, pickupAnywhere: false,
  permissions: { readMessages: false, sendMessages: false, offersOrBids: false, revealPhone: false, favourites: false, savedAlerts: false, useAccount: false },
};
const readInput = file => { if (!file || !fs.existsSync(expand(file))) throw new Error('Give the JSON file with your judgements. Format: references/report.md.'); return readJson(expand(file)); };
const USAGE = `node shops.mjs <command>
  setup [--dir folder]              first use: where to keep research, with a .gitignore inside a Git repository,
                                    and where the user is [--country ES --city c --regions a,b --lat=n --lon=n --near-km n]
  services                          list services and how each is read
  init <topic>                      create the private folder and an empty brief
  check [--service a,b]             test access with one small search each
  search --service s --query q      one search, JSON output [--max-price n --pages n --used --account]
  run <topic>                       every search in the brief, new matches only [--service a,b --pages n --exit-code]
  details <url>                     full text and images of one listing, forum thread or shop page [--account]
  shortlist <topic>                 the best judged offers and why the others are left out [--top n]
  checklist <topic> <key>           write checklist-<key>.md to take to the meeting
  gallery <topic> <manifest.json>   side-by-side example results, writes gallery.html (format: references/report.md)
  photos <topic>                    photos for the shortlist only, deletes those of other offers [--top n]
  photos <topic> <key>              photos of one offer [--url u, repeatable]
  seen <topic> [<key> --verdict v --reason r --price n]   list or record judged listings
  judge <topic> <file.json>         add judged offers, refused until each one is complete
  verify <topic>                    open each shortlisted offer and compare it with the judged facts [--top n --again]
  report <topic>                    write report.md and report.html from the shortlist [--top n]
  open-account <url>                open a page in the user's own Chrome [--profile name]
  share-account --logged-in         ask for access to that tab, after the user confirmed the login`;

async function main() {
  const { values: o, positionals: [cmd, a, b] } = parseArgs({ allowPositionals: true, options: {
    service: { type: 'string' }, query: { type: 'string' }, 'max-price': { type: 'string' }, pages: { type: 'string' }, top: { type: 'string' }, again: { type: 'boolean' }, used: { type: 'boolean' },
    account: { type: 'boolean' }, 'exit-code': { type: 'boolean' }, verdict: { type: 'string' }, reason: { type: 'string' }, price: { type: 'string' },
    url: { type: 'string', multiple: true }, profile: { type: 'string' }, 'logged-in': { type: 'boolean' }, dir: { type: 'string' },
    country: { type: 'string' }, city: { type: 'string' }, regions: { type: 'string' }, lat: { type: 'string' }, lon: { type: 'string' }, 'near-km': { type: 'string' },
  } });
  const num = v => (v === undefined ? undefined : Number(v));
  const list = o.service?.split(',');
  const print = v => console.log(JSON.stringify(v, null, 2));
  if (cmd === 'services') return print(Object.fromEntries(Object.entries(SERVICES).map(([k, s]) => [k, { transport: s.transport, secondsBetweenPages: s.paceMs / 1000 }])));
  if (cmd === 'setup') {
    const at = { country: o.country?.toUpperCase(), city: o.city, regions: o.regions?.split(',').map(r => r.trim()).filter(Boolean), lat: num(o.lat), lon: num(o.lon), nearKm: num(o['near-km']) };
    if ([at.lat, at.lon, at.nearKm].some(Number.isNaN)) throw new Error('--lat, --lon and --near-km must be numbers.');
    const given = Object.fromEntries(Object.entries(at).filter(([, v]) => v !== undefined));
    return print(setup(o.dir, Object.keys(given).length ? given : undefined));
  }
  if (cmd === 'init') {
    const f = files(a);
    setup();
    const usual = Object.entries(readJson(CONFIG, {}).alwaysCheck ?? {}).map(([name, conf]) => [name, { queries: [], ...conf }]);
    if (!fs.existsSync(f.brief)) writeJson(f.brief, usual.length ? { ...BRIEF, services: Object.fromEntries(usual) } : BRIEF);
    return print({ brief: f.brief, requirements: path.join(f.dir, 'requirements.md'), seen: f.seen, learnings: path.join(researchDir(), 'learnings.md') });
  }
  if (cmd === 'check') {
    const rows = [];
    for (const name of list ?? Object.keys(SERVICES)) {
      try { const r = await searchService(name, { query: o.query ?? 'bosch', pages: 1, account: o.account }); rows.push({ service: name, status: r.status, results: r.items.length }); }
      catch (e) { rows.push({ service: name, status: `error: ${e.message}`, results: 0 }); }
    }
    return print(rows);
  }
  if (cmd === 'search') return print(await searchService(o.service, { query: o.query, maxPrice: num(o['max-price']), pages: num(o.pages), used: o.used, account: o.account }));
  if (cmd === 'details') return print(await details(a, { account: o.account }));
  if (cmd === 'photos') return print(b ? await photos(a, b, o.url) : await reportPhotos(a, num(o.top)));
  if (cmd === 'checklist') return print(checklist(a, b));
  if (cmd === 'gallery') return print(await gallery(a, readInput(b)));
  if (cmd === 'shortlist') { const { best, rest } = ranking(a, num(o.top)); const row = x => ({ key: x.key, score: x.total.score, price: x.converted, title: x.listing.title }); return print({ best: best.map(row), leftOut: rest.map(x => ({ ...row(x), why: x.why })) }); }
  if (cmd === 'run') {
    const r = await runTopic(a, { services: list, pages: num(o.pages), account: o.account });
    const places = placesOf(readJson(files(a).brief));
    print({ file: r.out, status: r.status, needsUser: r.needsUser, notSearched: r.notSearched, dropped: r.dropped, candidates: r.candidates.map(c => ({ ...c, place: placeOf(c, places) })).sort((x, y) => (x.place?.level ?? 99) - (y.place?.level ?? 99)).map(c => ({ key: c.key, place: c.place?.label, price: c.price, currency: c.currency, priceWas: c.priceWas, title: c.title, city: c.city, country: c.country, shipping: c.shipping, created: c.created?.slice(0, 10), photos: c.photos.length, url: c.url })) });
    if (o['exit-code']) process.exitCode = r.candidates.length ? 10 : r.needsUser.length || r.status.some(s => !['ok', 'not open yet'].includes(s.status) && !blocked(s.status)) ? 11 : 0;
    return undefined;
  }
  if (cmd === 'judge') {
    const r = judge(a, readInput(b));
    return print({ judged: Object.keys(r.all.offers).length, ...(r.replaced.length ? { replaced: r.replaced } : {}),
      ...(r.evened.length ? { evened: r.evened, check: 'These offers differed in a criterion and now share one score. Keep a difference that comes from their specifications, such as size, power or focal length; a review of the maker does not remove it.' } : {}) });
  }
  if (cmd === 'verify') return print(await verify(a, { top: num(o.top), again: o.again }));
  if (cmd === 'report') return print(report(a, num(o.top)));
  if (cmd === 'seen') {
    const f = files(a), seen = readJson(f.seen, {});
    if (!b) return print(seen);
    if (!/^[\w.-]+:./.test(b)) throw new Error('Give the key with its service, for example olx.pt:123456 or olx.pt:IDabC1.');
    if (!o.verdict) return print(seenEntry({ key: b }, seen));
    seen[b] = { verdict: o.verdict, reason: o.reason ?? '', price: num(o.price) ?? null, date: new Date().toISOString().slice(0, 10) };
    writeJson(f.seen, seen);
    return print({ [b]: seen[b] });
  }
  if (cmd === 'open-account') { openInUserChrome(a, o.profile); return print({ opened: a, next: 'Ask the user to confirm they are logged in on this page. Only then run share-account --logged-in.' }); }
  if (cmd === 'share-account') {
    if (!o['logged-in']) throw new Error('Ask the user to confirm they are logged in first. Without a login, use the research window instead.');
    return print(shareUserTab({ profile: o.profile }));
  }
  console.log(USAGE);
  if (cmd) process.exitCode = 2;
  return undefined;
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) main().catch(e => { console.error(e.message); process.exitCode = 1; });
