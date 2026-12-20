const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const scripts = path.resolve(__dirname, '../skills/research-shops/scripts');
const load = () => import(`file://${scripts}/services.mjs`);
const shops = path.join(scripts, 'shops.mjs');

test('parsePrice reads Polish, Portuguese and plain amounts', async () => {
  const { parsePrice } = await load();
  for (const [text, value] of [['1 999,95 zł', 1999.95], ['372,86\u00a0€', 372.86], ['1.200 €', 1200], ['1.234,50 €', 1234.5], ['54.99', 54.99], ['150', 150], ['', null], [undefined, null]]) {
    assert.equal(parsePrice(text), value, String(text));
  }
});

test('OLX listings keep both ids, the creation date and the largest photo', async () => {
  const { parseOlx } = await load();
  const [item] = parseOlx({ data: [{
    id: 1, url: 'https://www.olx.pt/d/anuncio/old-scope-IDabC1.html', title: 'Old scope', created_time: '2025-01-02T00:00:00Z', last_refresh_time: '2026-12-01T00:00:00Z',
    description: 'Line<br />two &amp; more', location: { city: { name: 'Porto' }, region: { name: 'Porto' } },
    params: [{ key: 'price', value: { value: 150, currency: 'EUR' } }, { key: 'state', value: { key: 'used' } }],
    photos: [{ link: 'https://cdn.example/files/a-PT/image;s={width}x{height}', width: 924, height: 2000 }],
  }] }, 'olx.pt');
  assert.equal(item.key, 'olx.pt:1');
  assert.deepEqual(item.aliases, ['olx.pt:IDabC1']);
  assert.equal(item.price, 150);
  assert.equal(item.created, '2025-01-02T00:00:00Z');
  assert.equal(item.description, 'Line\ntwo & more');
  assert.deepEqual(item.photos, [{ url: 'https://cdn.example/files/a-PT/image;s=4000x4000', width: 924, height: 2000 }]);
});

test('an OLX listing page is read from its embedded state', async () => {
  const { parseOlxPage } = await load();
  const state = JSON.stringify({ ad: { ad: { id: 7, title: 'A "quoted" title', url: 'https://www.olx.pt/d/anuncio/x-IDzz9.html', isActive: true, price: { displayValue: '1.200 €' }, photos: ['https://cdn.example/b/image;s=10x10'], description: 'ok' } } });
  const item = parseOlxPage(`<script>window.__PRERENDERED_STATE__= ${JSON.stringify(state)};\n</script>`, 'olx.pt');
  assert.equal(item.title, 'A "quoted" title');
  assert.equal(item.price, 1200);
  assert.equal(parseOlxPage('<html></html>', 'olx.pt'), null);
});

test('Wallapop, Allegro and Allegro Lokalnie share the listing shape', async () => {
  const { parseWallapop, parseAllegro, parseAllegroLokalnie } = await load();
  const [w] = parseWallapop([{ id: 'x', web_slug: 'scope-123', title: 'S', price: { amount: 5, currency: 'EUR' }, created_at: 0, shipping: { item_is_shippable: true, user_allows_shipping: false }, images: [{ urls: { big: 'https://w/b.jpg' } }] }]);
  assert.equal(w.shipping, false);
  assert.deepEqual(w.aliases, ['wallapop:123']);
  const a = parseAllegro([{ id: 'banner' }, { offerId: '9', title: { text: 'T' }, price: { mainPrice: { amount: '54.99', currency: 'PLN' } }, mainThumbnail: 'https://a.allegroimg.com/s180/11/ab/T' }]);
  assert.equal(a.length, 1);
  assert.equal(a[0].photos[0].url, 'https://a.allegroimg.com/original/11/ab/T');
  const list = { '@type': 'ItemList', itemListElement: [{ item: { name: 'N', url: 'https://allegrolokalnie.pl/oferta/n-1', offers: { price: '99', priceCurrency: 'PLN' } } }] };
  assert.equal(parseAllegroLokalnie(`<script type="application/ld+json">broken</script><script type="application/ld+json">${JSON.stringify(list)}</script>`)[0].key, 'allegrolokalnie:n-1');
});

test('Amazon, Astropolis and Astromaniak are parsed from their own markup', async () => {
  const { parseAmazon, parseAstropolis, parseAstromaniak } = await load();
  const amazon = parseAmazon('<div data-component-type="s-search-result"><a href="/-/pt/dp/B0GT3VFN84/ref=1"><h2><span>Scope &amp; case</span></h2></a><span class="a-price"><span class="a-offscreen">372,86&nbsp;€</span></span><img class="s-image" src="https://m.media-amazon.com/images/I/4._AC_UL320_.jpg"></div>', 'amazon.es');
  assert.equal(amazon[0].price, 372.86);
  assert.equal(amazon[0].photos[0].url, 'https://m.media-amazon.com/images/I/4.jpg');
  const rss = parseAstropolis('<item><title>P&#x142;ytka</title><link>https://astropolis.pl/classifieds/item/1-p/</link><description><![CDATA[<p>Opis</p>]]></description><guid isPermaLink="false">1</guid><pubDate>Wed, 16 Dec 2026 21:00:40 +0000</pubDate></item>');
  assert.equal(rss[0].title, 'Płytka');
  assert.equal(rss[0].created, '2026-12-16T21:00:40.000Z');
  const link = '<a href="./viewtopic.php?t=5&amp;sid=a" class="topictitle x">[S] Scope</a>';
  assert.deepEqual(parseAstromaniak(link + link).map(i => i.key), ['astromaniak:5']);
});

test('triage ignores accents and case and names the rule', async () => {
  const { triage } = await load();
  const rules = { require: ['telesc[oó]pio'], reject: ['powerseeker', '\\b114/1000\\b'], maxPrice: 280 };
  assert.equal(triage({ title: 'TELESCÓPIO Vixen', price: 200 }, rules), null);
  assert.equal(triage({ title: 'Telescopio', description: 'tubo 114/1000', price: 100 }, rules), 'reject rule: \\b114/1000\\b');
  assert.equal(triage({ title: 'Livro', price: 5 }, rules), 'title does not match the topic');
  assert.equal(triage({ title: 'Telescopio', price: 300 }, rules), 'price over 280');
  const titleOnly = { ...rules, rejectTitle: ['^tr[ií]pode'] };
  assert.equal(triage({ title: 'Trípode telescopio', price: 50 }, titleOnly), 'title rule: ^tr[ií]pode');
  assert.equal(triage({ title: 'Telescopio', description: 'Trípode incluido', price: 50 }, titleOnly), null);
});

test('only offers with every word of the query count as matching', async () => {
  const { matchesQuery } = await load();
  assert.equal(matchesQuery({ title: 'Japońska luneta', description: 'Teleskop Tasco' }, 'teleskop japonska'), true);
  assert.equal(matchesQuery({ title: 'Teleskop Sky-Watcher', description: '' }, 'teleskop japan'), false);
});

