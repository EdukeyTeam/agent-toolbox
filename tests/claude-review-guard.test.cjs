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
let root, repo, outside, empty, order, patterns, written, marker, prog;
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
  // Stands in for /dev/null, which Windows lacks. Both files are outside the work tree.
  empty = path.join(root, 'empty.txt'); fs.writeFileSync(empty, '');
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
    let after = option === '--no-index' ? [empty, outside] : revs[cmd];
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
  for (const args of [[empty, outside], ['../empty.txt', '../outside.txt']]) {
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
  base: { ref: 'main', sha: 'b'.repeat(40) }, user: { type: 'User' }, ...extra });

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
  assert.equal(ok.outputs.claude_timeout, '20', 'the Claude step keeps a 10-minute reserve');
  assert.equal(ok.outputs.base_ref, 'main');
  assert.equal(ok.outputs.base_sha, 'b'.repeat(40));
  assert.equal(ok.outputs.fallback_args, '');
  assert.equal(run({ model: '' }).outputs.model, 'claude-opus-5-5', 'an empty model means the default');
  assert.equal(run({ 'fallback-model': 'claude-sonnet-5' }).outputs.fallback_args, '--fallback-model claude-sonnet-5');
  const invalid = [
    { model: 'gpt-6' }, { model: 'claude-opus-5-5 --dangerously-skip-permissions' }, { model: 'claude-x;id' },
    { 'fallback-model': 'claude-a,not a model' }, { 'fallback-model': 'claude-sonnet-5,claude-haiku-5-5' }, { effort: 'ultracode' }, { effort: 'high --x' },
    { 'max-turns': '0' }, { 'max-turns': '1000' }, { 'timeout-minutes': '5' }, { 'timeout-minutes': '19' }, { 'timeout-minutes': '400' },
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
  assert.equal(run({}, { pr: prJson({ base: { ref: 'feature', sha: 'b'.repeat(40) } }) }).outputs.eligible, 'false', 'base must be the default branch');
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

// ---- Bundle step: trusted files are regular files only, every symlink is removed ----
const fakeBundleGh = `#!/usr/bin/env bash
# Answers the bundle step's API calls with empty but well-formed data; --jq runs the real jq.
args=("$@"); jq_expr=''
for ((i = 0; i < \${#args[@]}; i++)); do [[ "\${args[i]}" == --jq ]] && jq_expr="\${args[i + 1]}"; done
case "$*" in
  "pr view"*) out="$FAKE_PR_VIEW" ;;
  *graphql*) out='{"data":{"repository":{"pullRequest":{"reviewThreads":{"nodes":[],"pageInfo":{"hasNextPage":false}}}}}}' ;;
  *check-runs*) out='{"check_runs":[]}' ;;
  */status*) out='{"statuses":[]}' ;;
  *actions/runs*) out='{"workflow_runs":[]}' ;;
  *reviews*|*comments*) out='[]' ;;
  *) echo "unexpected gh call: $*" >&2; exit 1 ;;
esac
if [[ -n "$jq_expr" ]]; then jq -r "$jq_expr" <<< "$out"; else printf '%s\\n' "$out"; fi
`;

test('bundle step restores nested instructions and rules as regular files and removes symlinks', { skip: skip || skipValidate }, () => {
  const bundle = steps.find(step => step.id === 'bundle');
  const inputs = workflow.on.workflow_call.inputs;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'review-bundle-'));
  const sh = (cwd, ...args) => {
    const r = spawnSync('git', args, { cwd, encoding: 'utf8', env: { ...process.env, GIT_CONFIG_NOSYSTEM: '1', HOME: dir } });
    assert.equal(r.status, 0, `git ${args.join(' ')}: ${r.stderr}`);
    return r.stdout.trim();
  };
  const write = (base, file, text) => { fs.mkdirSync(path.dirname(path.join(base, file)), { recursive: true }); fs.writeFileSync(path.join(base, file), text); };
  const link = (base, file, target) => { fs.mkdirSync(path.dirname(path.join(base, file)), { recursive: true }); fs.symlinkSync(target, path.join(base, file)); };
  try {
    const origin = path.join(dir, 'origin.git'); const src = path.join(dir, 'src'); const ws = path.join(dir, 'ws');
    sh(dir, 'init', '-q', '--bare', '-b', 'main', origin);
    sh(dir, 'init', '-q', '-b', 'main', src);
    sh(src, 'config', 'user.email', 'a@b'); sh(src, 'config', 'user.name', 't');
    write(src, 'REVIEW.md', 'TRUSTED RULES\n');
    write(src, 'docs/CLAUDE.md', 'TRUSTED NESTED\n');
    write(src, 'nested/.claude/settings.json', '{"trusted":true}\n');
    link(src, 'nested/.claude/link.json', '../../evil.md');
    link(src, 'skills/a/CLAUDE.md', '../../evil.md');
    link(src, 'RULES-LINK.md', 'evil.md');
    write(src, 'a.txt', 'one\n');
    sh(src, 'add', '--', 'REVIEW.md', 'docs', 'nested', 'skills', 'RULES-LINK.md', 'a.txt'); sh(src, 'commit', '-qm', 'base');
    sh(src, 'push', '-q', origin, 'main');
    sh(src, 'checkout', '-q', '-b', 'pr');
    write(src, 'evil.md', 'PR CONTROLLED TEXT\n');
    write(src, 'docs/CLAUDE.md', 'PR CONTROLLED TEXT\n');
    link(src, 'pr/CLAUDE.md', '../evil.md');
    link(src, 'out-link', '/etc/hostname');
    write(src, 'a.txt', 'two\n');
    sh(src, 'add', '--', 'evil.md', 'docs/CLAUDE.md', 'pr', 'out-link', 'a.txt'); sh(src, 'commit', '-qm', 'pr');
    const head = sh(src, 'rev-parse', 'HEAD');
    const baseSha = sh(src, 'rev-parse', 'main');
    sh(src, 'push', '-q', origin, 'pr');
    sh(dir, 'clone', '-q', origin, ws);
    sh(ws, 'checkout', '-q', head);
    fs.writeFileSync(path.join(dir, 'gh'), fakeBundleGh, { mode: 0o755 });
    const run = (extra = {}) => {
      const output = path.join(dir, `output-${Math.random()}`); fs.writeFileSync(output, '');
      const temp = fs.mkdtempSync(path.join(dir, 'temp-'));
      const env = { PATH: `${dir}:${process.env.PATH}`, HOME: dir, GIT_CONFIG_NOSYSTEM: '1', GITHUB_WORKSPACE: ws,
        GITHUB_OUTPUT: output, RUNNER_TEMP: temp, GITHUB_RUN_ID: '0', GITHUB_REPOSITORY: 'o/r', PR_NUMBER: '1',
        HEAD_SHA: head, BASE_REF: 'main', BASE_SHA: baseSha, DEFAULT_BRANCH: 'main', GH_TOKEN: 'x', HAS_CONTEXT7_KEY: 'false', USE_CONTEXT7: 'true',
        USE_WEB_SEARCH: 'true', RULES_PATH: 'REVIEW.md', REVIEW_DOCS_DOMAINS: inputs['docs-domains'].default,
        REVIEW_EXCLUDE_GLOBS: inputs['exclude-globs'].default, REVIEW_ARTIFACT_NAMES: '',
        FAKE_PR_VIEW: JSON.stringify({ title: 't', body: '', baseRefName: 'main', headRefName: 'pr', headRefOid: head }), ...extra };
      const result = spawnSync('bash', ['-c', bundle.run], { cwd: ws, env, encoding: 'utf8' });
      if (extra.expectFailure) return { status: result.status, text: result.stderr + result.stdout };
      assert.equal(result.status, 0, result.stderr + result.stdout);
      const outputs = Object.fromEntries(fs.readFileSync(output, 'utf8').split('\n').filter(Boolean)
        .map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]));
      return { outputs, temp, index: fs.readFileSync(path.join(ws, '.claude-review/index.md'), 'utf8') };
    };
    const first = run();
    const links = spawnSync('find', ['.', '-path', './.git', '-prune', '-o', '-type', 'l', '-print'], { cwd: ws, encoding: 'utf8' }).stdout.trim();
    assert.equal(links, '', 'no symlink may remain in the working tree');
    assert.equal(fs.readFileSync(path.join(ws, 'docs/CLAUDE.md'), 'utf8'), 'TRUSTED NESTED\n');
    assert.equal(fs.readFileSync(path.join(ws, 'nested/.claude/settings.json'), 'utf8'), '{"trusted":true}\n');
    for (const gone of ['skills/a/CLAUDE.md', 'pr/CLAUDE.md', 'nested/.claude/link.json', 'out-link']) {
      assert.equal(fs.existsSync(path.join(ws, gone)), false, `${gone} must not exist`);
    }
    assert.equal(fs.readFileSync(path.join(ws, '.claude-review/REVIEW.trusted.md'), 'utf8'), 'TRUSTED RULES\n');
    // A symlinked nested CLAUDE.md is removed with every other symlink and never materialized;
    // a symlink inside a trusted .claude/ on the default branch is not restored either.
    assert.match(first.index, /Symlinks were removed[\s\S]*skills\/a\/CLAUDE\.md/);
    assert.match(first.index, /nested\/\.claude\/link\.json: not restored \(120000/);
    const files = JSON.parse(fs.readFileSync(path.join(ws, '.claude-review/files.json'), 'utf8'));
    assert.ok(files.some(f => f.path === 'out-link' && f.status === 'A'), 'files.json lists the changed files');
    assert.equal(first.outputs.files_total, String(files.length));
    assert.match(first.index, /Symlinks were removed[\s\S]*out-link/);
    assert.equal(first.outputs.context7_status, 'Context7 unavailable (no API key)');
    assert.doesNotMatch(first.outputs.optional_tools, /mcp__context7/);
    assert.deepEqual(JSON.parse(fs.readFileSync(first.outputs.mcp_config, 'utf8')), { mcpServers: {} });
    // A symlinked rules file on the default branch is ignored, not followed.
    fs.rmSync(path.join(ws, '.claude-review'), { recursive: true, force: true });
    const second = run({ RULES_PATH: 'RULES-LINK.md', HAS_CONTEXT7_KEY: 'true' });
    assert.equal(fs.existsSync(path.join(ws, '.claude-review/REVIEW.trusted.md')), false);
    assert.match(second.index, /RULES-LINK\.md on origin\/main is not a regular file/);
    assert.match(second.outputs.optional_tools, /mcp__context7/);
    assert.ok(JSON.parse(fs.readFileSync(second.outputs.mcp_config, 'utf8')).mcpServers.context7);
    assert.equal(run({ USE_CONTEXT7: 'false', HAS_CONTEXT7_KEY: 'true' }).outputs.context7_status, 'Context7 disabled by the workflow');
    // A PR retargeted after validation stops the bundle.
    const retargeted = run({ expectFailure: true, BASE_REF: 'release' });
    assert.notEqual(retargeted.status, 0);
    assert.match(retargeted.text, /retargeted from release to main/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// ---- Bundle helpers (index and artifact extraction), run from the workflow text ----
const helperSource = bundleRun.match(/helpers="\$RUNNER_TEMP\/claude-review-bundle\.py"\ncat > "\$helpers" << 'PY'\n([\s\S]*?)\nPY\n/)[1];
function helperDir() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'review-helpers-'));
  fs.writeFileSync(path.join(dir, 'claude_review_bundle.py'), helperSource);
  return dir;
}

