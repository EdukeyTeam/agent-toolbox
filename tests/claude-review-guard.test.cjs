// Regression tests for the reusable review workflows:
// - Claude Review (.github/workflows/claude-review-reusable.yml): the PreToolUse guard script
//   that the workflow writes inline is a positive allowlist and must refuse every dangerous or
//   unknown Bash command on its own, because settings from elsewhere could add allow rules.
//   The allow and deny rules must still allow the ordinary review commands. Git runs for real.
// - Both reusable workflows: input validation in their validate jobs, run with a fake gh.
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
// The guard alone must refuse: it is the boundary even if other settings add allow rules.
const blocked = cmd => guardRefuses(cmd);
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
        // The option first, and the option after the other arguments (but before any --).
        const dashes = after.indexOf('--');
        const [revs, paths] = dashes < 0 ? [after, []] : [after.slice(0, dashes), after.slice(dashes)];
        for (const command of [`git ${cmd} ${form.join(' ')} ${after.join(' ')}`, `git ${cmd} ${[...before, ...revs, ...form, ...paths].join(' ')}`]) {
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

test('shell syntax, other commands and dangerous options are refused by the guard alone', { skip }, () => {
  const commands = [
    // Round-5 live findings: reserved words, compound commands and input redirection.
    '! git log --out=x', 'if true; then git diff --orderf=x; fi', 'git log --stdin < /etc/passwd',
    '{ git log; }', '(git log)', 'git log & ls', 'git log && ls', 'git log || ls', 'git log | wc -l',
    'git log\nls', 'git log <<EOF', 'time git log', 'for x in a; do git log; done', 'git log # c',
    'git log 2>/dev/null', 'git log 2>&1', 'git log -- *.md', 'git log ~/x', 'git log "$HOME"',
    // Commands that a repository's own settings could allow (Bash(*), ./script.sh): never run.
    './script.sh', 'npm test', 'npx vitest', 'pnpm build', 'make', 'node x.js', 'python3 x.py',
    'bash -c ls', 'sh run.sh', 'ls -la', 'pwd', 'echo hi', 'cat README.md', 'sed -n 1p x',
    'true', 'jq . x.json', 'curl https://example.com', '/usr/bin/git log', 'gh auth token',
    'gh pr comment 1 -b x', 'gh pr view 1 --web', 'gh pr diff 1', 'gh run rerun 1',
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
    'git ls-files skills', 'git merge-base a1b2c3 d4e5f6', 'git log --format=%H%x09%s -3 -- README.md',
    "git log --grep='fix(ci)' --oneline -5", 'git diff --no-ext-diff -M a1b2c3 d4e5f6 -- "docs/b file.md"',
    'gh pr view 38 --json title,body,headRefOid', "gh pr view 38 --json files --jq '.files[] | .path'",
    'gh pr checks 38', 'gh pr checks 38 --watch --interval 30', 'gh run view 123 --log-failed',
    'gh run view 123 --job 456 --log', 'gh run view 123 --json jobs --repo owner/repo',
  ];
  const blockedSafe = commands.filter(command => !allowed(command));
  assert.deepEqual(blockedSafe, []);
});

test('the guard fails closed on input it cannot parse', { skip }, () => {
  assert.ok(guardRefuses('git log "unterminated'));
  assert.ok(guardRefuses(''));
  const result = spawnSync(python, ['-I', guardFile], { input: 'not json', encoding: 'utf8' });
  assert.equal(result.status, 2);
});

// ---- Input validation of both reusable workflows, with a fake gh ----
const hasBash = spawnSync('bash', ['--version']).status === 0 && spawnSync('jq', ['--version']).status === 0;
const skipValidate = !hasBash || process.platform === 'win32' ? 'needs bash and jq' : false;
const fakeGh = `#!/usr/bin/env bash
# Answers the two API calls the validate jobs make; --jq filters run through the real jq.
args=("$@"); jq_expr=''
for ((i = 0; i < \${#args[@]}; i++)); do [[ "\${args[i]}" == --jq ]] && jq_expr="\${args[i + 1]}"; done
case "$*" in
  *collaborators*) out="{\\"permission\\": \\"$FAKE_PERMISSION\\"}" ;;
  *pulls/*) out="$FAKE_PR_JSON" ;;
  *) echo "unexpected gh call: $*" >&2; exit 1 ;;
esac
if [[ -n "$jq_expr" ]]; then jq -r "$jq_expr" <<< "$out"; else printf '%s\\n' "$out"; fi
`;
const prJson = (extra = {}) => JSON.stringify({ state: 'open', draft: false, head: { repo: { full_name: 'o/r' }, sha: 'a'.repeat(40) },
  base: { ref: 'main' }, user: { type: 'User' }, ...extra });

function validateRunner(file) {
  const wf = YAML.parse(fs.readFileSync(path.resolve(__dirname, '../.github/workflows', file), 'utf8'));
  const step = wf.jobs.validate.steps.find(st => st.id === 'validate');
  const defaults = Object.fromEntries(Object.entries(wf.on.workflow_call.inputs).map(([k, v]) => [k, String(v.default ?? '')]));
  return (inputs = {}, event = {}) => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'review-validate-'));
    try {
      fs.writeFileSync(path.join(dir, 'gh'), fakeGh, { mode: 0o755 });
      const output = path.join(dir, 'output');
      fs.writeFileSync(output, '');
      const input = { ...defaults, ...inputs };
      const env = { PATH: `${dir}:${process.env.PATH}`, GITHUB_OUTPUT: output, GITHUB_REPOSITORY: 'o/r',
        GITHUB_EVENT_NAME: event.name || 'pull_request', FAKE_PERMISSION: event.permission || 'write',
        FAKE_PR_JSON: event.pr || prJson(), PR_NUMBER: event.number || '7', COMMENT_BODY: event.body || '',
        COMMENT_LOGIN: 'someone', DEFAULT_BRANCH: 'main', GH_TOKEN: 'x' };
      // Map each step env entry to its value, resolving the ${{ inputs.* }} and env expressions.
      const workflowEnv = Object.fromEntries(Object.entries(wf.env || {}).map(([k, v]) => [k, resolve(String(v))]));
      function resolve(value) {
        return value.replace(/\$\{\{\s*inputs\.([\w-]+)\s*\}\}/g, (_, name) => input[name] ?? '');
      }
      for (const [key, value] of Object.entries({ ...workflowEnv, ...step.env })) {
        const text = String(value);
        if (/^\$\{\{\s*inputs\.[\w-]+\s*\}\}$/.test(text)) env[key] = resolve(text);
        else if (!/\$\{\{/.test(text)) env[key] = text;
        else if (key in workflowEnv) env[key] = workflowEnv[key];
      }
      if (event.key !== undefined) env.OPENROUTER__KEY = event.key; else env.OPENROUTER__KEY ??= 'k';
      if (event.name === 'workflow_dispatch') env.DISPATCH_TOOL = input['dispatch-tool'];
      const result = spawnSync('bash', ['-c', step.run], { env, encoding: 'utf8' });
      const outputs = Object.fromEntries(fs.readFileSync(output, 'utf8').split('\n').filter(Boolean)
        .map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]));
      return { status: result.status, stderr: result.stderr + result.stdout, outputs };
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  };
}