test('a blocked service does not stop the others and is tried again at the end', { skip: process.platform === 'win32' }, () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-'));
  const bin = path.join(root, 'bin'), log = path.join(root, 'log');
  fs.mkdirSync(bin);
  // Stands in for curl: www.olx.pt is refused as many times as BLOCKS says, everything else answers with one listing.
  fs.writeFileSync(path.join(bin, 'curl'), `#!${process.execPath}
const fs = require('node:fs');
const url = new URL(process.argv.at(-1)), log = ${JSON.stringify(log)};
if (process.argv.includes('%{url_effective}')) { process.stdout.write('https://www.amazon.es/'); process.exit(); }
fs.appendFileSync(log, url.host + '\\n');
const asked = fs.readFileSync(log, 'utf8').split('\\n').filter(h => h === 'www.olx.pt').length;
const refused = url.host === 'www.olx.pt' && asked <= Number(process.env.BLOCKS);
const ad = { id: 1, url: 'https://' + url.host + '/d/anuncio/scope-IDa1.html', title: 'Scope', description: '', params: [], photos: [] };
process.stdout.write((refused ? '' : JSON.stringify({ data: [ad] })) + '\\n#status:' + (refused ? 403 : 200));
`, { mode: 0o755 });
  const run = blocks => {
    fs.rmSync(log, { force: true });
    const env = { ...process.env, PATH: `${bin}${path.delimiter}${process.env.PATH}`, RESEARCH_SHOPS_HOME: path.join(root, 'home'), RESEARCH_SHOPS_STATE: path.join(root, `state${blocks}`), BLOCKS: String(blocks) };
    const node = (...args) => spawnSync(process.execPath, [shops, ...args], { env, encoding: 'utf8' });
    node('init', 'scopes');
    const brief = path.join(root, 'home', 'scopes', 'brief.json');
    fs.writeFileSync(brief, JSON.stringify({ services: { 'olx.pt': { queries: ['scope'] }, 'olx.pl': { queries: ['scope'] }, 'amazon.pt': { queries: ['scope'] } } }));
    const r = node('run', 'scopes', '--pages', '1', '--exit-code');
    return { ...JSON.parse(r.stdout), exit: r.status, judge: key => node('seen', 'scopes', key, '--verdict', 'reject'), stderr: r.stderr, order: fs.readFileSync(log, 'utf8').trim().split('\n') };
  };
  try {
    const recovered = run(1);
    assert.deepEqual(recovered.order, ['www.olx.pt', 'www.olx.pl', 'www.olx.pt']);
    assert.deepEqual(recovered.needsUser, []);
    assert.match(recovered.stderr, /olx\.pt: http 403, 1 searches waiting/);
    const stuck = run(2);
    assert.deepEqual(stuck.needsUser, [{ service: 'olx.pt', status: 'http 403', searchesNotDone: ['scope'] }]);
    assert.deepEqual(stuck.candidates.map(c => c.key), ['olx.pl:1']);
    assert.deepEqual([recovered.exit, stuck.exit], [10, 10]);
    for (const key of ['olx.pt:1', 'olx.pl:1']) stuck.judge(key);
    // A shop that has not opened yet is expected, not a failure that monitoring should report.
    const quiet = run(1);
    assert.deepEqual([quiet.exit, quiet.status.find(s => s.service === 'amazon.pt').status], [0, 'not open yet']);
    assert.equal(run(2).exit, 11);
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
});

test('a judged listing returns only after a 10% price drop, also by its short id', async () => {
  const { isNew } = await load();
  const seen = { 'olx.pt:IDabC1': { verdict: 'reject', price: 100 } };
  const item = { key: 'olx.pt:1', aliases: ['olx.pt:IDabC1'] };
  assert.deepEqual(isNew({ ...item, price: 95 }, seen), { fresh: false });
  assert.deepEqual(isNew({ ...item, price: 90 }, seen), { fresh: true, priceWas: 100 });
  assert.deepEqual(isNew({ ...item, price: 0 }, seen), { fresh: true, priceWas: 100 });
  assert.deepEqual(isNew({ ...item, price: null }, seen), { fresh: false });
  assert.deepEqual(isNew({ key: 'olx.pt:2', price: 1 }, seen), { fresh: true });
});

test('the command line keeps topics inside the private folder and gates account access', () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-'));
  const env = { ...process.env, RESEARCH_SHOPS_HOME: home };
  const node = (...args) => spawnSync(process.execPath, [shops, ...args], { env, encoding: 'utf8' });
  try {
    execFileSync(process.execPath, [shops, 'init', 'scopes'], { env });
    const brief = JSON.parse(fs.readFileSync(path.join(home, 'scopes', 'brief.json'), 'utf8'));
    assert.ok(Object.values(brief.permissions).every(v => v === false));
    node('seen', 'scopes', 'olx.pt:ID1', '--verdict', 'reject', '--reason', 'toy', '--price', '60');
    assert.equal(JSON.parse(node('seen', 'scopes').stdout)['olx.pt:ID1'].price, 60);
    assert.match(node('init', '../outside').stderr, /topic name/);
    assert.ok(fs.existsSync(path.join(home, 'scopes', 'data', 'seen.json')));
    assert.equal(fs.existsSync(path.join(home, '.gitignore')), false);
    const share = node('share-account');
    assert.equal(share.status, 1);
    assert.match(share.stderr, /logged in first/);
  } finally { fs.rmSync(home, { recursive: true, force: true }); }
});

test('setup saves the folder outside the skill, asks on first use and ignores data in a Git repository', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-'));
  const env = { ...process.env, RESEARCH_SHOPS_CONFIG: path.join(root, 'config.json') };
  delete env.RESEARCH_SHOPS_HOME;
  const node = (...args) => spawnSync(process.execPath, [shops, ...args], { env, encoding: 'utf8' });
  try {
    assert.match(node('init', 'scopes').stderr, /ask the user where to keep/);
    const notes = path.join(root, 'vault', 'Shop research');
    fs.mkdirSync(path.join(root, 'vault', '.git'), { recursive: true });
    assert.equal(node('setup', '--dir', notes).status, 0);
    assert.match(fs.readFileSync(path.join(notes, '.gitignore'), 'utf8'), /^data\/$/m);
    assert.equal(JSON.parse(fs.readFileSync(path.join(root, 'config.json'), 'utf8')).dir, notes);
    fs.writeFileSync(path.join(notes, '.gitignore'), 'mine');
    assert.equal(node('init', 'scopes').status, 0);
    assert.equal(node('init', 'bikes').status, 0);
    const rules = fs.readFileSync(path.join(notes, '.gitignore'), 'utf8');
    assert.match(rules, /^mine\n/);
    assert.equal(rules.match(/^data\/$/gm).length, 1);
    assert.equal(spawnSync(process.execPath, [shops, 'setup', '--dir', 'relative'], { env, cwd: root, encoding: 'utf8' }).status, 0);
    assert.equal(JSON.parse(fs.readFileSync(path.join(root, 'config.json'), 'utf8')).dir, path.join(fs.realpathSync(root), 'relative'));
    assert.match(node('seen', 'scopes', 'IDabC1', '--verdict', 'reject').stderr, /key with its service/);
    assert.match(JSON.parse(node('setup').stdout).location, /ask the user/);
    assert.match(node('setup', '--country', 'Spain').stderr, /two letters/);
    assert.match(node('setup', '--lat', 'north').stderr, /must be numbers/);
    assert.equal(node('setup', '--country', 'es', '--city', 'Toledo', '--regions', 'Madrid, Toledo', '--lat=39.86', '--lon=-4.02').status, 0);
    assert.deepEqual(JSON.parse(node('setup', '--near-km', '80').stdout).location, { country: 'ES', city: 'Toledo', regions: ['Madrid', 'Toledo'], lat: 39.86, lon: -4.02, nearKm: 80 });
    fs.writeFileSync(path.join(root, 'config.json'), JSON.stringify({ dir: notes, alwaysCheck: { custojusto: {}, wallapop: { nearKm: 100 } } }));
    assert.equal(node('init', 'lamps').status, 0);
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(notes, 'lamps', 'brief.json'), 'utf8')).services, { custojusto: { queries: [] }, wallapop: { queries: [], nearKm: 100 } });
    assert.deepEqual(JSON.parse(node('run', 'lamps').stdout).notSearched, ['custojusto', 'wallapop']);
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
});

