const { spawnSync } = require('node:child_process');
const path = require('node:path');
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');

test('offline dashboard inline JavaScript compiles, including Unicode escaping', () => {
  const source = dashboardSource();
  const scripts = [...source.matchAll(/<script>([\s\S]*?)<\/script>/g)];
  assert.equal(scripts.length, 1);
  assert.doesNotThrow(() => new vm.Script(scripts[0][1]));
});

function dashboardSource() {
  return fs.readFileSync(path.resolve(__dirname, '../skills/agent-usage-analytics/assets/dashboard.html'), 'utf8');
}

// Loads the pure context-grid helpers from the dashboard without a DOM.
function gridHelpers() {
  const source = dashboardSource();
  const piece = (start, end) => {
    const from = source.indexOf(start);
    const to = source.indexOf(end, from + start.length);
    assert.ok(from >= 0 && to > from, `dashboard section not found: ${start}`);
    return source.slice(from, to);
  };
  const code = [
    "var scope = {}; var dayFormat = new Intl.DateTimeFormat('en-CA', { timeZone: 'UTC', year: 'numeric', month: '2-digit', day: '2-digit' });",
    piece('  function isNum(v)', '\n  function rows(v)'),
    piece('  function text(v)', '\n  function trunc(s, n)'),
    piece('  function plural(n, one, many)', '\n  function hasTitle(t)'),
    piece('  var NF = ', '\n  function fmtCompact(v)'),
    piece('  function fmtPct(v)', '\n  function fmtDelta(v)'),
    piece('  function dayKey(ts)', '\n  var requests = '),
    piece('  var CATEGORY_NAMES = {', '\n  var BASIS = {'),
    piece('  var GRID_COLS = 20', '\n  function contextGrid('),
    piece('  var METRIC_FIELDS', '\n  function reqCount('),
    piece('  // Sum of already-aggregated rows', '\n\n  function niceMax('),
    piece('  // Calendar arithmetic', '\n  function buildFilters('),
  ].join('\n') + '\nthis.api = { gridSegments: gridSegments, allocateSquares: allocateSquares, gridScope: gridScope, GRID_CELLS: GRID_CELLS, GRID_GROUPS: GRID_GROUPS, totalRow: totalRow, datePresets: datePresets, gridGroup: gridGroup, effectiveRange: effectiveRange, dateFilter: dateFilter, residualDesc: residualDesc, plural: plural, setScope: function (v) { scope = v; } };';
  const sandbox = {};
  vm.runInNewContext(code, sandbox);
  return sandbox.api;
}

function category(name, tokens, quality) {
  return { name, estimated_tokens: tokens, quality: quality || 'estimated' };
}

test('context grid: squares sum to the window and keep measured free space and residual', () => {
  const { gridSegments, allocateSquares, GRID_CELLS } = gridHelpers();
  const cats = [category('system_prompt', 9000), category('tool_results', 40000), category('tool_arguments', 5000),
    category('harness_reminders', 1000), category('subagent_reports', 50)];
  const segs = gridSegments({ autocompact_buffer_tokens: 33000 }, 100000, 200000, cats, 55050);
  const total = allocateSquares(segs, GRID_CELLS);
  assert.equal(total, 200000);
  assert.equal(segs.reduce((a, s) => a + s.squares, 0), GRID_CELLS);
  const byKey = Object.fromEntries(segs.map((s) => [s.key, s]));
  assert.deepEqual(Array.from(segs, (s) => s.key), ['system', 'toolio', 'subagent', 'reminders', 'residual', 'buffer', 'free']);
  assert.equal(byKey.toolio.tokens, 45000, 'tool calls and results share one legend row');
  assert.equal(byKey.residual.tokens, 100000 - 55050);
  assert.equal(byKey.free.tokens, 200000 - 100000 - 33000);
  assert.equal(byKey.buffer.squares, 33);
  assert.equal(byKey.subagent.squares, 0, 'tiny categories are not inflated');
  assert.equal(byKey.system.basis, 'Estimated');
  assert.equal(byKey.free.basis, 'Window minus measured and buffer');
  assert.equal(byKey.free.name, 'Free before autocompact', 'differs from the raw free-space card, so it is named apart');
});

test('context grid: measured use without category estimates is drawn as occupied', () => {
  const { gridSegments, allocateSquares, GRID_CELLS } = gridHelpers();
  const segs = gridSegments({}, 80000, 200000, [], undefined);
  allocateSquares(segs, GRID_CELLS);
  const byKey = Object.fromEntries(segs.map((s) => [s.key, s]));
  assert.equal(byKey.residual.squares, 80);
  assert.equal(byKey.residual.basis, 'Measured');
  assert.equal(byKey.free.squares, 120);
  assert.equal(byKey.free.name, 'Free space');
});

