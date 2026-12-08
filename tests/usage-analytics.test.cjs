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
    piece('  function isNum(v)', '\n  function rows(v)'),
    piece('  function text(v)', '\n  function trunc(s, n)'),
    piece('  var CATEGORY_NAMES = {', '\n  var BASIS = {'),
    piece('  var GRID_COLS = 20', '\n  function contextGrid('),
  ].join('\n') + '\nthis.api = { gridSegments: gridSegments, allocateSquares: allocateSquares, GRID_CELLS: GRID_CELLS, GRID_GROUPS: GRID_GROUPS };';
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

test('context grid: an estimate overrun is drawn unscaled and keeps the measured free value', () => {
  const { gridSegments, allocateSquares, GRID_CELLS } = gridHelpers();
  const segs = gridSegments({}, 1000, 10000, [category('user_messages', 1500)], 1500);
  allocateSquares(segs, GRID_CELLS);
  const free = segs.find((s) => s.key === 'free');
  assert.equal(segs.some((s) => s.key === 'residual'), false);
  assert.equal(free.tokens, 9000);
  assert.equal(free.drawn, 8500);
  assert.equal(segs.reduce((a, s) => a + s.squares, 0), GRID_CELLS);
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