const CRITERIA = [{ id: 'price', label: 'Price', weight: 60 }, { id: 'quality', label: 'Quality', weight: 40 }];
const OFFER = { key: 'olx.pt:1', verdict: 'recommend', model: 'Acme 1, read on the plate', live: { at: '2026-12-17T10:00:00Z', status: 'ok', changes: [] }, comment: 'Good.', scores: { price: { score: 8, why: 'cheap', basis: 'offers' }, quality: { score: null, why: 'no close-up' } }, listing: { title: 'Scope', url: 'https://www.olx.pt/1', price: 100, currency: 'EUR', created: '2026-12-01' } };

test('unknown scores count as a risk in the total and ties go to the newest offer', async () => {
  const { total, rank, inCurrency } = await import(`file://${scripts}/report.mjs`);
  assert.deepEqual(total(OFFER.scores, CRITERIA), { score: 6.4, known: 60 });
  const newer = { ...OFFER, key: 'olx.pt:2', listing: { ...OFFER.listing, created: '2026-12-10' } };
  const out = { ...OFFER, key: 'olx.pt:3', verdict: 'reject', scores: { price: { score: 10, why: 'x' } } };
  assert.deepEqual(rank([out, OFFER, newer], CRITERIA).map(o => o.key), ['olx.pt:2', 'olx.pt:1', 'olx.pt:3']);
  assert.equal(inCurrency({ price: 100, currency: 'PLN' }, 'EUR', { PLN: 0.25 }), 25);
  assert.equal(inCurrency({ price: 100, currency: 'PLN' }, 'EUR', {}), null);
});

test('an offer needs photos, a comment and a reason for every score', async () => {
  const { problems } = await import(`file://${scripts}/report.mjs`);
  assert.deepEqual(problems(OFFER, CRITERIA, 1), []);
  const missing = problems({ ...OFFER, comment: ' ', scores: { price: { score: 12, why: 'x' } } }, CRITERIA, 0, true).join('\n');
  assert.deepEqual(problems(OFFER, CRITERIA, 0), []);
  assert.match(problems({ ...OFFER, model: undefined }, CRITERIA, 1)[0], /^model/);
  for (const word of ['comment', 'photos', 'scores.price', 'scores.quality']) assert.match(missing, new RegExp(word));
  assert.deepEqual(problems({ verdict: 'reject', comment: 'Toy', listing: OFFER.listing }, CRITERIA, 0), []);
});

test('the report escapes listing text in both files and links them', async () => {
  const { toHtml, toMarkdown, rank } = await import(`file://${scripts}/report.mjs`);
  const nasty = { ...OFFER, photos: [], listing: { ...OFFER.listing, title: '</script><script>alert(1)</script> | [x](http://evil) $&' } };
  const r = { topic: 'scopes', title: 'Scopes', generated: '2026-12-17', currency: 'EUR', criteria: CRITERIA, offers: rank([nasty], CRITERIA) };
  const html = toHtml(r), md = toMarkdown(r);
  assert.equal(html.includes('<script>alert'), false);
  const data = JSON.parse(html.match(/<script type="application\/json" id="data">(.*?)<\/script>/s)[1]);
  assert.equal(data.offers[0].listing.title, nasty.listing.title);
  assert.match(md, /\[Open the interactive report\]\(report\.html\)/);
  assert.equal(md.includes('| [x](http'), false);
});

test('judge saves nothing until every offer is complete, then report writes both files', () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-'));
  const env = { ...process.env, RESEARCH_SHOPS_HOME: home };
  const node = (...args) => spawnSync(process.execPath, [shops, ...args], { env, encoding: 'utf8' });
  const dir = path.join(home, 'scopes'), input = path.join(home, 'in.json');
  try {
    node('init', 'scopes');
    fs.writeFileSync(path.join(dir, 'brief.json'), JSON.stringify({ currency: 'EUR', criteria: CRITERIA }));
    fs.writeFileSync(input, JSON.stringify({ offers: [OFFER] }));
    fs.writeFileSync(input, JSON.stringify({ offers: [OFFER, { ...OFFER, key: 'olx.pt:2', comment: '' }] }));
    assert.match(node('judge', 'scopes', input).stderr, /Nothing saved[\s\S]*comment/);
    assert.equal(fs.existsSync(path.join(dir, 'offers.json')), false);
    fs.writeFileSync(input, JSON.stringify({ offers: [OFFER] }));
    assert.equal(node('judge', 'scopes', input).status, 0);
    assert.match(node('report', 'scopes').stderr, /photos: download/);
    const photos = path.join(dir, 'data', 'photos', 'olx.pt_1');
    fs.mkdirSync(photos, { recursive: true });
    fs.writeFileSync(path.join(photos, '01.jpg'), 'x');
    assert.equal(node('judge', 'scopes', input).status, 0);
    assert.equal(JSON.parse(node('seen', 'scopes').stdout)['olx.pt:1'].verdict, 'recommend');
    assert.match(node('report', 'scopes').stderr, /not verified/);
    const stored = JSON.parse(fs.readFileSync(path.join(dir, 'offers.json'), 'utf8'));
    stored.offers['olx.pt:1'].live = { at: new Date().toISOString(), status: 'ok', changes: [] };
    fs.writeFileSync(path.join(dir, 'offers.json'), JSON.stringify(stored));
    assert.equal(node('report', 'scopes').status, 0);
    const added = [...CRITERIA, { id: 'size', label: 'Size', weight: 10 }];
    fs.writeFileSync(path.join(dir, 'brief.json'), JSON.stringify({ currency: 'EUR', criteria: added }));
    assert.match(node('report', 'scopes').stderr, /scores\.size/);
    assert.match(fs.readFileSync(path.join(dir, 'report.html'), 'utf8'), /data\/photos\/olx\.pt_1\/01\.jpg/);
    assert.match(fs.readFileSync(path.join(dir, 'report.md'), 'utf8'), /6\.4\/10 Scope/);
  } finally { fs.rmSync(home, { recursive: true, force: true }); }
});

test('a page that fails to load is reported, not read as an empty result', async () => {
  const { loadInTab } = await import(`file://${scripts}/browser.mjs`);
  const load = goto => {
    const none = { count: async () => 0, isVisible: async () => false };
    const tab = { url: () => 'about:blank', title: async () => 'x', frames: () => [], locator: () => none, waitForTimeout: async () => {}, content: async () => '<p>hi</p>', goto };
    return loadInTab({ context: () => ({ pages: () => [tab] }) }, { url: 'https://shop.example/', host: 'shop.example', mode: { kind: 'page' } });
  };
  assert.equal((await load(async () => ({ status: () => 503 }))).status, 'http 503');
  assert.match((await load(async () => { throw new Error('net::ERR_TIMED_OUT'); })).status, /^error: net::ERR_TIMED_OUT/);
  assert.equal((await load(async () => ({ status: () => 200 }))).status, 'ok');
});

