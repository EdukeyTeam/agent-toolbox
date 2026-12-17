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
    fs.writeFileSync(brief, JSON.stringify({ services: { 'olx.pt': { queries: ['scope'] }, 'olx.pl': { queries: ['scope'] } } }));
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
    assert.equal(run(1).exit, 0);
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
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
});

const CRITERIA = [{ id: 'price', label: 'Price', weight: 60 }, { id: 'quality', label: 'Quality', weight: 40 }];
const OFFER = { key: 'olx.pt:1', verdict: 'recommend', checked: '2026-12-17', comment: 'Good.', scores: { price: { score: 8, why: 'cheap' }, quality: { score: null, why: 'no close-up' } }, listing: { title: 'Scope', url: 'https://www.olx.pt/1', price: 100, currency: 'EUR', created: '2026-12-01' } };

test('unknown scores are left out of the total and ties go to the newest offer', async () => {
  const { total, rank, inCurrency } = await import(`file://${scripts}/report.mjs`);
  assert.deepEqual(total(OFFER.scores, CRITERIA), { score: 8, known: 60 });
  const newer = { ...OFFER, key: 'olx.pt:2', listing: { ...OFFER.listing, created: '2026-12-10' } };
  const out = { ...OFFER, key: 'olx.pt:3', verdict: 'reject', scores: { price: { score: 10, why: 'x' } } };
  assert.deepEqual(rank([out, OFFER, newer], CRITERIA).map(o => o.key), ['olx.pt:2', 'olx.pt:1', 'olx.pt:3']);
  assert.equal(inCurrency({ price: 100, currency: 'PLN' }, 'EUR', { PLN: 0.25 }), 25);
  assert.equal(inCurrency({ price: 100, currency: 'PLN' }, 'EUR', {}), null);
});

test('an offer needs a live check, photos, a comment and a reason for every score', async () => {
  const { problems } = await import(`file://${scripts}/report.mjs`);
  assert.deepEqual(problems(OFFER, CRITERIA, 1), []);
  const missing = problems({ ...OFFER, checked: undefined, comment: ' ', scores: { price: { score: 12, why: 'x' } } }, CRITERIA, 0).join('\n');
  for (const word of ['checked', 'comment', 'photos', 'scores.price', 'scores.quality']) assert.match(missing, new RegExp(word));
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
    assert.match(node('judge', 'scopes', input).stderr, /Nothing saved[\s\S]*photos/);
    assert.equal(fs.existsSync(path.join(dir, 'offers.json')), false);
    const photos = path.join(dir, 'data', 'photos', 'olx.pt_1');
    fs.mkdirSync(photos, { recursive: true });
    fs.writeFileSync(path.join(photos, '01.jpg'), 'x');
    assert.equal(node('judge', 'scopes', input).status, 0);
    assert.equal(JSON.parse(node('seen', 'scopes').stdout)['olx.pt:1'].verdict, 'recommend');
    assert.equal(node('report', 'scopes').status, 0);
    assert.match(fs.readFileSync(path.join(dir, 'report.html'), 'utf8'), /data\/photos\/olx\.pt_1\/01\.jpg/);
    assert.match(fs.readFileSync(path.join(dir, 'report.md'), 'utf8'), /8\/10 Scope/);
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
