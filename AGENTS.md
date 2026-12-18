# Edukey Agent Toolbox

This public repository contains skills created by [Edukey](https://edukey.ai) for its course participants, clients, and anyone else using AI agents. The first collection serves developers; business skills will follow. We plan to package useful collections as agent plugins so people can install several skills together. Keep every contribution generic enough to share publicly and useful across supported agents and operating systems.

The [README](README.md) is for people discovering and installing the toolbox. Keep its skill list and install examples accurate when adding or renaming skills. This file guides agents contributing to the repository.

## Skills

- Put each skill in `skills/<name>/SKILL.md`. The folder name and the YAML frontmatter `name` must match. Include a `description` that makes clear when an agent should use the skill.
- Keep scripts and occasional reference material beside the skill in `scripts/` and `references/`. Instructions needed on every run belong in `SKILL.md`; one-time setup belongs in a referenced file.
- Add only skills we authored. Install third-party skills from their original source instead of copying them here. An authored skill may bundle an adapted upstream code library when its license permits this; pin its provenance, document changes and preserve all required licenses and notices. This does not permit copying a third-party skill.
- Do not include secrets, client-specific information, private repository paths, or machine-specific assumptions in public skills.
- Edit the source in this repository, then reinstall or update the skill. Do not patch an installed `.agents/skills/` or `.claude/skills/` copy.
- `skills/` is also the source for the Codex, Claude and Copilot plugin bundles. Do not copy skill folders into plugin-specific directories. Codex and Copilot reuse the root `plugin.json`; Codex discovers the toolbox through `.agents/plugins/marketplace.json`. Keep the root `plugin.json`, Claude `.claude-plugin/plugin.json`, and both marketplace entries consistent when changing the plugin name, version, description, author or repository.

## Changes and checks

- Work on a branch and open a pull request. Do not push skill changes directly to `main`. Get human and AI review before merging a skill change. Review rules for human and AI reviewers are in [REVIEW.md](REVIEW.md).
- Every new skill is checked by the repository-wide structure test. Add focused automated tests for its scripts and other testable behavior, including regression cases for bugs. For a skill with no executable behavior, describe a realistic manual trial in the pull request.
- Put Node tests in `tests/` with a `.test.cjs` or `.test.js` suffix. Run `npm ci` and `npm test` locally. The [Node test workflow](.github/workflows/test-skills.yml) discovers these tests automatically. Separate validation workflows use built-in `paths` filters on pull requests and pushes to `main`; update their input patterns when adding runtime/test dependencies. The legacy Python and native workflows run on Linux and Windows by default; their macOS jobs are opt-in because macOS minutes cost ten times the Linux rate: start the workflow manually with `include_macos`, or set the repository variable `TEST_MACOS` to `true` while macOS coverage is needed. See [CI scope](docs/ci.md).
- If a new skill needs tests in another language or an extra setup step, update the workflow in the same pull request so CI actually runs them. Check the workflow result before merging.
- The Claude ZIP builder discovers all `skills/*/SKILL.md` folders. The [plugin workflow](.github/workflows/test-plugin.yml) builds and checks that ZIP when skill or plugin payload dependencies change; update the builder and its checks if the skill layout changes.

## Native releases

The `legacy-codebase-workflows` skill installs a prebuilt native mapper from a pinned GitHub release. A pin without a published release breaks every install of the skill. This applies to every change to `src/legacy-repo-map/`, to the pins in `skills/legacy-codebase-workflows/tool-distribution.json`, and to any release input listed in `scripts/check-legacy-release.py`.

- **Before a version bump:** run `python3 scripts/legacy-release.py status`. If the pinned release is missing or the last release run on `main` failed, fix that first instead of stacking another bump.
- **Before merging:** a pull request that pins a release which is not published yet runs "Release legacy native tools" on Linux, Windows and macOS. Do not merge while a `build` job is pending or failed.
- **After merging:** wait for the "Release legacy native tools" run on `main`, then run `python3 scripts/legacy-release.py status` again and confirm that it exits 0 before you report the work as done. A failed run comes before any other work. Recovery is described in [docs/ci.md](docs/ci.md#automatic-native-releases).