test('the research window refuses a browser the skill did not start', async () => {
  const server = require('node:http').createServer((_, res) => res.end(JSON.stringify({ webSocketDebuggerUrl: 'ws://other' })));
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const state = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-'));
  try {
    const child = require('node:child_process').spawn(process.execPath, ['--input-type=module', '-e', `const { ensureBrowser } = await import(${JSON.stringify(`file://${scripts}/browser.mjs`)}); await ensureBrowser().catch(e => console.log(e.message));`],
      { env: { ...process.env, RESEARCH_SHOPS_PORT: String(server.address().port), RESEARCH_SHOPS_STATE: state } });
    let out = '';
    child.stdout.on('data', d => { out += d; });
    await new Promise(r => child.on('close', r));
    assert.match(out, /did not start/);
  } finally { server.close(); fs.rmSync(state, { recursive: true, force: true }); }
});

test('Wallapop pages keep the edit date, views and the seller apart from the publication date', async () => {
  const { parseWallapopPage } = await load();
  const item = { id: 'x1', slug: 'scope-9', title: { original: 'Scope' }, modifiedDate: Date.UTC(2026, 10, 17), price: { cash: { amount: 190, currency: 'EUR' } }, views: 1253, favorites: 16,
    flags: { sold: false, reserved: true }, shipping: { isItemShippable: true, isShippingAllowedByUser: true }, images: [] };
  const page = i => `<script id="__NEXT_DATA__" type="application/json">${JSON.stringify({ props: { pageProps: { item: i, itemSeller: { registerDate: Date.UTC(2016, 1, 20), stats: { ratingAverage: 4.9, counters: { reviews: 149 } } } } } })}</script>`;
  const d = parseWallapopPage(page(item));
  assert.deepEqual([d.key, d.created, d.refreshed.slice(0, 10), d.views, d.favourites, d.active, d.reserved, d.shipping], ['wallapop:x1', null, '2026-11-17', 1253, 16, true, true, true]);
  assert.equal(d.seller.joined.slice(0, 10), '2016-02-20');
  assert.equal(parseWallapopPage(page({ ...item, flags: { sold: true } })).active, false);
});

test('verify finds what changed and the report waits for a new judgement', async () => {
  const { compare, unverified } = await import(`file://${scripts}/report.mjs`);
  const same = compare(OFFER.listing, { ...OFFER.listing, created: null, refreshed: '2026-12-16', views: 5, active: true });
  assert.deepEqual([same.changes, same.judgeAgain, same.listing.created, same.listing.views], [[], false, '2026-12-01', 5]);
  assert.equal(compare(OFFER.listing, { price: 120 }).judgeAgain, true);
  assert.equal(compare(OFFER.listing, { active: false }).judgeAgain, true);
  assert.deepEqual(compare(OFFER.listing, { created: '2026-11-01' }).changes, ['created: 2026-12-01 -> 2026-11-01']);
  const now = Date.parse('2026-12-17T12:00:00Z');
  assert.deepEqual(unverified([OFFER], now), []);
  assert.match(unverified([{ ...OFFER, live: undefined }], now)[0], /not verified/);
  assert.match(unverified([OFFER], now + 24 * 3600e3)[0], /not verified/);
  assert.match(unverified([{ ...OFFER, live: { ...OFFER.live, judgeAgain: true, changes: ['price: 100 -> 120'] } }], now)[0], /judge it again, price/);
});

test('location levels rank nearby offers first and halve distant pickup', async () => {
  const { placeOf, locationScore, problems } = await import(`file://${scripts}/report.mjs`);
  const places = [{ label: 'Porto area', regions: ['Porto'], cities: ['Guimarães'], score: 10, visit: true }, { label: 'Portugal', countries: ['PT'], score: 7 }, { label: 'Europe', countries: ['EUROPE'], score: 3 }, { label: 'Elsewhere', countries: ['*'], score: 1 }];
  const level = l => placeOf(l, places)?.level ?? null;
  assert.deepEqual([{ country: 'PT', region: 'Porto' }, { country: 'PT', city: 'Guimaraes' }, { country: 'PT', region: 'Lisboa' }, { country: 'DE' }, { country: 'US' }, {}].map(level), [1, 1, 2, 3, 4, null]);
  const score = l => locationScore(l, placeOf(l, places)).score;
  assert.equal(locationScore({ country: 'PT', shipping: true }, placeOf({ country: 'PT' }, places), true).score, 8);
  assert.deepEqual([score({ country: 'PT', region: 'Porto', shipping: false }), score({ country: 'PT', shipping: false }), score({ country: 'PT', shipping: null }), score({})], [10, 3.5, 7, null]);
  assert.deepEqual(problems(OFFER, [...CRITERIA, { id: 'location', label: 'Location', weight: 30 }], 1), []);
});

test('an Allegro gallery leaves out recommended offers and banners', async () => {
  const { allegroGallery } = await load();
  const img = 'https://a.allegroimg.com/';
  const html = [`${img}s720/11/ab/Scope`, `${img}s128/11/ab/Scope`, `${img}s512x512/22/cd`, `${img}s480/33/ef/Other-offer`, `${img}s512/44/aa`, `${img}original/55/bb`].map(u => `"${u}"`).join(' ');
  assert.deepEqual(allegroGallery(html), [`${img}original/11/ab`, `${img}original/22/cd`]);
});

test('pickup only, read in the description, survives the check of the live page', async () => {
  const { compare } = await import(`file://${scripts}/report.mjs`);
  const c = compare({ title: 'S', price: 5, shipping: false }, { title: 'S', price: 5, shipping: true, active: true });
  assert.deepEqual([c.changes, c.listing.shipping, c.judgeAgain], [[], false, false]);
});

test('OLX without its own delivery is unknown shipping, not pickup only', async () => {
  const { parseOlx } = await load();
  const ad = active => parseOlx({ data: [{ id: 1, title: 'S', url: 'https://www.olx.pt/x', delivery: { rock: { active } } }] }, 'olx.pt')[0].shipping;
  assert.deepEqual([ad(true), ad(false)], [true, null]);
});

test('a good deal that is the most expensive offer does not get a high price score', async () => {
  const { priceScore } = await import(`file://${scripts}/report.mjs`);
  const score = (deal, price) => priceScore({ score: deal, why: 'x' }, price, [50, 200, 125, null]).score;
  assert.deepEqual([score(9, 200), score(9, 50), score(6, 125)], [5.5, 9.5, 6]);
  assert.match(priceScore({ score: 9, why: 'half of new' }, 200, [50, 200]).why, /half of new \(deal 9, cost against the other offers here 2\)/);
  assert.equal(priceScore({ score: 9, why: 'x' }, 200, [200]).score, 9);
  assert.equal(priceScore({ score: null, why: 'x' }, 200, [50, 200]).score, null);
});

test('every score names its source and the report marks assumptions', async () => {
  const { problems, toMarkdown, rank } = await import(`file://${scripts}/report.mjs`);
  const withBasis = basis => ({ ...OFFER, photos: [], scores: { ...OFFER.scores, price: { score: 8, why: 'cheap', basis } } });
  assert.match(problems(withBasis(undefined), CRITERIA, 1)[0], /scores\.price\.basis/);
  assert.match(problems(withBasis('I think so'), CRITERIA, 1)[0], /basis/);
  assert.deepEqual(problems(withBasis('https://shop.example/1'), CRITERIA, 1), []);
  const md = o => toMarkdown({ topic: 't', title: 't', generated: 'x', currency: 'EUR', criteria: CRITERIA, offers: rank([o], CRITERIA) });
  assert.match(md(withBasis('assumption')), /cheap \*\*Not confirmed\.\*\*/);
  assert.match(md(withBasis('https://shop.example/1')), /\[source\]\(<https:\/\/shop\.example\/1>\)/);
});

test('CustoJusto: renewal date is not the publication date, wanted ads are left out', async () => {
  const { parseCustoJusto, parseCustoJustoPage } = await load();
  const page = props => `<script id="__NEXT_DATA__" type="application/json">${JSON.stringify({ props: { pageProps: props } })}</script>`;
  const ad = { listID: '7', title: 'Microscópio', body: 'Bom', type: 'sell', price: 0, listTime: '2026-12-01T00:00:00Z', url: '/porto/x/microscopio-7', imageFullURL: 'https://img.example/1.jpg', locationNames: { district: 'Porto', county: 'Maia' } };
  const items = parseCustoJusto(page({ listItems: [ad, { ...ad, listID: '8', type: 'buy' }] }));
  assert.equal(items.length, 1);
  assert.deepEqual([items[0].key, items[0].url, items[0].price, items[0].created, items[0].refreshed, items[0].city, items[0].region, items[0].country],
    ['custojusto:7', 'https://www.custojusto.pt/porto/x/microscopio-7', null, null, '2026-12-01T00:00:00Z', 'Maia', 'Porto', 'PT']);
  const one = parseCustoJustoPage(page({ adData: { ...ad, price: 20, extraImages: [{ yams_oid: 'https://img.example/{rule}/1.jpg' }], adResources: { regionName: 'Porto', areaName: 'Maia' } }, userData: { firstApprovedAd: '2016-01-01' } }));
  assert.deepEqual([one.price, one.created, one.city, one.photos[0].url], [20, null, 'Maia', 'https://img.example/play/1.jpg']);
  assert.equal(parseCustoJustoPage('<html></html>'), null);
});

test('Vinted: seller price without the protection fee, and no invented country or date', async () => {
  const { parseVinted, parseVintedPage } = await load();
  const [v] = parseVinted('<img src="https://images1.vinted.net/t/a/310x430/1.webp?s=1&amp;b=2" alt="Microscópio, azul, marca: Acme, estado: Muito bom, 1 250.00 €, 1 313.20 €" data-testid="product-item-id-5--image--img"/><a href="/items/5-microscopio?referrer=catalog"></a>');
  assert.deepEqual([v.key, v.title, v.price, v.condition, v.url, v.country, v.created, v.photos[0].url],
    ['vinted.pt:5', 'Microscópio, azul', 1250, 'Muito bom', 'https://www.vinted.pt/items/5-microscopio', null, null, 'https://images1.vinted.net/t/a/310x430/1.webp?s=1&b=2']);
  const ld = { '@type': 'Product', name: 'Microscópio', description: 'Bom', offers: { url: 'https://www.vinted.pt/items/5-microscopio', price: 20, priceCurrency: 'EUR', availability: 'InStock' } };
  const d = parseVintedPage(`<script type="application/ld+json">${JSON.stringify(ld)}</script><img src="https://images1.vinted.net/t/a/f800/1.webp?s=1" data-testid="item-photo-1--img"><img role="img" src="https://images1.vinted.net/t/b/f800/2.webp?s=1">`);
  assert.deepEqual([d.key, d.price, d.active, d.photos.length], ['vinted.pt:5', 20, true, 1]);
  assert.equal(parseVintedPage('<html></html>'), null);
});

test('KuantoKusta and Amazon pages give a new item with price, availability and photos', async () => {
  const { parseKuantoKusta, parseKuantoKustaPage, parseAmazonPage, SERVICES, decode } = await load();
  const page = props => `<script id="__NEXT_DATA__" type="application/json">${JSON.stringify({ props: { pageProps: props } })}</script>`;
  const p = { id: 5, name: 'Microscópio', url: '/p/5/microscopio', priceMin: 79.5, totalOffers: 2, images: ['https://img.example/1.jpg'] };
  const [i] = parseKuantoKusta(page({ basePage: { data: [p, { id: 6, name: 'Sold out', url: '/p/6/x', totalOffers: 0 }] } }));
  assert.deepEqual([i.key, i.price, i.condition, i.offers, i.url], ['kuantokusta:5', 79.5, 'new', 2, 'https://www.kuantokusta.pt/p/5/microscopio']);
  const d = parseKuantoKustaPage(page({ basePage: { product: { ...p, tags: { inStock: true }, offers: [{ storeName: 'Loja', price: 79.5, shipping: { minimumPrice: 4 } }, { storeName: 'Amazon Spain', productName: 'Scope - B000000001', price: 70, shipping: { minimumPrice: 0 } }] } }, features: { description: '<p>Bom c&eacute;u</p>' } }));
  assert.deepEqual([d.active, d.shops, d.description], [true, ['Loja: 79.5 EUR, delivery 4', 'Amazon Spain: 70 EUR, delivery 0, open https://www.amazon.es/dp/B000000001'], 'Bom céu']);
  const amazon = extra => `<input type="hidden" id="ASIN" name="ASIN" value="B000000001"><span id="productTitle"> Scope </span><div id="corePriceDisplay_desktop_feature_div"><span class="a-offscreen">230,50 €</span></div>"hiRes":"https://m.example/1.jpg"${extra}`;
  const a = parseAmazonPage(amazon(''), 'amazon.es');
  assert.deepEqual([a.key, a.title, a.price, a.active, a.country, a.photos.length], ['amazon.es:B000000001', 'Scope', 230.5, true, 'ES', 1]);
  assert.equal(parseAmazonPage(amazon('<div id="outOfStock">'), 'amazon.es').active, false);
  // No price of its own: the cheapest other seller counts, and no seller means it cannot be bought.
  const bare = '<input id="ASIN" value="B000000001"><span id="productTitle">Scope</span>';
  const seller = (price, delivery, name) => `<div id="aod-offer"><span class="apex-pricetopay-accessibility-label"> ${price}\u00a0€ </span><span data-csa-c-delivery-price="${delivery}"></span><div id="aod-offer-soldBy"><a href="/x">${name} </a></div></div>`;
  const b = parseAmazonPage(bare, 'amazon.es', seller('140,00', 'GRATIS', 'Dear') + seller('127,01', 'por 11€', 'Shop'));
  assert.deepEqual([b.price, b.delivery, b.soldBy, b.active], [127.01, 11, 'Shop', true]);
  assert.deepEqual([parseAmazonPage(bare, 'amazon.es', '<div id="aod-offer-list"></div>').active, parseAmazonPage(bare, 'amazon.es').price], [false, null]);
  assert.equal(decode('a&ccedil;&atilde;o'), 'ação');
  assert.ok(SERVICES.kuantokusta.shop && SERVICES['amazon.es'].shop && !SERVICES['olx.pt'].shop);
});

test('a saved location is enough to score places, inside and outside Europe', async () => {
  const { defaultPlaces, placeOf } = await import(`file://${scripts}/report.mjs`);
  const level = (places, l) => { const p = placeOf(l, places); return [p.label, p.visit]; };
  const es = defaultPlaces({ country: 'ES', city: 'Toledo', regions: ['Madrid'] });
  assert.deepEqual([{ country: 'ES', city: 'Toledo' }, { country: 'ES', region: 'Madrid' }, { country: 'ES', region: 'Sevilla' }, { country: 'PT' }, { country: 'US' }].map(l => level(es, l)),
    [['Toledo area', true], ['Toledo area', true], ['ES', false], ['Europe', false], ['Elsewhere', false]]);
  assert.deepEqual(defaultPlaces({ country: 'US' }).map(p => p.label), ['US', 'Elsewhere']);
  assert.deepEqual(defaultPlaces(), []);
});

test('every country and hobby file is linked from services.md', () => {
  const refs = path.join(scripts, '..', 'references'), text = fs.readFileSync(path.join(refs, 'services.md'), 'utf8');
  for (const dir of ['countries', 'hobbies']) for (const file of fs.readdirSync(path.join(refs, dir))) assert.ok(text.includes(`(${dir}/${file})`), `${dir}/${file}`);
});

test('judging again after a price change takes the live price, unless a newer search knows better', () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-')), dir = path.join(home, 'scopes');
  const env = { ...process.env, RESEARCH_SHOPS_HOME: home };
  const write = (name, v) => { fs.mkdirSync(path.dirname(path.join(dir, name)), { recursive: true }); fs.writeFileSync(path.join(dir, name), JSON.stringify(v)); };
  const key = 'olx.pt:1', found = price => ({ candidates: [{ key, service: 'olx.pt', title: 'Scope', url: 'https://www.olx.pt/x', price, currency: 'EUR', photos: [] }] });
  const price = () => JSON.parse(fs.readFileSync(path.join(dir, 'offers.json'), 'utf8')).offers[key].listing.price;
  const judge = () => {
    write('offers.json', { offers: { [key]: { verdict: 'reject', comment: 'Old', listing: { price: 100 }, live: { at: '2026-12-02T10:00:00.000Z', status: 'ok', changes: ['price: 100 -> 80'], judgeAgain: true, now: { price: 80 } } } } });
    const r = spawnSync(process.execPath, [shops, 'judge', 'scopes', path.join(dir, 'in.json')], { env, encoding: 'utf8' });
    assert.equal(r.status, 0, r.stderr);
  };
  try {
    write('brief.json', { criteria: [{ id: 'price', label: 'Price', weight: 1 }] });
    write('in.json', { offers: [{ key, verdict: 'reject', comment: 'Still too expensive' }] });
    write('data/runs/2026-12-01T10-00-00-000Z.json', found(100));
    judge();
    assert.equal(price(), 80);
    write('data/runs/2026-12-03T10-00-00-000Z.json', found(70));
    judge();
    assert.equal(price(), 70);
  } finally { fs.rmSync(home, { recursive: true, force: true }); }
});