test('context grid: unknown window draws only measured content and never invents free space', () => {
  const { gridSegments, allocateSquares, GRID_CELLS } = gridHelpers();
  const segs = gridSegments({ autocompact_buffer_tokens: 33000 }, 142843, null, [category('system_prompt', 48495), category('mystery', 10)], 48505);
  assert.equal(allocateSquares(segs, GRID_CELLS), 142843);
  assert.deepEqual(Array.from(segs, (s) => s.key), ['system', 'other', 'residual']);
  const unknownUse = gridSegments({}, null, 200000, [category('user_messages', 100)], 100);
  assert.deepEqual(Array.from(unknownUse, (s) => s.key), ['user'], 'no free space without a measured total');
});

test('context grid: an estimate overrun is drawn unscaled and the free row matches its squares', () => {
  // PR #40 finding 2: the legend uses the drawn remainder, not the measured free space.
  const { gridSegments, allocateSquares, GRID_CELLS } = gridHelpers();
  const segs = gridSegments({}, 1000, 10000, [category('user_messages', 1500)], 1500);
  allocateSquares(segs, GRID_CELLS);
  const free = segs.find((s) => s.key === 'free');
  assert.equal(segs.some((s) => s.key === 'residual'), false);
  assert.equal(free.tokens, 8500);
  assert.equal(free.drawn, 8500);
  assert.equal(free.basis, 'Window minus estimate');
  assert.equal(segs.reduce((a, s) => a + s.squares, 0), GRID_CELLS);
  const big = gridSegments({}, 100000, 200000, [category('tool_results', 170000)], 170000);
  allocateSquares(big, GRID_CELLS);
  const bigFree = big.find((s) => s.key === 'free');
  assert.equal(bigFree.squares, 30);
  assert.equal(bigFree.tokens, 30000, 'legend says 30,000 (15%), as drawn, not the measured 100,000');
});

test('context grid: a buffer is drawn only where it fits in the window', () => {
  // PR #40 finding 1: 180k measured + 33k buffer in a 200k window draws 200k, not 213k.
  const { gridSegments, allocateSquares, GRID_CELLS } = gridHelpers();
  const segs = gridSegments({ autocompact_buffer_tokens: 33000 }, 180000, 200000, [], undefined);
  assert.equal(allocateSquares(segs, GRID_CELLS), 200000);
  const byKey = Object.fromEntries(segs.map((s) => [s.key, s]));
  assert.equal(byKey.buffer.drawn, 20000);
  assert.equal(byKey.free.drawn, 0);
  const drawnContent = segs.filter((s) => s.key !== 'free' && s.key !== 'buffer').reduce((a, s) => a + s.drawn, 0);
  assert.ok(drawnContent <= 200000, 'no overflow caption when only the buffer would not fit');
});

test('context grid: the buffer share is the drawn part and the full reservation is named apart', () => {
  // PR-Agent "Buffer Share": 180k measured + 33k buffer in 200k fills 10%, not 16.5%, and shares total 100%.
  const { gridSegments, allocateSquares, gridScope, GRID_CELLS } = gridHelpers();
  const segs = gridSegments({ autocompact_buffer_tokens: 33000 }, 180000, 200000, [], undefined);
  const total = allocateSquares(segs, GRID_CELLS);
  const sc = gridScope(segs, 180000, 200000, total);
  const byKey = Object.fromEntries(segs.map((s) => [s.key, s]));
  assert.equal(byKey.buffer.tokens, 20000, 'the legend counts what the squares draw');
  assert.equal(byKey.buffer.reserved, 33000);
  assert.match(byKey.buffer.sub, /Reported reservation 33,000 tokens; 20,000 fit in the window/);
  assert.equal(100 * byKey.buffer.tokens / sc.denom, 10);
  assert.equal(segs.reduce((a, s) => a + s.tokens, 0), sc.denom, 'shares total 100%');
  const fits = gridSegments({ autocompact_buffer_tokens: 33000 }, 100000, 200000, [], undefined).find((s) => s.key === 'buffer');
  assert.deepEqual([fits.tokens, fits.reserved, fits.sub], [33000, 33000, undefined], 'a buffer that fits needs no note');
});