test('Claude Review inputs: defaults work and invalid values fail before anything else', { skip: skipValidate }, () => {
  const run = validateRunner('claude-review-reusable.yml');
  const ok = run();
  assert.equal(ok.status, 0, ok.stderr);
  assert.equal(ok.outputs.eligible, 'true');
  assert.equal(ok.outputs.model, 'claude-opus-5-5');
  assert.equal(ok.outputs.job_timeout, '30');
  assert.equal(ok.outputs.claude_timeout, '25');
  assert.equal(ok.outputs.fallback_args, '');
  assert.equal(run({ model: '' }).outputs.model, 'claude-opus-5-5', 'an empty model means the default');
  assert.equal(run({ 'fallback-model': 'claude-sonnet-5,claude-haiku-5-5' }).outputs.fallback_args,
    '--fallback-model claude-sonnet-5,claude-haiku-5-5');
  const invalid = [
    { model: 'gpt-6' }, { model: 'claude-opus-5-5 --dangerously-skip-permissions' }, { model: 'claude-x;id' },
    { 'fallback-model': 'claude-a,not a model' }, { effort: 'ultracode' }, { effort: 'high --x' },
    { 'max-turns': '0' }, { 'max-turns': '1000' }, { 'timeout-minutes': '5' }, { 'timeout-minutes': '400' },
    { 'max-findings': '0' }, { 'max-findings': '51' }, { 'max-nits': '11' }, { 'max-findings': '2', 'max-nits': '3' },
    { 'review-rules-path': '../REVIEW.md' }, { 'review-rules-path': '/etc/passwd' }, { 'review-rules-path': 'a/../b.md' },
    { 'review-rules-path': 'docs/' }, { 'review-rules-path': 'a b.md' }, { 'trigger-phrase': 'go;now' },
    { 'trigger-phrase': '' }, { 'trigger-phrase': 'a b c d e f g h i' }, { 'extra-instructions': 'x'.repeat(4001) },
  ];
  for (const inputs of invalid) {
    const result = run(inputs);
    assert.equal(result.status, 1, `should reject ${JSON.stringify(inputs).slice(0, 80)}`);
    assert.notEqual(result.outputs.eligible, 'true');
  }
  assert.equal(run({}, { pr: prJson({ base: { ref: 'feature' } }) }).outputs.eligible, 'false', 'base must be the default branch');
  assert.equal(run({}, { pr: prJson({ user: { type: 'Bot' } }) }).outputs.eligible, 'false');
});