test('only identified, good and reachable offers get into the report, best first', async () => {
  const { leftOut, placeOf, locationScore, problems } = await import(`file://${scripts}/report.mjs`);
  const places = [{ label: 'Toledo area', cities: ['Toledo'], score: 10, visit: true }, { label: 'Sevilla, family', cities: ['Sevilla'], score: 7, pickup: 6 }, { label: 'Spain', countries: ['ES'], score: 7 }];
  const at = (city, shipping) => { const listing = { ...OFFER.listing, country: 'ES', city, shipping }; return { ...OFFER, listing, place: placeOf(listing, places) }; };
  assert.deepEqual([at('Toledo', false), at('Sevilla', false), at('Vigo', false), at('Vigo', null), at('Vigo', true)].map(o => leftOut(o)), [null, null, 'pickup only, too far', null, null]);
  assert.deepEqual([false, true].map(s => locationScore(at('Sevilla', s).listing, at('Sevilla', s).place).score), [6, 7]);
  assert.match(leftOut({ ...OFFER, model: null }), /not identified/);
  assert.match(leftOut({ ...OFFER, compares: true }), /comparison/);
  assert.match(leftOut({ ...OFFER, shop: true, live: { status: 'captcha' } }), /could not be checked/);
  const quality = (score, basis) => ({ ...OFFER, scores: { ...OFFER.scores, quality: { score, why: 'x', basis } } });
  assert.equal(leftOut(quality(4, 'photo')), 'low quality');
  assert.match(problems(quality(7, 'assumption'), CRITERIA, 1, true)[0], /look up reviews/);
  assert.deepEqual([problems(quality(7, 'assumption'), CRITERIA, 1), problems(quality(7, 'https://forum.example/1'), CRITERIA, 1, true)], [[], []]);
});

