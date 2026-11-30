// Regression tests for the Claude Review permission layer in
// .github/workflows/claude-review-reusable.yml: the Bash allow and deny rules, and the
// PreToolUse guard script that the workflow writes inline. Git and the guard run for real.
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const YAML = require('yaml');

const workflowFile = path.resolve(__dirname, '../.github/workflows/claude-review-reusable.yml');
const workflow = YAML.parse(fs.readFileSync(workflowFile, 'utf8'));
const steps = workflow.jobs.review.steps;
const claudeStep = steps.find(step => step.id === 'claude');
const bundleRun = steps.find(step => step.id === 'bundle').run;

const python = ['python3', 'python'].find(cmd => spawnSync(cmd, ['--version']).status === 0);
const hasGit = spawnSync('git', ['--version']).status === 0;
const skip = !python || !hasGit ? 'needs python3 and git' : false;

// ---- Rules, matched the way Claude Code matches Bash rules ----
function flagValues(name) {
  const match = claudeStep.with.claude_args.match(new RegExp(`${name} "(.*?)"\\n`, 's'));
  return match[1].split(',').filter(Boolean);
}
const settings = JSON.parse(claudeStep.with.settings.replace('${{ runner.temp }}', '/tmp'));
const bashRules = rules => rules.filter(r => r.startsWith('Bash(') && r.endsWith(')')).map(r => r.slice(5, -1));
const allowRules = bashRules(flagValues('--allowedTools'));
const denyRules = bashRules([...flagValues('--disallowedTools'), ...(settings.permissions.deny || [])]);
const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
function ruleRegex(pattern) {
  // `cmd:*` is a prefix rule; otherwise `*` matches any text and a trailing ` *` may match nothing.
  if (pattern.endsWith(':*')) return new RegExp(`^${escape(pattern.slice(0, -2))}(\\s[\\s\\S]*)?$`);
  let body = pattern.split('*').map(escape).join('[\\s\\S]*');
  if (body.endsWith(' [\\s\\S]*')) body = `${body.slice(0, -' [\\s\\S]*'.length)}(\\s[\\s\\S]*)?`;
  return new RegExp(`^${body}$`);
}
const allowRe = allowRules.map(ruleRegex);
const denyRe = denyRules.map(ruleRegex);
const ruleDenied = cmd => denyRe.some(re => re.test(cmd));

