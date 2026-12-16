const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.resolve(__dirname, '..');
const skill = path.join(root, 'skills/qa-demo-video');
const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');

test('qa-demo-video condense script passes its Python tests', () => {
  const result = spawnSync(python, ['-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_qa_demo_video.py', '-v'], {
    cwd: root, encoding: 'utf8', timeout: 300000,
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
  });
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stdout + result.stderr);
});

test('qa-demo-video instructions use only flags the script accepts', () => {
  const instructions = fs.readFileSync(path.join(skill, 'SKILL.md'), 'utf8');
  const help = spawnSync(python, ['-B', path.join(skill, 'scripts/condense_video.py'), '--help'], { encoding: 'utf8', timeout: 60000 });
  assert.equal(help.status, 0, help.stderr);
  const invocations = instructions.split('\n').filter(line => line.includes('condense_video.py'));
  assert.ok(invocations.length > 0, 'SKILL.md should show how to run condense_video.py');
  for (const flag of invocations.join(' ').match(/(?<=\s)--[a-z][a-z-]+/g) ?? []) {
    if (['--no-project', '--with'].includes(flag)) continue; // uv's own options
    assert.ok(help.stdout.includes(flag), `SKILL.md uses ${flag}, which condense_video.py does not accept`);
  }
});

test('qa-demo-video attaches the video to the pull request instead of committing it', () => {
  const instructions = fs.readFileSync(path.join(skill, 'SKILL.md'), 'utf8');
  assert.match(instructions, /--attach/);
  assert.match(instructions, /video-recording\.md/);
  assert.match(instructions, /never commit the video/i);
  assert.doesNotMatch(instructions, /git add|docs\/qa\//);
  assert.ok(instructions.split('\n').length <= 100, 'keep SKILL.md short');
});

test('qa-demo-video reviews short feedback and the whole video, with portable commands', () => {
  const instructions = fs.readFileSync(path.join(skill, 'SKILL.md'), 'utf8');
  assert.doesNotMatch(instructions, /%N/, 'date +%s.%N is GNU-only; macOS prints a literal N');
  assert.match(instructions, /python3 -c 'import time; print\(time\.time\(\)\)'/);
  assert.match(instructions, /toast/i, 'review cuts for short UI feedback');
  assert.match(instructions, /spinner/i, 'review cuts for short UI feedback');
  assert.match(instructions, /ffmpeg -i demo\.mp4 -vf fps=1 /, 'give the command that samples the whole condensed video');
  assert.match(instructions, /synthetic/i, 'keep the synthetic-data-only rule');
});
