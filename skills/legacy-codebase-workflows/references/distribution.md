# Binary delivery, local readiness and platform limits

The native Rust mapper is the default repository-map path. Read this for delivery limits or release publishing; follow [native setup](setup.md#native-binary) for status/install. Source installation, program installation and local readiness are separate states.

## What is available now

This skill installation includes source/scripts, a pinned `tool-distribution.json` and the standard-library `scripts/setup_native.py` installer, not executables. The policy names release `legacy-tools-v0.4.0` in `EdukeyTeam/agent-toolbox`, native version 0.4.0 and reference contract `repo_map.py 1.3.0`. The installer reads the policy immediately; agents do not need release discovery or a “latest” search. Local status does not check GitHub publication: a missing package calls for the pinned prebuilt install, which requires no Rust compiler.

The [native test workflow](https://github.com/EdukeyTeam/agent-toolbox/actions/workflows/test-native.yml) builds both programs and retains platform artifacts for 14 days. Updated artifacts also contain a per-platform `legacy-tools-release.json` with source commit, archive/file hashes and notices. See [native setup](setup.md#native-binary) for `status`, release `install`, `--from-ci` and local artifact commands. Historical 0.1.0 artifacts cannot satisfy this new contract. A CI run's source SHA must be supplied explicitly and its success is checked before download.

| Pinned build platform | Archive/program | Boundaries |
| --- | --- | --- |
| Windows x86-64 | `legacy-repo-map-windows-x86_64.zip` / `legacy-repo-map.exe` | Windows 10+ and documented VC runtime; unsigned. |
| Linux x86-64 | `legacy-repo-map-linux-x86_64.tar.gz` / `legacy-repo-map` | Includes WSL Linux; distro/libc compatibility must be established separately. |
| macOS arm64 | `legacy-repo-map-macos-arm64.tar.gz` / `legacy-repo-map` | Runner execution is not Gatekeeper/notarization validation. |

Use the executing environment's OS/architecture: WSL selects Linux, not Windows. Do not promise Windows ARM64, Linux ARM64, Intel macOS or Alpine/musl compatibility without corresponding builds and consumer tests. The reference bundle uses the same platform suffixes. Preserve archive executable modes and adjacent notices.

## Versioned publishing and updates

Keep evolving binaries out of Git source history. The maintainer workflow `.github/workflows/release-legacy-tools.yml` builds/tests all three platforms, preserves notices, prepares indexes with `scripts/create-legacy-release-manifest.py`, verifies common source provenance and publishes the resulting archives/index/checksums as versioned [GitHub Release assets](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases). Every main push checks the pinned release and, if absent, builds and publishes it in that same run with the default `GITHUB_TOKEN`. All three platforms must pass before a missing tag is created at the matching main source commit. Existing published releases are successful no-ops; tags and assets are never overwritten. PRs run a fast version/contract check and native build verification without publication. A pull request that pins a release which is not published yet also runs this release build on all three platforms, so a failing build is seen before the pin reaches `main`; nothing is published from a pull request. Release inputs require increased matching Cargo package/lock and policy versions, with agreeing Rust/Python source contracts and documentation pins. See [CI scope](https://github.com/EdukeyTeam/agent-toolbox/blob/main/docs/ci.md#automatic-native-releases) for the release-input boundary and manual recovery on main; `publish_release: false` still prepares artifacts only. A successful PR build does not publish a release, merge a PR or install tools across a fleet.

The installed policy pins the release tag, versions, supported platforms and archive names. The release index provides the immutable reviewed source SHA and final archive/package hashes. Checksums fetched from the same GitHub release detect corruption and mismatch; they are not a code-signing identity or an independent supply-chain attestation. Setup verifies before extraction, rejects unsafe archive members, bounds downloads and smoke-tests the staged executable before replacing an existing version/platform.

Updating the skill updates its pinned contract. Run explicit setup to install the new version; ordinary mapping never downloads, upgrades or resolves “latest.” Retain old version directories for rollback. The installer does not edit the repository, global PATH, shell security settings or installed instructions. No binaries enter Git history.

### Changing the native tools

Whoever changes a release input owns the release until it is published. The commands below run from the repository checkout, which has `scripts/legacy-release.py`; an installed skill does not.

1. Before bumping the version, run `python3 scripts/legacy-release.py status`. If the pinned release is missing or the last release run on `main` failed, fix that first instead of stacking another bump.
2. Change the source and bump `Cargo.toml`, `Cargo.lock` and `tool-distribution.json` together with the documentation pins. `python3 scripts/check-legacy-release.py --base origin/main` must pass.
3. On the pull request, wait for the "Release legacy native tools" run. When the pull request pins a release that is not published yet, its three `build` jobs run the same steps as on `main`. Merge only when they pass.
4. After merging, wait for that workflow's run on `main`, then run `python3 scripts/legacy-release.py status` until it exits 0. Until then the skill cannot be installed anywhere. The command answers with what is wrong: the release is missing or incomplete, the run is still running, or the run failed.

For a local maintainer smoke check, package the current platform with the existing build helper, then generate an index outside the source checkout:

```bash
python scripts/create-legacy-release-manifest.py prepare --artifact-dir /path/to/build-output --output-dir /path/to/indexed-artifact --source-commit <full-source-sha>
```

Use `--source-dirty` only for explicitly local uncommitted builds. A direct native package directory containing `BUILD-INFO.json` and notices can use `--package-dir` instead of `--artifact-dir`. Final release aggregation rejects dirty source indexes, mismatched source commits, duplicate/missing platforms and archive checksum mismatches.

## Readiness belongs to the machine

Do not mutate shared `SKILL.md` to say “To do” or “Ready”: that state differs across machines and is lost on reinstall. `setup_native.py status` reports `ready` (exit 0, `next_action: run`), `needs-setup` for a missing or invalid local package (exit 1, `next_action: install`), or JSON `error` for invalid configuration/unsupported platforms (exit 2). A missing local package is not evidence that the pinned release is unavailable online. Status reads only local policy/cache data and does not download, install or build. It rehashes the whole package, validates the receipt/source contract and probes `--version`; a receipt alone is insufficient. Fresh install also exercises a small grouped/all-definition map. If an invalid package occupies the cache destination, installation requires explicit `--replace`.

Native setup/download errors must be reported verbatim to the user, including the requested URL and HTTP status or network reason. Resolve a transient cause before retrying explicitly. Python fallback requires explicit user acknowledgment, even for platforms without an asset; the installer never invokes it.

For the [Python reference fallback](setup.md#python-fallback), readiness remains separate: `legacy_tools.py info` reports versions but does not prove parser availability. Install the pinned packages in an isolated environment, then run inventory and a small map. Standard-library fallback inventory alone needs no parser setup.

## Signing and consumer execution

**Windows:** unsigned native EXEs can run on a host that permits them. This does not imply friction-free distribution: browser downloads may invoke SmartScreen reputation checks, enterprise policy may block execution, and Smart App Control can apply beyond downloaded files. Signing identifies the publisher and supports reputation continuity but does not guarantee that new releases avoid warnings. See [Microsoft's current guidance](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation). Do not disable these controls, strip download-origin metadata or instruct an agent to click through automatically. If policy blocks an unsigned build, report the exact failure and obtain explicit user acknowledgment before using isolated Python source, or obtain an approved deployment route. Signing infrastructure is optional future distribution work, not a prerequisite for the existing permitted-host test.

**macOS:** the compiled ARM64 tool can be built and run on CI, but that does not establish consumer trust for downloaded software. For broad external delivery, follow [Apple's Developer ID signing guidance](https://developer.apple.com/documentation/xcode/creating-distribution-signed-code-for-the-mac/) and [notarization workflow](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution). Test a quarantined download on a clean consumer Mac before advertising seamless native installation. Until that check exists, label native consumer delivery unverified and offer Python source with explicit user acknowledgment if execution is blocked. Do not disable Gatekeeper or automatically remove quarantine.

**Linux:** there is no common desktop signing gate equivalent to those Windows/macOS checks. Verify checksums and provenance anyway; executable mode, CPU architecture, loader/libc compatibility and local security policy still matter. A Linux CI build does not establish every distribution's compatibility.

## Languages: grammar support versus parity

The native source links pinned existing Tree-sitter grammars and embeds the skill's vendored definition/reference queries. It does not implement each language parser from scratch. Supported query/grammar categories are Java, Python, JavaScript/JSX, TypeScript, TSX, C, C++, C#, Go and Rust. Extension policy is explicit in `src/legacy-repo-map/src/policy.rs`; for example `.h` selects C, and `.pyi`, `.mts`, `.cts` and `.hxx` are not currently symbol-parsed. Descriptors remain inventoried for direct reading.

Tags identify definitions and bare-name references, then adapted Aider/NetworkX PageRank selects captured definitions within a budget; the default renderer groups files and includes enclosing declarations and multiline signatures. The custom logic covers admission, orchestration, ranking and safe output. It cannot resolve types, overloads, imports, reflection or framework wiring into a compiler call graph.

Fixture support for a grammar is not full real-world validation. Additional corpus checks performed on 2026-10-07:

| Corpus category | Parsed files | Definition count, Python / Rust | Result |
| --- | ---: | ---: | --- |
| Java desktop application | 182 | 1586 / 1586 | Map bytes and fingerprints match. |
| TypeScript/TSX application | 416 | 740 / 740 | Map bytes and fingerprints match. |
| Flask 3.1.2, `src/flask` | 24 | 416 / 502 | Both run; map bytes differ. Rust captures 86 additional module assignments. At a sufficient budget it includes every Python-captured definition plus those assignments; compact selection can differ. |
| Mapper's own Rust crate | 6 | 182 / 182 | Map bytes and fingerprints match. |

This is scoped corpus evidence, not a language certification. Python navigation works but reference parity does not; choose the reference implementation when exact reference behavior matters. Other languages retain fixture-level or earlier documented corpus evidence. See [native tooling](native-tooling.md) for historical tests and known differences.

## Token estimates

Retain the named `ceil(Unicode characters / 4)` heuristic as the default budget/statistic. It is a size estimate, not a claim about a model's tokenizer. Exported reports distinguish raw map estimates from whole-report estimates including their headers, and their estimator label states the measured error.

**Measured accuracy.** Maps were counted locally with `tiktoken` 0.9.0 (`o200k_base` and `cl100k_base`) and compared with the heuristic:

| Map | chars/4 | o200k_base | cl100k_base | chars/4 error vs o200k |
| --- | ---: | ---: | ---: | ---: |
| .NET + Angular app, compact, with Allman `{` rows | 8713 | 8838 | 8678 | -1.4% |
| Same app, compact, without `{` rows | 8283 | 7758 | 7598 | +6.8% |
| Same app, grouped | 9303 | 9140 | 8980 | +1.8% |
| This repository (Python, Rust, JavaScript), compact | 32765 | 36943 | 36493 | -11.3% |
| This repository, grouped | 32768 | 37233 | 36849 | -12.0% |

The heuristic differed from `o200k_base` by 1.4% to 12%, in either direction, never more: it undercounts symbol-dense Python/Rust code and overcounts sparse C# headers. The two measured dictionaries agree within 2% on these maps; that does not show how other tokenizers, including Claude's, split identifiers. A regex word/punctuation count was worse (up to +30%). Counting is cheap (`o200k_base` encoded a 131,000-character map in about 33 ms), but adopting it would change selection and both implementations' contract. That error was judged acceptable for context planning, so the heuristic was kept. Claude's tokenizer is not published; its exact count needs Anthropic's online `count_tokens` API, so every offline count, including these, is a proxy. Reopen this only with new measurements, for example a calibration of these maps against `count_tokens`.

GitHub's [`bpe-openai`](https://github.com/github/rust-gems/tree/main/crates/bpe-openai) provides efficient offline counts for named `cl100k_base` and `o200k_base` dictionaries; see [GitHub's introduction](https://github.blog/ai-and-ml/llms/so-many-tokens-so-little-time-introducing-a-faster-more-flexible-byte-pair-tokenizer/). It is a candidate for an optional exact-tokenizer statistic. Do not change selection budgets or claim a binary-size/startup cost without before/after builds and parity checks. A named-tokenizer count still excludes other tokenizers and request-envelope overhead. No tokenizer dependency is added; both implementations retain the same named character-based estimator.