test('the shortlist is limited, keeps the rest in the data and deletes their photos', () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-')), dir = path.join(home, 'scopes'), input = path.join(home, 'in.json');
  const env = { ...process.env, RESEARCH_SHOPS_HOME: home };
  const node = (...args) => spawnSync(process.execPath, [shops, ...args], { env, encoding: 'utf8' });
  const judge = offers => { fs.writeFileSync(input, JSON.stringify({ offers })); return node('judge', 'scopes', input); };
  const offer = (n, score) => ({ ...OFFER, live: undefined, key: `olx.pt:${n}`, listing: { ...OFFER.listing, title: `Scope ${n}` }, scores: { ...OFFER.scores, price: { score, why: 'x', basis: 'offers' } } });
  try {
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, 'brief.json'), JSON.stringify({ currency: 'EUR', top: 2, criteria: CRITERIA }));
    for (const n of [1, 2, 3]) { const p = path.join(dir, 'data', 'photos', `olx.pt_${n}`); fs.mkdirSync(p, { recursive: true }); fs.writeFileSync(path.join(p, '01.jpg'), 'x'); }
    assert.equal(judge([offer(1, 5), offer(2, 9), offer(3, 7)]).status, 0);
    const list = JSON.parse(node('shortlist', 'scopes').stdout);
    assert.deepEqual([list.best.map(o => o.key), list.leftOut.map(o => [o.key, o.why])], [['olx.pt:2', 'olx.pt:3'], [['olx.pt:1', 'below the best 2']]]);
    assert.deepEqual(JSON.parse(node('photos', 'scopes').stdout).removed, ['olx.pt_1']);
    assert.deepEqual(fs.readdirSync(path.join(dir, 'data', 'photos')), ['olx.pt_2', 'olx.pt_3']);
    // A second pass sends only what it adds. The page check stays.
    const file = path.join(dir, 'offers.json'), all = JSON.parse(fs.readFileSync(file, 'utf8'));
    for (const k of ['olx.pt:2', 'olx.pt:3']) all.offers[k].live = { at: new Date().toISOString(), status: 'ok', changes: [] };
    fs.writeFileSync(file, JSON.stringify(all));
    assert.equal(judge([{ key: 'olx.pt:2', scores: { quality: { score: 8, why: 'owners agree', basis: 'https://forum.example/1' } } }]).status, 0);
    assert.equal(node('report', 'scopes').status, 0);
    const html = fs.readFileSync(path.join(dir, 'report.html'), 'utf8'), data = JSON.parse(html.match(/<script type="application\/json" id="data">(.*?)<\/script>/s)[1]);
    assert.deepEqual([data.offers.map(o => [o.key, o.scores.price.score, o.scores.quality.score]), data.leftOut.map(o => o.title)], [[['olx.pt:2', 9, 8], ['olx.pt:3', 7, null]], ['Scope 1']]);
    assert.match(judge([{ ...offer(4, 9), key: 'kuantokusta:4' }]).stderr, /only a lead/);
  } finally { fs.rmSync(home, { recursive: true, force: true }); }
});