test('context grid: request-log categories, MCP servers and plain-language descriptions', () => {
  const { gridSegments, GRID_GROUPS } = gridHelpers();
  const segs = gridSegments({ composition_source: 'request_log' }, 1000, null, [category('system_prompt', 300, 'reconstructed'),
    category('mcp_tools:docs', 100, 'reconstructed'), category('mcp_instructions', 50, 'reconstructed'),
    category('harness_reminders', 40, 'reconstructed'), category('user_messages', 60)], 550);
  const byKey = Object.fromEntries(segs.map((s) => [s.key, s]));
  assert.equal(byKey.mcp.tokens, 150);
  assert.equal(byKey.system.basis, 'From request log');
  assert.equal(byKey.user.basis, 'Estimated');
  assert.match(byKey.reminders.desc, /<system-reminder>.*date changes.*file-modified.*hook output/);
  assert.match(byKey.residual.desc, /tokenizer/);
  for (const group of GRID_GROUPS) assert.ok(group.desc, `missing description for ${group.key}`);
});

test('context grid: overflowing content is shared against what the squares draw', () => {
  const { gridSegments, allocateSquares, gridScope, GRID_CELLS } = gridHelpers();
  // Estimate larger than the window: shares of the drawn estimate, never above 100% in total.
  let segs = gridSegments({}, 190000, 200000, [category('tool_results', 220000)], 220000);
  let total = allocateSquares(segs, GRID_CELLS);
  let sc = gridScope(segs, 190000, 200000, total);
  assert.equal(sc.denom, 220000);
  assert.equal(sc.shareOf, 'estimated content');
  assert.match(sc.scopeText, /estimated content exceeds the window by 20,000/);
  // Measured use larger than a stale window.
  segs = gridSegments({}, 210000, 200000, [category('tool_results', 100000)], 100000);
  total = allocateSquares(segs, GRID_CELLS);
  sc = gridScope(segs, 210000, 200000, total);
  assert.equal(sc.denom, 210000);
  assert.equal(sc.shareOf, 'measured context');
  assert.match(sc.scopeText, /measured use exceeds the reported window by 10,000 tokens, so the window size may be stale/);
  // PR-Agent "Measured Overflow": measured use over a stale window with no category estimate is not an estimate overrun.
  segs = gridSegments({}, 210000, 200000, [], null);
  sc = gridScope(segs, 210000, 200000, allocateSquares(segs, GRID_CELLS));
  assert.deepEqual([sc.denom, sc.shareOf], [210000, 'measured context']);
  assert.match(sc.scopeText, /measured use exceeds the reported window by 10,000 tokens/);
  assert.doesNotMatch(sc.scopeText, /estimate/);
  // Inside the window the denominator stays the window.
  segs = gridSegments({}, 100000, 200000, [category('tool_results', 50000)], 50000);
  sc = gridScope(segs, 100000, 200000, allocateSquares(segs, GRID_CELLS));
  assert.deepEqual([sc.denom, sc.shareOf], [200000, 'window']);
});

test('dashboard: an unparseable period end never stops the report', () => {
  const { effectiveRange, setScope } = gridHelpers();
  setScope({ until: 'not a date' });
  assert.deepEqual(JSON.parse(JSON.stringify(effectiveRange(['2026-12-07', '2026-12-08']))), { lo: '2026-12-07', hi: '2026-12-08' });
  setScope({ since: '2026-12-01T00:00:00Z', until: '2026-12-08T00:00:00Z' });
  assert.deepEqual(JSON.parse(JSON.stringify(effectiveRange(['2026-12-07']))), { lo: '2026-12-01', hi: '2026-12-07' });
});

test('date filter: an explicit choice equal to the whole period still filters', () => {
  // PR-Agent "Preset Filtering": Today on a one-day period must drop undated rows; All and the untouched period keep them.
  const { dateFilter } = gridHelpers();
  const range = { lo: '2026-12-08', hi: '2026-12-08' };
  assert.deepEqual(JSON.parse(JSON.stringify(dateFilter('2026-12-08', '2026-12-08', range, true))), { from: '2026-12-08', to: '2026-12-08' });
  assert.deepEqual(JSON.parse(JSON.stringify(dateFilter('2026-12-08', '2026-12-08', range, false))), { from: '', to: '' });
  assert.deepEqual(JSON.parse(JSON.stringify(dateFilter('bad', '2026-12-08', { lo: '2026-12-01', hi: '2026-12-09' }, false))), { from: '', to: '2026-12-08' });
  const source = dashboardSource();
  assert.match(source, /i\.addEventListener\('change', function \(\) \{ read\(KEEP\); \}\)/, 'agent and model changes keep the date choice');
});

