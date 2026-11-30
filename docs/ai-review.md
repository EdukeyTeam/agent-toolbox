# AI pull request review

This repository ships a reusable GitHub Actions workflow, [`claude-review-reusable.yml`](../.github/workflows/claude-review-reusable.yml). It runs Claude Code as a read-only reviewer on pull requests. Any repository can call it, including your fork of this one.

What a review does:

- Checks out the pull request head with full git history.
- Reads your `REVIEW.md` and `AGENTS.md` (or `CLAUDE.md`) from the default branch.
- Diffs the changed files and verifies each finding against the surrounding code.
- Reads CI results for the reviewed commit and checks documentation (Context7 and an allowlist of documentation sites).
- Posts inline comments and one summary comment.

It never approves, merges, pushes or edits the pull request.

## Set it up

1. Create a Claude token with `claude setup-token` (it uses your Claude subscription). Store it as the Actions secret `CLAUDE_CODE_OAUTH_TOKEN`. Optionally, store a [Context7](https://context7.com) API key as `CONTEXT7_API_KEY` for higher documentation rate limits.
2. Add a `REVIEW.md` to your default branch with your review rules: what counts as Important, what to always check, and what not to report. This repository's [REVIEW.md](../REVIEW.md) is an example. The [Code Review customization guide](https://code.claude.com/docs/en/code-review-customize) explains the format.
3. Add `.github/workflows/claude-review.yml`:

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
      ((github.event_name == 'pull_request' &&
        github.event.pull_request.head.repo.full_name == github.repository &&
        !github.event.pull_request.draft) ||
       (github.event_name == 'issue_comment' && github.event.issue.pull_request &&
        contains(github.event.comment.body, '@claude review')))
    permissions:
      contents: read
      pull-requests: write
      actions: read
      checks: read
      statuses: read
    uses: EdukeyTeam/agent-toolbox/.github/workflows/claude-review-reusable.yml@<full-commit-sha> # v1
    with:
      docs-domains: |
        code.claude.com
        docs.github.com
        developer.mozilla.org
    secrets:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
      CONTEXT7_API_KEY: ${{ secrets.CONTEXT7_API_KEY }}
```

A review starts when a pull request is opened, reopened or marked ready for review. To request a fresh review after new commits, comment exactly `@claude review`. Only users with write access can trigger one.

## Inputs

All inputs are optional strings.

| Input | Default | Purpose |
| --- | --- | --- |
| `docs-domains` | Claude, Anthropic, GitHub and MDN documentation | Documentation hosts Claude may fetch, one per line. Add your stack's documentation sites. |
| `exclude-globs` | Lockfiles, logs, fixtures, snapshots, minified files, source maps | Changed files that are listed but not diffed by default. |
| `artifact-names` | empty | CI artifacts to give Claude, one name or glob per line, for example `playwright-test-results`. Only completed runs for the reviewed commit are used. Files are size-capped, and only text, log, JSON, XML, HTML, PNG and JPEG files are kept. |
| `model` | `claude-opus-5-5` | Claude model ID. |
| `max-turns` | `80` | Maximum agent turns for one review. |

## Permissions and secrets

The calling job must grant `contents: read`, `pull-requests: write`, `actions: read`, `checks: read` and `statuses: read`. The reusable workflow can only narrow these, never widen them. Its validation job uses read access only.

`CLAUDE_CODE_OAUTH_TOKEN` is required and `CONTEXT7_API_KEY` is optional. Pass secrets by name, as in the example, rather than with `secrets: inherit`, so the workflow receives only these two.

## Trust model

The review is designed so that no pull request code ever runs next to your Claude token:

- **Which pull requests are reviewed.** Only open, non-draft pull requests from branches of the same repository that target the default branch and were opened by a human. Pull requests from forks are skipped, because the trusted configuration comes from the default branch.
- **Nothing is executed.** Claude reads files, queries git and reads CI results. It cannot install dependencies or run tests, builds or scripts. Execution evidence comes only from your existing CI.
- **Strict permissions.** Claude runs in `--permission-mode default` with an explicit allowlist:
  - It may read files in the workspace and run read-only `git diff`, `log`, `show`, `ls-files` and `merge-base`.
  - It may run `gh pr view`, `gh pr checks` and `gh run view`, use the inline-comment and CI tools, and fetch the listed documentation sites.
  - Everything else is denied: file edits, interpreters, package managers, `curl`, `gh api`, shell file readers and git options that read or write arbitrary files.
  - A guard hook parses every git command and refuses environment prefixes, wrappers, abbreviated or quoted dangerous options, and redirections. Reads outside the working directories are blocked.
- **Trusted instructions.** The root `.claude/`, `.mcp.json`, `CLAUDE.md` and `AGENTS.md`, every nested instruction file, and `REVIEW.md` come from the default branch. The pull request's versions are reviewed as content, never followed as instructions.
- **Scoped tokens.** Claude gets the workflow's own `GITHUB_TOKEN`, limited to the permissions above. The summary comment is posted by the workflow itself, not by Claude.
- **Visible failures.** If Claude cannot read the diff, or the review does not complete, the workflow fails and posts a short "Claude review failed" comment with a link to the run.

Pull request titles, descriptions, comments, CI logs and web pages are treated as untrusted data, but prompt injection cannot be ruled out completely. Grant only the permissions listed above.

## Pin and update

Always pin the reusable workflow to a full commit SHA, with the release tag as a comment:

```yaml
uses: EdukeyTeam/agent-toolbox/.github/workflows/claude-review-reusable.yml@<full-commit-sha> # v1
```

A tag or branch name can be moved later; a commit SHA cannot. The workflow pins the actions it uses by SHA too, so a pinned SHA fixes the whole review.

To update:

1. Read the changes in this repository since your pinned commit, especially to `claude-review-reusable.yml`.
2. Resolve the new commit with `gh api repos/EdukeyTeam/agent-toolbox/commits/<tag-or-branch> --jq .sha`.
3. Replace the SHA in your caller and open a pull request. The review of that pull request is the first test of the new version.

If you use a fork, point `uses:` at your fork and pin your fork's commit SHA in the same way. Inside the repository that holds the workflow, call it by its local path, `./.github/workflows/claude-review-reusable.yml`, as this repository's own [caller](../.github/workflows/claude-review.yml) does.