test('an unknown shop gives price and stock from its product data', async () => {
  const { parseProduct } = await load();
  const page = (offers, wrap = x => x) => `<script type="application/ld+json">${JSON.stringify(wrap({ '@type': 'Product', name: 'Scope', offers }))}</script>`;
  assert.deepEqual(parseProduct(page({ price: '129.90', priceCurrency: 'EUR', availability: 'https://schema.org/InStock' })), { name: 'Scope', price: 129.9, currency: 'EUR', active: true, stock: 'InStock' });
  assert.equal(parseProduct(page([{ price: 5, availability: 'http://schema.org/OutOfStock' }], p => ({ '@graph': [{ '@type': 'WebPage' }, p] }))).active, false);
  // Some shops keep the price of an item they no longer sell, so missing stock data is not "in stock".
  assert.equal(parseProduct(page({ price: 5 })).active, null);
  assert.equal(parseProduct('<html></html>'), null);
});

test('judge names replaced scores and offers whose difference a new pass evened out', () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-')), dir = path.join(home, 'scopes'), input = path.join(home, 'in.json');
  const env = { ...process.env, RESEARCH_SHOPS_HOME: home };
  const judge = offers => { fs.writeFileSync(input, JSON.stringify({ offers })); const r = spawnSync(process.execPath, [shops, 'judge', 'scopes', input], { env, encoding: 'utf8' }); assert.equal(r.status, 0, r.stderr); return JSON.parse(r.stdout); };
  const quality = (key, score) => ({ key, scores: { quality: { score, why: 'maker review', basis: 'https://forum.example/1' } } });
  try {
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, 'brief.json'), JSON.stringify({ currency: 'EUR', criteria: CRITERIA }));
    const first = judge([1, 2, 3].map(n => ({ ...OFFER, key: `olx.pt:${n}`, scores: { ...OFFER.scores, quality: { score: [7, 6.5, 5][n - 1], why: 'specification', basis: 'listing' } } })));
    assert.equal(first.replaced, undefined);
    const second = judge([quality('olx.pt:1', 6), quality('olx.pt:2', 6), quality('olx.pt:3', 5)]);
    assert.deepEqual(second.replaced, [{ key: 'olx.pt:1', criterion: 'quality', was: 7, now: 6 }, { key: 'olx.pt:2', criterion: 'quality', was: 6.5, now: 6 }]);
    assert.deepEqual(second.evened, ['quality: olx.pt:1 7, olx.pt:2 6.5 -> all 6']);
    assert.match(second.check, /specifications/);
    // A pass that moves one offer onto another's score, sent or left alone, is a tie too.
    const third = judge([quality('olx.pt:1', 5)]);
    assert.deepEqual(third.evened, ['quality: olx.pt:1 6, olx.pt:3 5 -> all 5']);
    assert.deepEqual(judge([quality('olx.pt:2', 5), quality('olx.pt:3', 5)]).evened, ['quality: olx.pt:1 5, olx.pt:2 6, olx.pt:3 5 -> all 5']);
    assert.equal(judge([quality('olx.pt:1', 5)]).evened, undefined);
  } finally { fs.rmSync(home, { recursive: true, force: true }); }
});

test('details lists a page\'s links, absolute and once each, for agents without a search tool', async () => {
  const { pageLinks, parsePage } = await load();
  const html = '<a href="/topic/1#post-2">First <b>thread</b></a><a href="/topic/1">First thread</a><a href="mailto:x@y.z">mail</a><a href="javascript:void(0)">js</a><a href="https://other.example/p?q=1">Other</a>';
  assert.deepEqual(pageLinks(html, 'https://forum.example/search?q=x'), [{ href: 'https://forum.example/topic/1', text: 'First thread' }, { href: 'https://other.example/p?q=1', text: 'Other' }]);
  assert.equal(parsePage(html, 'https://forum.example/').links.length, 2);
  // A data-href before the real href is not the link.
  assert.deepEqual(pageLinks('<a data-href="/wrong" href="/thread/7">Thread</a>', 'https://forum.example/'), [{ href: 'https://forum.example/thread/7', text: 'Thread' }]);
});

test('the report shows what is in the box, what to add with the total, staged messages and the deadline', async () => {
  const { toMarkdown, rank, problems } = await import(`file://${scripts}/report.mjs`);
  const offer = { ...OFFER, converted: 100, included: ['Two eyepieces'], addOns: [{ item: 'Barlow lens', price: 40 }, { item: 'Phone adapter', price: null }],
    messages: [{ step: 'availability', language: 'EN', text: 'Is it still available?' }, { step: 'offer', language: 'EN', text: 'Would you take 90?' }] };
  const md = toMarkdown({ topic: 't', title: 't', generated: 'x', currency: 'EUR', neededBy: '2026-12-24', criteria: CRITERIA, offers: rank([offer], CRITERIA) });
  assert.match(md, /Needed by 2026-12-24/);
  assert.match(md, /In the box: Two eyepieces/);
  assert.match(md, /To add: Barlow lens \(40 EUR\); Phone adapter \(price unknown\)\. Total with these: 140 EUR, not counting unknown prices\./);
  assert.match(md, /Message 1, Is it still available\?[\s\S]*> Is it still available\?[\s\S]*Message 3, Price offer, only after the answers/);
  assert.match(toMarkdown({ topic: 't', title: 't', generated: 'x', currency: 'EUR', criteria: CRITERIA, offers: rank([{ ...OFFER, message: { language: 'PT', text: 'Olá' } }], CRITERIA) }), /Message 2, Questions about it \(PT\)/);
  const bad = problems({ ...OFFER, messages: [{ step: 'haggle', text: 'x' }], addOns: [{ item: '', price: 'cheap' }], included: 'box' }, CRITERIA, 1).join('\n');
  for (const word of ['messages', 'addOns', 'included']) assert.match(bad, new RegExp(word));
});