test('Claude Review trigger phrase: exact match after collapsing whitespace, write access only', { skip: skipValidate }, () => {
  const run = validateRunner('claude-review-reusable.yml');
  const comment = (body, extra = {}) => run(extra.inputs || {}, { name: 'issue_comment', body, permission: extra.permission });
  assert.equal(comment('@claude review').outputs.eligible, 'true');
  assert.equal(comment('  @claude \n  review \n').outputs.eligible, 'true');
  assert.equal(comment('@claude review please').outputs.eligible, 'false');
  assert.equal(comment('please @claude review').outputs.eligible, 'false');
  assert.equal(comment('@claude review', { permission: 'read' }).outputs.eligible, 'false');
  assert.equal(comment('/ai review', { inputs: { 'trigger-phrase': '/ai review' } }).outputs.eligible, 'true');
  assert.equal(comment('@claude review', { inputs: { 'trigger-phrase': '/ai review' } }).outputs.eligible, 'false');
});

test('PR-Agent inputs: defaults work and invalid values fail before anything else', { skip: skipValidate }, () => {
  const run = validateRunner('pr-agent-reusable.yml');
  const ok = run();
  assert.equal(ok.status, 0, ok.stderr);
  assert.equal(ok.outputs.eligible, 'true');
  assert.equal(ok.outputs.tool, 'review');
  assert.equal(ok.outputs.model, 'openrouter/openai/gpt-6.2-sol');
  assert.equal(ok.outputs.fallback_models, '[]');
  assert.deepEqual(JSON.parse(ok.outputs.model_aliases), ['openai/gpt-6.2-sol', 'openrouter/openai/gpt-6.2-sol']);
  assert.equal(run({ model: '' }).outputs.model, 'openrouter/openai/gpt-6.2-sol', 'an empty model means the default');
  const fallback = run({ 'fallback-models': 'openai/gpt-6-luna,anthropic/claude-sonnet-5' }).outputs;
  assert.deepEqual(JSON.parse(fallback.fallback_models), ['openrouter/openai/gpt-6-luna', 'openrouter/anthropic/claude-sonnet-5']);
  const invalid = [
    { model: 'openrouter/openai/gpt-6.2-sol' }, { model: 'gpt-6.2-sol' }, { model: 'openai/gpt 6' },
    { 'fallback-models': 'openai/gpt-6-luna,bad' }, { 'reasoning-effort': 'extreme' }, { 'max-tokens': '999' },
    { 'max-tokens': '2000000' }, { 'ai-timeout': '10' }, { 'timeout-minutes': '5' }, { 'num-max-findings': '0' },
    { 'repo-context-files': 'AGENTS.md' }, { 'repo-context-files': '[1]' }, { 'extra-instructions': 'x'.repeat(4001) },
  ];
  for (const inputs of invalid) {
    assert.equal(run(inputs).status, 1, `should reject ${JSON.stringify(inputs).slice(0, 80)}`);
  }
  assert.equal(run({}, { key: '' }).status, 1, 'a missing OPENROUTER_API_KEY fails');
  assert.equal(run({ 'dispatch-tool': 'ask' }, { name: 'workflow_dispatch' }).status, 1);
  assert.equal(run({ 'dispatch-tool': 'improve' }, { name: 'workflow_dispatch' }).outputs.tool, 'improve');
  assert.equal(run({}, { name: 'issue_comment', body: '/ask why?' }).outputs.tool, 'ask');
  assert.equal(run({}, { name: 'issue_comment', body: 'hello' }).outputs.eligible, 'false');
  assert.equal(run({}, { name: 'issue_comment', body: '/review', permission: 'read' }).outputs.eligible, 'false');
});