// ---- The guard hook, extracted from the workflow ----
const guardSource = bundleRun.match(/claude-review-guard\.py" << 'PY'\n([\s\S]*?)\nPY\n/)[1];
let guardFile;
function guardRefuses(command) {
  const result = spawnSync(python, ['-I', guardFile], {
    input: JSON.stringify({ tool_name: 'Bash', tool_input: { command } }), encoding: 'utf8',
  });
  assert.ok([0, 2].includes(result.status), `guard crashed on ${command}: ${result.stderr}`);
  return result.status === 2;
}
const blocked = cmd => ruleDenied(cmd) || guardRefuses(cmd);
const allowed = cmd => allowRe.some(re => re.test(cmd)) && !ruleDenied(cmd) && !guardRefuses(cmd);

// ---- A throwaway repository to measure what git really does ----
let root, repo, outside, order, patterns, written, marker, prog;
const SECRET = 'OUTSIDE_SECRET_LINE';
function git(args, extraEnv = {}) {
  for (const file of [written, marker]) fs.rmSync(file, { force: true });
  const env = { PATH: process.env.PATH, HOME: root, GIT_CONFIG_NOSYSTEM: '1', GIT_PAGER: 'cat', LC_ALL: 'C', ...extraEnv };
  return spawnSync('git', args, { cwd: repo, env, encoding: 'utf8' });
}
const effects = {
  leaked: r => (r.stdout + r.stderr).includes(SECRET),
  wrote: () => fs.existsSync(written),
  ran: () => fs.existsSync(marker),
  reordered: r => { const i = r.stdout.indexOf('b/b.txt'); const j = r.stdout.indexOf('b/a.txt'); return i > -1 && i < j; },
  listed: r => r.stdout.includes('zzz.tmp'),
};

test.before(() => {
  if (skip) return;
  root = fs.mkdtempSync(path.join(os.tmpdir(), 'claude-review-guard-'));
  repo = path.join(root, 'repo'); fs.mkdirSync(repo);
  outside = path.join(root, 'outside.txt'); fs.writeFileSync(outside, `${SECRET}\nsecond line\n`);
  order = path.join(root, 'order.txt'); fs.writeFileSync(order, 'b.txt\na.txt\n');
  patterns = path.join(root, 'patterns.txt'); fs.writeFileSync(patterns, 'zzz.tmp\n');
  written = path.join(root, 'written'); marker = path.join(root, 'program-ran');
  prog = path.join(root, 'prog.sh'); fs.writeFileSync(prog, `#!/bin/sh\ntouch '${marker}'\n`, { mode: 0o755 });
  guardFile = path.join(root, 'guard.py'); fs.writeFileSync(guardFile, guardSource);
  git(['init', '-q']); git(['config', 'user.email', 'a@b']); git(['config', 'user.name', 't']);
  fs.writeFileSync(path.join(repo, '.gitattributes'), '*.cv diff=conv\n');
  for (const [name, text] of [['a.txt', '1\n'], ['b.txt', 'x\n'], ['c.cv', 'c\n']]) fs.writeFileSync(path.join(repo, name), text);
  git(['add', '--', 'a.txt', 'b.txt', 'c.cv', '.gitattributes']); git(['commit', '-qm', 'one']);
  for (const [name, text] of [['a.txt', '1\n2\n'], ['b.txt', 'x\ny\n'], ['c.cv', 'c\nd\n']]) fs.writeFileSync(path.join(repo, name), text);
  git(['add', '--', 'a.txt', 'b.txt', 'c.cv']); git(['commit', '-qm', 'two']);
  fs.writeFileSync(path.join(repo, 'zzz.tmp'), 'untracked\n');
});
test.after(() => { if (root) fs.rmSync(root, { recursive: true, force: true }); });

test('every spelling of a dangerous git option that git acts on is blocked', { skip }, () => {
  const extDiff = { GIT_EXTERNAL_DIFF: prog };
  const textconv = { GIT_CONFIG_COUNT: '1', GIT_CONFIG_KEY_0: 'diff.conv.textconv', GIT_CONFIG_VALUE_0: prog };
  const revs = { diff: ['HEAD~1', 'HEAD'], log: ['-1', '-p'], show: ['HEAD'], blame: ['a.txt'], 'ls-files': [] };
  const cases = [];
  for (const cmd of ['diff', 'log', 'show']) {
    cases.push([cmd, '--output', written, 'wrote', {}, []]);
    cases.push([cmd, '--ext-diff', null, 'ran', extDiff, cmd === 'diff' ? ['--no-ext-diff'] : []]);
    cases.push([cmd, '--textconv', null, 'ran', textconv, ['--no-textconv']]);
  }
  cases.push(['diff', '--no-index', null, 'leaked', {}, []]);
  cases.push(['blame', '--contents', outside, 'leaked', {}, []]);
  cases.push(['blame', '--ignore-revs-file', outside, 'leaked', {}, []]);
  cases.push(['ls-files', '--exclude-from', patterns, 'listed', {}, ['-o', '-i']]);
  cases.push(['ls-files', '--exclude-per-directory', '../patterns.txt', 'listed', {}, ['-o', '-i']]);
  let actedOn = 0;
  const missed = [];
  for (const [cmd, option, value, effect, env, before] of cases) {
    let after = option === '--no-index' ? ['/dev/null', outside] : revs[cmd];
    if (option === '--textconv') after = [...revs[cmd], '--', 'c.cv'];
    const names = [];
    for (let n = 3; n <= option.length; n++) names.push(option.slice(0, n));
    for (let n = 1; n < option.length - 1; n++) names.push(`--no-${option.slice(2, 2 + n)}`);
    for (const name of names) {
      for (const form of value ? [[`${name}=${value}`], [name, value]] : [[name]]) {
        const result = git([cmd, ...before, ...form, ...after], env);
        if (!effects[effect](result)) continue;
        actedOn += 1;
        for (const command of [`git ${cmd} ${form.join(' ')} ${after.join(' ')}`, `git ${cmd} ${[...before, ...after, ...form].join(' ')}`]) {
          if (!blocked(command.trim())) missed.push(command);
        }
      }
    }
  }
  const short = [['diff', 'O', order, 'reordered'], ['log', 'O', order, 'reordered'], ['show', 'O', order, 'reordered'],
    ['blame', 'S', outside, 'leaked'], ['ls-files', 'X', patterns, 'listed']];
  for (const [cmd, letter, value, effect] of short) {
    for (const cluster of ['', 'w', 'n', 'p', 'u', 'R', 'c', 'o', 'wn']) {
      for (const form of [[`-${cluster}${letter}${value}`], [`-${cluster}${letter}`, value]]) {
        const before = cmd === 'ls-files' ? ['-o', '-i'] : [];
        if (!effects[effect](git([cmd, ...before, ...form, ...revs[cmd]]))) continue;
        actedOn += 1;
        const command = `git ${cmd} ${[...before, ...form, ...revs[cmd]].join(' ')}`.trim();
        if (!blocked(command)) missed.push(command);
      }
    }
  }
  // A path outside the work tree makes git diff read files even without --no-index.
  for (const args of [['/dev/null', outside], ['/dev/null', '../outside.txt']]) {
    assert.ok(effects.leaked(git(['diff', ...args])), 'git diff should read files outside the work tree');
    if (!blocked(`git diff ${args.join(' ')}`)) missed.push(`git diff ${args.join(' ')}`);
  }
  assert.ok(actedOn > 50, `expected many dangerous spellings, git acted on ${actedOn}`);
  assert.deepEqual(missed, []);
});

test('global options, environment prefixes, wrappers and redirections are blocked', { skip }, () => {
  const commands = [
    'git -c core.pager=x -p log -1', 'git --config-env=core.pager=X log', 'git -C / diff a b',
    'git --git-dir=/tmp/x log', 'git --exec-path=/tmp diff', 'git -p log',
    'GIT_EXTERNAL_DIFF=./x.sh git diff a b', 'GIT_PAGER=./x.sh git log', 'GIT_DIR=/tmp/x git log',
    'GIT_WORK_TREE=/ git diff a b', 'GIT_EXEC_PATH=/tmp git log', 'GIT_CONFIG_COUNT=1 git log',
    'GIT_SSH_COMMAND=x git log', 'GIT_ASKPASS=x git log', 'HOME=/tmp git log', 'X=1 git log',
    'env GIT_PAGER=x git log', '/usr/bin/env X=1 git log', 'command git diff a b', 'exec git log',
    'eval git log', 'timeout 30 git log --output=x', 'nice git log', 'xargs git log', 'sh -c git log',
    'export GIT_DIR=/tmp; git log', 'declare -x GIT_DIR=/tmp; git log', 'source x; git log', 'cd / && git log',
    'git log > .git/config', 'git log >> notes.txt', 'git log 1>out.txt', 'git log --o"u"tput=/tmp/x',
    "git log --out''put=/tmp/x", 'git log --out\\put=/tmp/x', 'git log --{output,x}=/tmp/x', 'git log $OPT',
    'git log `echo --output=x`', 'git blame -L 1,5 a.txt', 'git grep -Osh x', 'git config core.pager x',
    'git push origin HEAD', 'git log --exec=x', 'git ls-files --exclude-f=/tmp/x', 'cat /proc/1/environ',
    'gh run download 1 -D .claude', 'gh pr comment 1 --body-file /proc/self/environ', 'gh api user',
  ];
  const missed = commands.filter(command => !blocked(command));
  assert.deepEqual(missed, []);
});

test('ordinary review commands stay allowed', { skip }, () => {
  const commands = [
    'git diff --no-ext-diff -M a1b2c3 d4e5f6 -- skills/write-prd/SKILL.md README.md',
    "git diff --no-ext-diff -M a1b2c3 d4e5f6 -- 'docs/a file.md'", 'git diff --stat a1b2c3 d4e5f6',
    'git diff --name-status -M a1b2c3 d4e5f6', 'git log --oneline -20',
    'git log -5 --format=%H%x09%an%x09%s -- skills/write-prd', 'git log -L 10,20:skills/x/scripts/run.py',
    'git log -L1,5:docs/OVERVIEW.md', 'git log -p --follow -- skills/x/SKILL.md', 'git log -- tools/git',
    'git show d4e5f6:README.md', 'git show --stat d4e5f6', 'git show HEAD~1:AGENTS.md',
    'git log --oneline -5 2>/dev/null', 'git log -1 2>&1', 'git ls-files skills', 'git merge-base a1b2c3 d4e5f6',
    'gh pr view 38 --json title,body,headRefOid', 'gh pr checks 38', 'gh run view 123 --log-failed',
  ];
  const blockedSafe = commands.filter(command => !allowed(command));
  assert.deepEqual(blockedSafe, []);
});

test('the guard fails closed on input it cannot parse', { skip }, () => {
  assert.ok(guardRefuses('git log "unterminated'));
  const result = spawnSync(python, ['-I', guardFile], { input: 'not json', encoding: 'utf8' });
  assert.equal(result.status, 2);
});