test('bundle index: renames, binary files, exclusions and paths with tabs and newlines', { skip }, () => {
  const dir = helperDir();
  try {
    const repoDir = path.join(dir, 'repo'); fs.mkdirSync(repoDir);
    const g = (...args) => { const r = spawnSync('git', args, { cwd: repoDir, encoding: 'utf8', env: { ...process.env, HOME: dir, GIT_CONFIG_NOSYSTEM: '1' } }); assert.equal(r.status, 0, r.stderr); return r.stdout.trim(); };
    g('init', '-q'); g('config', 'user.email', 'a@b'); g('config', 'user.name', 't');
    fs.writeFileSync(path.join(repoDir, 'old.txt'), 'a\nb\nc\nd\ne\n');
    fs.writeFileSync(path.join(repoDir, 'keep.txt'), 'x\n');
    g('add', '--', 'old.txt', 'keep.txt'); g('commit', '-qm', 'one');
    const base = g('rev-parse', 'HEAD');
    g('mv', 'old.txt', 'new.txt'); fs.appendFileSync(path.join(repoDir, 'new.txt'), 'f\n');
    // Windows cannot create a file name with a tab or a newline.
    const odd = process.platform === 'win32' ? 'plain-name.md' : 'tab\there\nnewline.md';
    fs.writeFileSync(path.join(repoDir, odd), 'odd\n');
    fs.writeFileSync(path.join(repoDir, 'bin.dat'), Buffer.from([0, 1, 2]));
    fs.writeFileSync(path.join(repoDir, 'package-lock.json'), '{}\n');
    g('add', '--', 'new.txt', odd, 'bin.dat', 'package-lock.json'); g('commit', '-qm', 'two');
    const head = g('rev-parse', 'HEAD');
    const out = path.join(dir, 'files.json');
    const r = spawnSync(python, ['-I', path.join(dir, 'claude_review_bundle.py'), 'index', base, head, out],
      { cwd: repoDir, encoding: 'utf8', env: { ...process.env, REVIEW_EXCLUDE_GLOBS: 'package-lock.json\n*.min.js' } });
    assert.equal(r.status, 0, r.stderr);
    assert.equal(r.stdout.trim(), '4 1');
    const files = JSON.parse(fs.readFileSync(out, 'utf8'));
    const byPath = Object.fromEntries(files.map(f => [f.path, f]));
    assert.match(byPath['new.txt'].status, /^R/);
    assert.equal(byPath['new.txt'].old_path, 'old.txt');
    assert.equal(byPath[odd].status, 'A', 'a path with a tab and a newline survives intact');
    assert.equal(byPath['bin.dat'].added, null, 'binary files have no line counts');
    assert.equal(byPath['package-lock.json'].excluded, true);
    assert.equal(byPath['new.txt'].excluded, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('artifact extraction: allowed types only, size caps, traversal and name collisions', { skip }, () => {
  const dir = helperDir();
  try {
    // Build a zip with Python's zipfile so the test needs no extra packages.
    const script = `
import io, json, os, sys, zipfile
sys.path.insert(0, ${JSON.stringify(dir)})
import claude_review_bundle as b
buf = io.BytesIO()
with zipfile.ZipFile(buf, 'w') as z:
    z.writestr('ui smoke.log', 'first')
    z.writestr('ui_smoke.log', 'second')
    z.writestr('../../escape.txt', 'up')
    z.writestr('/abs/path.json', '{}')
    z.writestr('shot.png', b'png')
    z.writestr('tool.sh', 'echo no')
    z.writestr('huge.txt', 'x' * (b.MAX_FILE + 1))
    z.writestr('dir.txt', 'a file first')
    z.writestr('dir.txt/inner.log', 'needs dir.txt to be a folder')
state = b.new_state()
root = os.path.join(${JSON.stringify(dir)}, 'artifacts', '1-art')
b.extract_archive(buf.getvalue(), root, 'run 1, artifact art', state)
b.extract_archive(buf.getvalue(), root, 'run 1, artifact art', state)
files = sorted(os.path.relpath(os.path.join(d, f), root).replace(os.sep, '/') for d, _, fs in os.walk(root) for f in fs)
print(json.dumps({'files': files, 'renamed': state['renamed'], 'skipped': state['skipped'], 'total': state['total']}))
`;
    const r = spawnSync(python, ['-I', '-c', script], { encoding: 'utf8' });
    assert.equal(r.status, 0, r.stderr);
    const result = JSON.parse(r.stdout);
    assert.deepEqual(result.files, ['abs/path.json', 'abs/path-2.json', 'dir.txt', 'dir-2.txt', 'escape.txt', 'escape-2.txt', 'shot.png', 'shot-2.png',
      'ui_smoke-2.log', 'ui_smoke-3.log', 'ui_smoke-4.log', 'ui_smoke.log'].sort());
    assert.ok(result.renamed.some(line => line.includes("'ui_smoke.log' saved as ui_smoke-2.log")), 'collisions are reported');
    assert.ok(result.skipped.some(line => line.includes("'tool.sh' is not a text")), 'other file types are skipped');
    assert.ok(result.skipped.some(line => line.includes("'huge.txt' is over the size cap")), 'oversize files are skipped');
    assert.ok(!fs.existsSync(path.join(dir, 'escape.txt')), 'no file escapes the artifact folder');
    assert.ok(result.skipped.some(line => line.includes("'dir.txt/inner.log' conflicts with another file or folder")),
      'a file-versus-folder conflict is skipped and reported, not fatal');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// ---- Check step: the transcript must show a real diff of the expected commit pair ----
test('check step requires a transcript with a successful patch diff of the merge base and head', { skip: skipValidate }, () => {
  const check = steps.find(step => step.id === 'check');
  const base = 'c'.repeat(40); const head = 'd'.repeat(40);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'review-check-'));
  try {
    const posted = path.join(dir, 'posted.md');
    fs.writeFileSync(path.join(dir, 'gh'), `#!/usr/bin/env bash
case "$*" in
  *pulls/*) echo "$FAKE_LIVE_HEAD" ;;
  "pr comment"*) cp "\${@: -1}" '${posted}' ;;
esac
`, { mode: 0o755 });
    const patch = 'diff --git a/a.js b/a.js\n--- a/a.js\n+++ b/a.js\n@@ -1 +1 @@\n-x\n+y\n';
    const transcript = (command, isError = false, content = patch) => JSON.stringify([
      { type: 'assistant', message: { content: [{ type: 'tool_use', id: 't1', name: 'Bash', input: { command } }] } },
      { type: 'user', message: { content: [{ type: 'tool_result', tool_use_id: 't1', is_error: isError, content }] } },
    ]);
    const run = (execution, liveHead = head) => {
      const output = path.join(dir, 'out'); fs.writeFileSync(output, '');
      let file = '';
      if (execution !== null) { file = path.join(dir, 'exec.json'); fs.writeFileSync(file, execution); }
      const result = spawnSync('bash', ['-c', check.run], { encoding: 'utf8', env: { PATH: `${dir}:${process.env.PATH}`,
        GITHUB_OUTPUT: output, RUNNER_TEMP: dir, GITHUB_REPOSITORY: 'o/r', PR_NUMBER: '1', FILES_REVIEWABLE: '3',
        MERGE_BASE: base, HEAD_SHA: head, EXECUTION_FILE: file, FAKE_LIVE_HEAD: liveHead,
        RESULT: JSON.stringify({ diff_read: true, files_reviewed: 3, findings_posted: 0, summary_markdown: 'ok' }) } });
      return { status: result.status, out: fs.readFileSync(output, 'utf8') };
    };
    assert.equal(run(transcript(`git diff --no-ext-diff -M ${base} ${head} -- a.js`)).status, 0);
    assert.match(fs.readFileSync(posted, 'utf8'), new RegExp(`Claude review of \`${head}\``));
    assert.doesNotMatch(fs.readFileSync(posted, 'utf8'), /has since moved/);
    // Array-shaped tool results count too, and a moved PR head is noted but still posted.
    const arrayResult = transcript(`git diff ${base} ${head}`, false, [{ type: 'text', text: patch }]);
    assert.equal(run(arrayResult, 'e'.repeat(40)).status, 0);
    assert.match(fs.readFileSync(posted, 'utf8'), new RegExp(`the PR head has since moved to \`${'e'.repeat(40)}\``));
    assert.equal(run(transcript(`git diff --no-ext-diff -M ${base.slice(0, 10)} ${head.slice(0, 12)} -- "a b.js"`)).status, 0);
    for (const bad of [null, '', transcript(`git diff --stat ${base} ${head}`), transcript('git diff -- a.js'),
      transcript(`git diff --name-only ${base} ${head}`), transcript(`git diff ${base} ${head}`, true),
      transcript(`git log -p ${base}..${head}`), transcript(`git diff ${base} HEAD -- a.js`),
      transcript(`git diff --raw ${base} ${head}`), transcript(`git diff --compact-summary ${base} ${head}`),
      transcript(`git diff ${base} ${head} -- missing.js`, false, '')]) {
      const result = run(bad);
      assert.equal(result.status, 1, `should fail for ${String(bad).slice(0, 120)}`);
      assert.match(result.out, /reason=/);
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('PR-Agent: every /review shares one group; the automatic /improve has its own job', () => {
  const wf = YAML.parse(fs.readFileSync(path.resolve(__dirname, '../.github/workflows/pr-agent-reusable.yml'), 'utf8'));
  const { review, improve } = wf.jobs;
  assert.equal(review.concurrency.group, 'pr-agent-${{ needs.validate.outputs.pr_number }}-${{ needs.validate.outputs.tool }}');
  assert.equal(improve.concurrency.group, 'pr-agent-${{ needs.validate.outputs.pr_number }}-improve');
  const reviewStep = review.steps.find((s) => String(s.uses || '').startsWith('docker://'));
  assert.equal(reviewStep.env.GITHUB_ACTION_CONFIG__AUTO_IMPROVE, 'false');
  const improveStep = improve.steps[0];
  assert.equal(improveStep.uses, reviewStep.uses, 'both jobs use the same pinned image');
  assert.equal(improveStep.env.GITHUB_ACTION_CONFIG__AUTO_REVIEW, 'false');
  assert.equal(improveStep.env.GITHUB_ACTION_CONFIG__HANDLE_PUSH_TRIGGER, 'false');
  assert.deepEqual(improve.env, review.env);
  assert.match(improve.if, /github\.event\.action != 'synchronize'/);
  assert.match(review.if, /github\.event\.action == 'synchronize' && inputs\.review-on-push/,
    'a disabled push review must not join (and cancel) the review group');
});

test('Claude Review: the host-wide AppArmor setting is relaxed only on GitHub-hosted runners', () => {
  const wf = YAML.parse(fs.readFileSync(workflowFile, 'utf8'));
  const step = wf.jobs.review.steps.find((s) => s.id === 'sandbox');
  assert.equal(step.env.RUNNER_KIND, '${{ runner.environment }}');
  const probe = step.run.indexOf('! bwrap --unshare-user');
  const guard = step.run.indexOf('"$RUNNER_KIND" != github-hosted');
  assert.ok(probe > 0 && probe < guard, 'a working bubblewrap (e.g. AppArmor profile) is accepted first');
  assert.ok(guard < step.run.indexOf('sudo sysctl -w'), 'self-hosted check comes before the sysctl change');
});

// macOS runs this suite with bash 3.2: no mapfile or readarray, and an empty array is unbound under set -u.
test('bundle step runs on bash 3.2', () => {
  const run = steps.find(step => step.id === 'bundle').run;
  assert.doesNotMatch(run, /\b(mapfile|readarray)\b/);
  // Every expansion of the list is the guarded form ${list[@]+"${list[@]}"}.
  const expansions = run.split('"${instruction_paths[@]}"').length - 1;
  const guarded = run.split('${instruction_paths[@]+"${instruction_paths[@]}"}').length - 1;
  assert.ok(expansions > 0);
  assert.equal(guarded, expansions);
});