test('checklist and gallery write their pages and never overwrite an edited checklist', async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-')), dir = path.join(home, 'scopes');
  const env = { ...process.env, RESEARCH_SHOPS_HOME: home };
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64');
  const server = require('node:http').createServer((req, res) => {
    if (req.url === '/a.png') return res.writeHead(200, { 'content-type': 'image/png' }).end(png);
    // A big picture sent without a size, so only counting the bytes can stop it.
    if (req.url === '/huge.png') { res.writeHead(200, { 'content-type': 'image/png' }); for (let i = 0; i < 17; i++) res.write(Buffer.alloc(1e6)); return res.end(); }
    return res.writeHead(404).end();
  });
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  const node = (...args) => new Promise(resolve => { const c = require('node:child_process').spawn(process.execPath, [shops, ...args], { env }); let out = '', err = ''; c.stdout.on('data', d => { out += d; }); c.stderr.on('data', d => { err += d; }); c.on('close', status => resolve({ status, out, err })); });
  try {
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, 'brief.json'), JSON.stringify({ currency: 'EUR', criteria: CRITERIA }));
    const pln = { ...OFFER.listing, price: 400, currency: 'PLN' }, addOns = [{ item: 'Barlow', price: 40, why: 'for planets' }];
    fs.writeFileSync(path.join(dir, 'offers.json'), JSON.stringify({ offers: { 'olx.pt:1': { ...OFFER, unknowns: ['Lens clean?'], included: ['Case'], addOns },
      'olx.pl:2': { ...OFFER, listing: pln, addOns }, 'olx.pl:3': { ...OFFER, listing: { ...pln, currency: 'CZK' }, addOns: [...addOns, { item: 'Adapter', price: null }] } } }));
    const first = JSON.parse((await node('checklist', 'scopes', 'olx.pt:1')).out);
    const text = fs.readFileSync(first.file, 'utf8');
    for (const part of ['# Before you buy: Scope', 'about 140 EUR', '- [ ] Lens clean?', '- [ ] Case', '- Barlow: about 40 EUR (for planets)']) assert.ok(text.includes(part), part);
    fs.writeFileSync(first.file, 'edited');
    assert.equal(JSON.parse((await node('checklist', 'scopes', 'olx.pt:1')).out).created, false);
    assert.equal(fs.readFileSync(first.file, 'utf8'), 'edited');
    assert.match((await node('checklist', 'scopes', 'olx.pt:9')).err, /not in offers\.json/);
    // Add-ons are in the report currency, so the listing price is converted first, or the total stays unknown.
    fs.writeFileSync(path.join(dir, 'brief.json'), JSON.stringify({ currency: 'EUR', rates: { PLN: 0.25 }, criteria: CRITERIA }));
    assert.match(fs.readFileSync(JSON.parse((await node('checklist', 'scopes', 'olx.pl:2')).out).file, 'utf8'), /Total with the extras you need: about 140 EUR/);
    assert.match(fs.readFileSync(JSON.parse((await node('checklist', 'scopes', 'olx.pl:3')).out).file, 'utf8'), /unknown: no rate from CZK to EUR/);
    fs.mkdirSync(path.join(dir, 'data', 'mine'), { recursive: true });
    fs.writeFileSync(path.join(dir, 'data', 'mine', 'Moon #1.png'), png);
    fs.writeFileSync(path.join(dir, 'data', 'mine', 'map.svg'), '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>');
    fs.mkdirSync(path.join(home, 'other', 'data', 'photos'), { recursive: true });
    fs.writeFileSync(path.join(home, 'other', 'data', 'photos', 'private.jpg'), png);
    const manifest = path.join(home, 'gallery.json');
    fs.writeFileSync(manifest, JSON.stringify({ title: 'Scopes <script>', columns: ['60 mm', '150 mm'], sections: [{ title: 'Moon', rows: [{ label: 'Low, 20-50x',
      cells: [[{ image: `${base}/a.png`, caption: 'Tasco & co', setting: '40x', kind: 'Phone, single shot', source: 'javascript:alert(1)' }], [{ image: `${base}/gone.png`, caption: 'Heritage', source: 'https://example.com/p' }]] },
      { label: 'Other', cells: [[{ image: '../other/data/photos/private.jpg', caption: 'Another research' }, { image: 'data/mine/Moon #1.png', caption: 'Mine' }, { image: 'data/mine/map.svg', caption: 'Vector' }], [{ image: `${base}/huge.png`, caption: 'Too big' }]] }] }], file: 'offers.json' }));
    const g = JSON.parse((await node('gallery', 'scopes', manifest)).out);
    assert.deepEqual([g.pictures, g.failed.map(f => f.reason)], [2, ['http 404', 'outside the topic folder', 'not a raster image', 'too large']]);
    assert.equal(path.basename(g.html), 'gallery.html');
    assert.ok(fs.readFileSync(path.join(dir, 'offers.json'), 'utf8').startsWith('{'), 'a manifest cannot choose the output file');
    const html = fs.readFileSync(g.html, 'utf8');
    assert.ok(!html.includes('<script'), 'text is escaped and the page has no scripts');
    assert.match(html, /<img src="data\/gallery\/[0-9a-f]{16}\.png"/);
    assert.ok(!html.includes('javascript:'), 'only http links');
    assert.ok(html.includes('src="data/mine/Moon%20%231.png"') && !html.includes('map.svg'), 'local names are encoded and SVGs are left out');
    assert.match(html, /No picture[\s\S]*Heritage[\s\S]*href="https:\/\/example\.com\/p"/);
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test('every item-type file is linked from the interview guide', () => {
  const refs = path.join(scripts, '..', 'references'), text = fs.readFileSync(path.join(refs, 'interview.md'), 'utf8');
  for (const file of fs.readdirSync(path.join(refs, 'items'))) assert.ok(text.includes(`(items/${file})`), file);
});

test('a playwright-cli that needs "cli" before each command is called that way', { skip: process.platform === 'win32' }, () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'research-shops-')), bin = path.join(root, 'bin'), log = path.join(root, 'log');
  fs.mkdirSync(bin);
  // Stands in for playwright-cli. Like Omarchy's wrapper it refuses a command without "cli" in front; "boom" always fails.
  fs.writeFileSync(path.join(bin, 'playwright-cli'), `#!${process.execPath}
const a = process.argv.slice(2); require('node:fs').appendFileSync(${JSON.stringify(log)}, a.join(' ') + '\\n');
if (a[0] === 'cli') process.stdout.write('done ' + a.slice(1).join(' '));
else { process.stderr.write(a[0] === 'boom' ? 'error: boom' : "error: unknown command '" + a[0] + "'"); process.exitCode = 1; }
`, { mode: 0o755 });
  const calls = (...args) => {
    const code = `const { cli } = await import(${JSON.stringify(`file://${scripts}/browser.mjs`)}); console.log(JSON.stringify([${args.map(a => `cli(${JSON.stringify(a)})`).join(', ')}]));`;
    return JSON.parse(spawnSync(process.execPath, ['--input-type=module', '-e', code], { encoding: 'utf8', env: { ...process.env, RESEARCH_SHOPS_STATE: root, PATH: `${bin}${path.delimiter}${process.env.PATH}` } }).stdout);
  };
  try {
    fs.rmSync(log, { force: true });
    assert.deepEqual(calls(['list'], ['attach', '--cdp=x']), [{ ok: true, out: 'done list', err: '' }, { ok: true, out: 'done attach --cdp=x', err: '' }]);
    assert.deepEqual(fs.readFileSync(log, 'utf8').trim().split('\n'), ['list', 'cli list', 'cli attach --cdp=x']);
    // A failure for another reason is not read as the wrapper.
    fs.rmSync(log, { force: true });
    assert.deepEqual(calls(['boom']), [{ ok: false, out: '', err: 'error: boom' }]);
    assert.equal(fs.readFileSync(log, 'utf8').trim(), 'boom');
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
});