test('context residual: names non-text blocks and the partial request-log case', () => {
  const { residualDesc, plural } = gridHelpers();
  assert.match(residualDesc({ composition_source: 'request_log', non_text_blocks: 3 }, 10), /3 blocks without text/);
  assert.match(residualDesc({ composition_source: 'request_log_partial', shape_recorded: true }, 10), /system prompt and tool definitions come from the request log/);
  assert.equal(plural(1, 'call'), '1 call');
  assert.equal(plural(1200, 'day'), '1,200 days');
});

test('dashboard: compact legend, sticky map, readable tables and accessible accents', () => {
  const source = dashboardSource();
  // Descriptions open from a real button (keyboard, touch, screen readers), not hover alone.
  assert.match(source, /class: 'info-btn no-print', 'aria-expanded': 'false', 'aria-controls': descId/);
  assert.match(source, /'aria-describedby': descId/);
  assert.match(source, /class: 'sq-desc', id: descId, hidden: 'hidden'/);
  assert.match(source, /\.ctx-grid figure \{[^}]*position: sticky/);
  assert.match(source, /@media \(max-width: 900px\) \{[^\n]*\.ctx-grid figure \{ position: static; \}/);
  assert.doesNotMatch(source, /label: 'Range'/, 'the detail table has no Range column');
  assert.doesNotMatch(source, /table\.data tbody th \{[^}]*overflow-wrap: anywhere/, 'row headers never break mid-word');
  assert.doesNotMatch(source, /svg\.chart \{[^}]*min-width: 520px/, 'few periods fit a phone screen');
  assert.match(source, /aria-pressed="true"\] \{ background: var\(--accent\); color: var\(--accent-fg\); \}/);
  const dark = [...source.matchAll(/--accent: #3cbfae; --accent-fg: (#[0-9a-f]{6});/g)].map((m) => m[1]);
  assert.deepEqual(dark, ['#0e131a', '#0e131a'], 'dark text on the light dark-mode accent');
});

test('daily table total sums every row in the current view', () => {
  const { totalRow } = gridHelpers();
  const t = totalRow([{ requests: 2, input_tokens: 10, output_tokens: 5, cost_lower_usd: 1, cost_upper_usd: 2 },
    { requests: 3, input_tokens: 20, output_tokens: null, cost_lower_usd: 0.5, cost_upper_usd: 0.5 }], 'Total');
  assert.equal(t.requests, 5);
  assert.equal(t.input_tokens, 30);
  assert.equal(t.output_tokens, 5);
  assert.equal(t.total_tokens, 35);
  assert.equal(t.cost_upper_usd, 2.5);
  assert.equal(t.reasoning_tokens, null, 'unknown everywhere stays unknown');
});

test('date presets use report-timezone days and stay inside the collected period', () => {
  const { datePresets } = gridHelpers();
  const byName = (anchor, range) => JSON.parse(JSON.stringify(Object.fromEntries(datePresets(anchor, range).map((p) => [p.name, p.range]))));
  const full = byName('2026-12-08', { lo: '2026-01-01', hi: '2026-12-31' });
  assert.deepEqual(Object.keys(full), ['Today', 'Yesterday', 'Last 7 days', 'Last 30 days', 'This month', 'Last month', 'This year', 'All']);
  assert.deepEqual(full.Today, ['2026-12-08', '2026-12-08']);
  assert.deepEqual(full.Yesterday, ['2026-12-07', '2026-12-07']);
  assert.deepEqual(full['Last 7 days'], ['2026-12-02', '2026-12-08'], 'seven whole days including today');
  assert.deepEqual(full['Last 30 days'], ['2026-11-09', '2026-12-08']);
  assert.deepEqual(full['This month'], ['2026-12-01', '2026-12-31']);
  assert.deepEqual(full['Last month'], ['2026-11-01', '2026-11-30']);
  assert.deepEqual(full['This year'], ['2026-01-01', '2026-12-31']);
  const january = byName('2026-01-01', { lo: '2025-12-15', hi: '2026-01-01' });
  assert.deepEqual(january['Last month'], ['2025-12-15', '2025-12-31'], 'clamped to the collected start');
  assert.deepEqual(january.Yesterday, ['2025-12-31', '2025-12-31']);
  assert.deepEqual(january['Last 30 days'], ['2025-12-15', '2026-01-01'], 'a rolling range is clamped too');
  const scoped = byName('2026-12-08', { lo: '2026-10-01', hi: '2026-10-31' });
  assert.equal(scoped.Today, null, 'a preset outside the collected period is disabled, never invented');
  assert.deepEqual(scoped['This year'], ['2026-10-01', '2026-10-31']);
});

test('dashboard: tools and skills are separate sections and long names wrap only at separators', () => {
  const source = dashboardSource();
  assert.match(source, /tools: section\('tools', 'Tools'/);
  assert.match(source, /skills: section\('skills', 'Skills'/);
  assert.doesNotMatch(source, /two-col', null, contributorBlock|class: 'two-col' }, contributorBlock/);
  assert.match(source, /re = \/\(__\|\[-_\.\\\/:\]\)\/g/);
  assert.match(source, /th\.name-cell[^{]*\{[^}]*overflow-wrap: normal/);
  assert.match(source, /card\('Cache hit rate'/, 'cache hit rate replaces the request coverage card');
  assert.match(source, /'Estimate for ' \+ fmtInt\(s\.requests\) \+ ' requests'/);
  assert.doesNotMatch(source, /card\('Usage coverage'/);
  assert.match(source, /main\.wrap \{ padding-top: 28px;/, 'the first section keeps a gap below the header');
});

test('context grid: every grid group has its own color in both themes', () => {
  const source = dashboardSource();
  const { GRID_GROUPS } = gridHelpers();
  const blocks = [...source.matchAll(/--g-system:[^\n]+/g)].map((m) => m[0]);
  assert.equal(blocks.length, 4, 'light, two dark scopes and print');
  for (const block of blocks) {
    const colors = Object.fromEntries([...block.matchAll(/--g-([a-z]+): (#[0-9a-f]{6})/g)].map((m) => [m[1], m[2]]));
    for (const group of GRID_GROUPS) assert.ok(colors[group.key], `missing color for ${group.key}`);
    const values = Object.values(colors);
    assert.equal(new Set(values).size, values.length, 'grid colors must be distinct');
  }
  for (const group of GRID_GROUPS.map((g) => g.key).concat('free', 'buffer')) {
    assert.match(source, new RegExp(`\\.gx-${group} \\{`), `missing .gx-${group} rule`);
  }
});

test('agent usage analytics: Python accounting, adapters and CLI contracts', () => {
  const python = process.platform === 'win32' ? 'python' : 'python3';
  const result = spawnSync(python, ['-m', 'unittest', 'discover', '-s', 'tests/usage-analytics', '-p', 'test_*.py'], {
    cwd: path.resolve(__dirname, '..'), encoding: 'utf8', timeout: 120000,
  });
  assert.equal(result.error, undefined, `Python 3.11+ is required: ${result.error?.message}`);
  assert.equal(result.status, 0, result.stdout + result.stderr);
});

test('dashboard: the section bar uses short labels and keeps full headings as titles', () => {
  const source = dashboardSource();
  assert.match(source, /summary: isSession \? 'Lifetime usage' : 'Summary', tasks: 'Categories'/);
  assert.match(source, /coverage: 'Coverage & warnings', method: 'Methodology'/);
  assert.match(source, /text: TOC_LABELS\[key\] \|\| secs\[key\]\.title, title: secs\[key\]\.title/);
});

test('dashboard: the cache hit rate covers only rows that report both counters', () => {
  const source = dashboardSource();
  const piece = (start, end) => {
    const from = source.indexOf(start);
    const to = source.indexOf(end, from + start.length);
    assert.ok(from >= 0 && to > from, `dashboard section not found: ${start}`);
    return source.slice(from, to);
  };
  const code = [piece('  function isNum(v)', '\n  function rows(v)'), piece('  function text(v)', '\n  function trunc(s, n)'),
    piece('  var METRIC_FIELDS', '\n  function groupBy(')].join('\n') +
    '\nthis.api = { newMetrics: newMetrics, addTo: addTo, finish: finish };';
  const sandbox = {};
  vm.runInNewContext(code, sandbox);
  const { newMetrics, addTo, finish } = sandbox.api;
  const m = newMetrics('All');
  addTo(m, { input_tokens: 1000, cache_read_tokens: 250, output_tokens: 10 });
  addTo(m, { input_tokens: null, cache_read_tokens: 5000, output_tokens: 10 });
  addTo(m, { input_tokens: 4000, cache_read_tokens: null, output_tokens: 10 });
  const done = finish(m);
  assert.equal(done.cache_hit_percent, 25, 'not 5250 / 5000 or 5250 / 1000');
  assert.equal(finish(newMetrics('None')).cache_hit_percent, null);
  assert.match(source, /var cacheHit = isNum\(s\.cache_hit_percent\)/, 'the card shows the covered rate, report or filtered');
});
