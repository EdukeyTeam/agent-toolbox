# AI pull request review

This repository reviews its pull requests with two AI reviewers. Both are reusable GitHub Actions workflows that any repository can call:

- **Claude Review**: [`claude-review-reusable.yml`](../.github/workflows/claude-review-reusable.yml). Claude Code works as a read-only reviewer with your Claude subscription.
  - It checks out the pull request with full history and diffs the changed files.
  - It verifies each finding against the surrounding code, reads CI results for the reviewed commit and checks documentation.
  - It posts inline comments and one summary.
- **PR-Agent**: [`pr-agent-reusable.yml`](../.github/workflows/pr-agent-reusable.yml). The open-source [PR-Agent](https://github.com/The-PR-Agent/pr-agent) uses any model on [OpenRouter](https://openrouter.ai) (GPT-6.2 Sol by default).
  - `/review` runs when a pull request is opened; comment `/review` to review again after fixes, and `/improve` for code suggestions.
  - `/describe` and `/ask` run when a maintainer comments the command.

Both read your review rules from `REVIEW.md` on the default branch. Neither one approves, merges, pushes or edits the pull request.

## Two ways to use it

1. **Direct: copy a self-contained workflow.** Copy the review logic into your own repository as one workflow file and adapt it. This is the simplest version to read and to explain, and nothing outside your repository runs. You update it by hand.
2. **Reusable: call this repository's workflow, pinned by SHA.** Your repository keeps a short caller of about 30 lines. Review logic, security fixes and tests live in one place, and you update by changing one commit SHA. The rest of this page describes this way.

A company can fork this repository to host its own reusable workflows, review defaults, skills and plugins, and point its other repositories at the fork. The fork's maintainers review and pin upstream changes; the other repositories pin the fork.

## Claude Review

### Minimal caller

Store a token from `claude setup-token` as the Actions secret `CLAUDE_CODE_OAUTH_TOKEN`, then add `.github/workflows/claude-review.yml`:

```yaml
name: Claude Review

on:
  pull_request:
    types: [opened, reopened, ready_for_review]
  issue_comment:
    types: [created]

permissions: {}

jobs:
  claude-review:
    if: >-
      github.event.sender.type != 'Bot' &&
      (github.event_name == 'pull_request' || github.event.issue.pull_request)
    permissions:
      contents: read
      pull-requests: write
      actions: read
      checks: read
      statuses: read
    uses: EdukeyTeam/agent-toolbox/.github/workflows/claude-review-reusable.yml@<full-commit-sha> # v1
    secrets:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
```

A review starts when a pull request is opened, reopened or marked ready for review. To request a fresh review after new commits, comment exactly `@claude review`. Only users with write access can trigger one.

### Full caller

```yaml
    uses: EdukeyTeam/agent-toolbox/.github/workflows/claude-review-reusable.yml@<full-commit-sha> # v1
    with:
      model: ${{ vars.CLAUDE_REVIEW_MODEL }}   # empty keeps the default
      fallback-model: claude-sonnet-5   # one model ID
      effort: high
      max-turns: '80'
      timeout-minutes: '30'
      max-findings: '10'
      max-nits: '3'
      review-rules-path: REVIEW.md
      extra-instructions: Pay special attention to database migrations.
      docs-domains: |
        code.claude.com
        docs.github.com
        developer.mozilla.org
        nodejs.org
      web-search: true
      context7: true
      artifact-names: |
        playwright-test-results
      exclude-globs: |
        package-lock.json
        *.min.js
      trigger-phrase: '@claude review'
      runs-on: ubuntu-latest
    secrets:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
      CONTEXT7_API_KEY: ${{ secrets.CONTEXT7_API_KEY }}
```

### Inputs

Every input is optional. A wrong value fails the run with a clear error before any secret is used.

| Input | Default | Purpose |
| --- | --- | --- |
| `model` | `claude-opus-5-5` | Claude model ID. An empty value means the default. |
| `fallback-model` | empty | One Claude model ID to use when the model is unavailable. |
| `effort` | `high` | `low`, `medium`, `high`, `xhigh` or `max`. |
| `max-turns` | `80` | Maximum agent turns for one review (1 to 999). |
| `timeout-minutes` | `30` | Review job timeout (20 to 360). The Claude step gets 10 minutes less: a reserve for checkout, setup and the failure comment, so a hung session fails visibly. |
| `max-findings` | `10` | Maximum findings (1 to 50). Lower caps in your rules file win. |
| `max-nits` | `3` | Maximum Nit findings (0 to `max-findings`). |
| `review-rules-path` | `REVIEW.md` | Your rules file, always read from the default branch. |
| `extra-instructions` | empty | Your own instructions, added to the prompt as trusted text (up to 4,000 characters). |
| `docs-domains` | Claude, Anthropic, GitHub and MDN documentation | Documentation hosts Claude may fetch, one per line. |
| `web-search` | `true` | Allow web search. |
| `context7` | `true` | Use the hosted [Context7](https://context7.com) documentation server. It needs the `CONTEXT7_API_KEY` secret: anonymous requests fail with quota errors, so without a key the server is not configured and the summary says "Context7 unavailable (no API key)". |
| `artifact-names` | empty | CI artifacts to give Claude, one name or glob per line. Only completed runs for the reviewed commit are used. Files are size-capped, and only text, log, JSON, XML, HTML, PNG and JPEG files are kept. |
| `exclude-globs` | Lockfiles, logs, fixtures, snapshots, minified files, source maps | Changed files that are listed but not diffed by default. |
| `trigger-phrase` | `@claude review` | The exact comment that requests a review: up to 8 words of letters, digits and `@/#:._-`. |
| `runs-on` | `ubuntu-latest` | Runner label. A self-hosted runner needs bash, git, jq, python3, the GitHub CLI and passwordless `sudo apt-get`, because bubblewrap and socat are installed for the Bash sandbox. The job changes the host-wide `kernel.apparmor_restrict_unprivileged_userns` only on GitHub-hosted runners. The job first checks whether bubblewrap already works. On a self-hosted host where it does not (Ubuntu 24.04+ restricts it), the job fails until you prepare the host once: an AppArmor profile that allows user namespaces for `/usr/bin/bwrap`, or the sysctl set to 0. Prefer ephemeral self-hosted runners. |

Secrets: `CLAUDE_CODE_OAUTH_TOKEN` (required) and `CONTEXT7_API_KEY` (optional, but required for Context7 documentation lookups).

Permissions for the calling job: `contents: read`, `pull-requests: write`, `actions: read`, `checks: read`, `statuses: read`. The reusable workflow can only narrow them.

### Trust model

The review is designed so that no pull request code ever runs next to your Claude token:

- **Which pull requests.** Only open, non-draft pull requests from branches of the same repository that target the default branch and were opened by a human. Pull requests from forks are skipped.
- **Nothing is executed.** Claude reads files, queries git and reads CI results. It cannot install dependencies or run tests, builds or scripts. Execution evidence comes only from your existing CI.
- **Positive allowlist.** A guard hook checks every Bash call. It allows exactly one plain `git diff`, `log`, `show`, `ls-files` or `merge-base` command, or `gh pr view`, `gh pr checks` or `gh run view`. It refuses:
  - pipes, redirections, `;`, `&&`, `$`, globs and any other shell syntax;
  - environment prefixes, wrappers and every other command;
  - git options that read or write arbitrary files, including abbreviated, clustered or quoted spellings.
  The guard fails closed. Claude runs in `--permission-mode default` with a matching allowlist and deny list. File edits are denied, and reads outside the working directories are blocked.
- **No symlinks.** Every symbolic link in the pull request's working tree is removed before Claude starts, and trusted files from the default branch are written as regular files only. Claude reviews links with `git show`.
- **Your repository's Claude settings are not loaded.** The session uses `--setting-sources user`, so a `.claude/settings.json` in the repository cannot add allow rules, hooks or MCP servers. The root `CLAUDE.md` and `AGENTS.md`, nested instruction files and your rules file all come from the default branch. Claude reads them as trusted guidance; the pull request's versions are reviewed as content.
- **Scoped tokens.** Claude gets the workflow's own `GITHUB_TOKEN`, limited to the permissions above. The summary comment is posted by the workflow, not by Claude.
- **Visible failures.** If Claude cannot read the diff, or the review does not complete, the workflow fails and posts a short "Claude review failed" comment with a link to the run.

Pull request titles, descriptions, comments, CI logs and web pages are treated as untrusted data, but prompt injection cannot be ruled out completely. Grant only the permissions listed above.

**Who is trusted.** Collaborators with write access to the repository are trusted. A pull request from a branch of the same repository runs the workflow files from that branch, so such a collaborator could change the caller and use the secrets. They could do the same by pushing any workflow, so the review adds no new exposure. Pull requests from forks never receive secrets and are skipped. To review contributions from people you do not trust, use a `pull_request_target` caller pinned to a reviewed commit, or a GitHub environment with required reviewers that holds the secrets.

## PR-Agent

### Minimal caller

Store an [OpenRouter API key](https://openrouter.ai/settings/keys) as the Actions secret `OPENROUTER_API_KEY`, then add `.github/workflows/pr-agent-review.yml`:

```yaml
name: PR-Agent Review

on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
  issue_comment:
    types: [created]

permissions: {}

jobs:
  pr-agent:
    if: github.event.sender.type != 'Bot'
    permissions:
      contents: read
      issues: write
      pull-requests: write
    uses: EdukeyTeam/agent-toolbox/.github/workflows/pr-agent-reusable.yml@<full-commit-sha> # v1
    secrets:
      OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
```

For a manual run, add a `workflow_dispatch` trigger with `pr_number` and `tool` inputs, and pass them as `dispatch-pr-number` and `dispatch-tool`. This repository's [caller](../.github/workflows/pr-agent-openrouter-review.yml) shows how.

### Inputs

| Input | Default | Purpose |
| --- | --- | --- |
| `model` | `openai/gpt-6.2-sol` | OpenRouter model ID, without the `openrouter/` prefix. An empty value means the default. |
| `fallback-models` | empty | Comma-separated OpenRouter model IDs to try when the model fails. |
| `reasoning-effort` | `high` | `none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max`. |
| `max-tokens` | `250000` | Input token budget per model call (1,000 to 1,050,000). GPT-6.2 Sol costs twice as much per input token, and 1.5 times as much per output token, for a whole request above 272,000 input tokens, so the default stays under that line. Larger pull requests are reviewed in chunks. |
| `ai-timeout` | `600` | Seconds per model call (30 to 3,600). High reasoning is slow. |
| `timeout-minutes` | `60` | Job timeout (10 to 360). |
| `num-max-findings` | `5` | Maximum review findings (1 to 50). |
| `auto-review` | `true` | Run `/review` when a pull request is opened, reopened or marked ready. |
| `auto-improve` | `false` | Run `/improve` at the same points. |
| `review-on-push` | `false` | Run `/review` again on every push. Off by default: re-reviewing every fix push did not converge. |
| `describe-edits-pr` | `false` | When false, `/describe` posts its description as a comment and leaves your PR title and description alone. Set it to true to let `/describe` rewrite them. |
| `extra-instructions` | empty | Your own instructions for `/review` and `/improve` (up to 4,000 characters). |
| `repo-context-files` | `[["AGENTS.md","CLAUDE.md"],["REVIEW.md"]]` | JSON list of instruction files read from the default branch; an inner list means "the first of these that exists". |
| `dispatch-pr-number`, `dispatch-tool` | empty, `review` | Only for manual runs, as above. |

Secret: `OPENROUTER_API_KEY` (required). Permissions for the calling job: `contents: read`, `issues: write`, `pull-requests: write`.

PR-Agent never checks out or runs pull request code: it reads the diff through the GitHub API. The review comments include the model, token counts and the cost that OpenRouter reports.

## Switch the model without editing YAML

The reusable workflows do not read repository variables themselves. A caller can pass one, and an empty value keeps the default:

```yaml
    with:
      model: ${{ vars.CLAUDE_REVIEW_MODEL }}   # Claude Review
```

```yaml
    with:
      model: ${{ vars.PR_AGENT_OPENROUTER_MODEL }}        # PR-Agent
```

Set or clear the variable under **Settings > Secrets and variables > Actions > Variables**. The next review uses it.

## Pin and update

Always pin a reusable workflow to a full commit SHA, with the release tag as a comment:

```yaml
uses: EdukeyTeam/agent-toolbox/.github/workflows/claude-review-reusable.yml@<full-commit-sha> # v1
```

A tag or branch name can be moved later; a commit SHA cannot. The workflows pin the actions and container images they use by SHA or digest too, so a pinned SHA fixes the whole review.

To update:

1. Read the changes in this repository since your pinned commit, especially to the reusable workflow files.
2. Resolve the new commit with `gh api repos/EdukeyTeam/agent-toolbox/commits/<tag-or-branch> --jq .sha`.
3. Replace the SHA in your callers and open a pull request. The reviews of that pull request are the first test of the new version.

If you use a fork, point `uses:` at your fork and pin its commit SHA in the same way. Inside the repository that holds the workflows, call them by their local path, as this repository's own callers do: `./.github/workflows/claude-review-reusable.yml` and `./.github/workflows/pr-agent-reusable.yml`.
