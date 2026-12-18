#!/usr/bin/env python3
"""Plan a build, check a pull request, report the release state, or publish an immutable pinned release. Only main can publish."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

spec = importlib.util.spec_from_file_location("release_check", Path(__file__).with_name("check-legacy-release.py"))
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)
ROOT = contract.ROOT


def api(repository, endpoint, *, data=None, missing=False):
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/{endpoint}",
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                 "Accept": "application/vnd.github+json", "User-Agent": "legacy-tools-release",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if missing and code == 404:
            return None
        raise ValueError(f"GitHub {endpoint} failed with HTTP {code}; refusing to assume absence") from exc


WORKFLOW = "release-legacy-tools.yml"


def complete(policy, release):
    """Raise unless the release is neither a draft nor a prerelease and has every required asset."""
    if release.get("draft") or release.get("prerelease"):
        raise ValueError("an existing draft/prerelease occupies this tag; inspect it for recovery, never overwrite")
    required = {policy["release_manifest"], "SHA256SUMS", *(item["archive"] for item in policy["platforms"].values())}
    available = {asset["name"] for asset in release.get("assets", []) if asset.get("state") == "uploaded"}
    if not required <= available:
        raise ValueError("existing published release lacks required assets; never overwrite it, inspect recovery or bump the version")


def gh_api(repository, endpoint):
    # `status` runs on a developer machine, where gh holds the login and GH_TOKEN is rarely exported.
    result = subprocess.run(["gh", "api", f"repos/{repository}/{endpoint}"], capture_output=True, text=True)
    if result.returncode == 0:
        return json.loads(result.stdout)
    if "HTTP 404" in result.stderr:
        return None
    raise ValueError(f"GitHub {endpoint} failed: {' '.join(result.stderr.split())[:300]}; refusing to assume absence")


def main_source(root, source):
    # Full history is fetched. Do not accept feature-branch/tag dispatches.
    if os.environ.get("GITHUB_REF") != "refs/heads/main" or os.environ.get("GITHUB_EVENT_NAME") not in ("push", "workflow_dispatch"):
        raise ValueError("publication is only allowed from a main push or main workflow_dispatch")
    sha = contract.git(root, "rev-parse", f"{source}^{{commit}}")
    subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/main"], cwd=root, check=True)
    return sha


def tag_source(root, tag, remote):
    local_object = contract.git(root, "rev-parse", f"refs/tags/{tag}")
    if remote["object"]["sha"] != local_object:
        raise ValueError("remote tag changed since checkout; refusing stale tag identity, rerun with freshly fetched tags")
    return main_source(root, f"refs/tags/{tag}")


def plan(root=ROOT, requested=""):
    policy = contract.validate(root)
    if requested and requested != policy["release_tag"]:
        raise ValueError("requested release_tag must match the checked-in distribution policy")
    if policy["repository"] != os.environ["GITHUB_REPOSITORY"]:
        raise ValueError("distribution repository does not match this workflow repository")
    source = main_source(root, "HEAD")
    repository, tag = policy["repository"], policy["release_tag"]
    release = api(repository, f"releases/tags/{tag}", missing=True)
    if release is not None:
        complete(policy, release)
        existing = api(repository, f"git/ref/tags/{tag}")
        source = tag_source(root, tag, existing)
        contract.validate(root, source)
        if contract.changed_inputs(root, source, "HEAD"):
            raise ValueError("release inputs changed after this version was published; bump the pinned version")
        return {"release_tag": tag, "source_commit": source, "build": "false", "reason": "release already published; unchanged"}
    existing = api(repository, f"git/ref/tags/{tag}", missing=True)
    if existing is not None:
        # Peel annotated tags locally; checkout fetched all tag objects.
        source = tag_source(root, tag, existing)
        contract.validate(root, source)
        if contract.changed_inputs(root, source, "HEAD"):
            raise ValueError("existing tag has different release inputs; never move it, bump the pinned version")
    return {"release_tag": tag, "source_commit": source, "build": "true", "reason": "pinned release is missing"}


def plan_pull_request(root=ROOT):
    # A pull request gets the same build as main when the release it pins is missing, so a
    # failing build is seen before the pin reaches main. It reads and selects; it never mutates.
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request" or not os.environ.get("GITHUB_REF", "").startswith("refs/pull/"):
        raise ValueError("pull-request planning is only allowed for pull_request events")
    policy = contract.validate(root)
    tag = policy["release_tag"]
    if policy["repository"] != os.environ["GITHUB_REPOSITORY"]:
        # A pull request inside a fork cannot release, so nothing is checked there.
        return {"release_tag": tag, "source_commit": "", "build": "false", "reason": "pull request is not in the distribution repository"}
    source = contract.git(root, "rev-parse", "HEAD^{commit}")
    release = api(policy["repository"], f"releases/tags/{tag}", missing=True)
    if release is not None:
        complete(policy, release)
        return {"release_tag": tag, "source_commit": source, "build": "false", "reason": "release already published"}
    return {"release_tag": tag, "source_commit": source, "build": "true", "reason": "pinned release is missing on this pull request"}


def status(root=ROOT):
    """Read-only answer for whoever changes a pin: is its release complete, and how did the last release run on main end?"""
    policy = contract.validate(root)
    tag = policy["release_tag"]
    result = {"release_tag": tag, "ok": False}
    # Both answers are reported, so a missing release comes with the run that should have published it.
    # The branch filter alone also matches pull requests from a branch called main, such as a fork's.
    runs = gh_api(policy["repository"], f"actions/workflows/{WORKFLOW}/runs?branch=main&per_page=30") or {}
    last = next((run for run in runs.get("workflow_runs") or [] if run.get("event") in ("push", "workflow_dispatch")
                 and (run.get("head_repository") or {}).get("full_name") == policy["repository"]), None)
    result["last_main_run"] = last and {key: last.get(key) for key in ("event", "status", "conclusion", "html_url")}
    if last is None:
        run_state = "no release run on main was found"
    elif last.get("status") != "completed":
        run_state = "the release run on main is still queued or running: run this again when it has finished"
    elif last.get("conclusion") != "success":
        run_state = "the release run on main failed: fix it before other work (docs/ci.md, Automatic native releases)"
    else:
        run_state = None
    release = gh_api(policy["repository"], f"releases/tags/{tag}")
    try:
        if release is None:
            raise ValueError("the pinned release is not published")
        complete(policy, release)
    except ValueError as exc:
        result["next"] = f"{exc}; {run_state or 'the last release run on main succeeded without it, so look at its publish job'}"
        return result
    result.update(ok=run_state is None, next=run_state or "published and complete; nothing to do")
    return result


def publish(root, assets, source):
    selected = plan(root)
    if selected["build"] == "false":
        return selected
    if selected["source_commit"] != source:
        raise ValueError("release source changed after planning; refusing to publish")
    policy = contract.validate(root)
    manifest = json.loads((assets / policy["release_manifest"]).read_text())
    for key in ("repository", "release_tag", "native_version", "source_contract"):
        if manifest[key] != policy[key]:
            raise ValueError(f"aggregated release {key} differs from checked-in policy")
    if manifest["source_commit"] != source or manifest["source_dirty"] is not False or set(manifest["platforms"]) != set(policy["platforms"]):
        raise ValueError("aggregated release lacks clean source/all-platform provenance")
    tag, repository = policy["release_tag"], policy["repository"]
    existing = api(repository, f"git/ref/tags/{tag}", missing=True)
    if existing is None:
        # POST creates only. There is deliberately no PATCH, force or delete.
        api(repository, "git/refs", data={"ref": f"refs/tags/{tag}", "sha": source})
    elif tag_source(root, tag, existing) != source:
        raise ValueError("existing tag no longer identifies the verified source; refusing to publish")
    notes = assets.parent / "legacy-release-notes.md"
    notes.write_text(f"Native repository mapper {policy['native_version']} for legacy-codebase-workflows.\n\nSource: {source}\n\nAll three platform packages retain licenses and verified checksums/source manifests.\n", encoding="utf-8")
    subprocess.run(["gh", "release", "create", tag, "--repo", repository, "--verify-tag", "--target", source,
                    "--title", tag, "--notes-file", str(notes), *map(str, sorted(assets.iterdir()))], cwd=root, check=True)
    return {**selected, "reason": "published"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "plan-pr", "status", "publish"))
    parser.add_argument("--requested-tag", default="")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--source")
    args = parser.parse_args()
    try:
        if args.command == "publish":
            if not args.assets or not args.source:
                raise ValueError("publish requires --assets and --source")
            result = publish(ROOT, args.assets, args.source)
        elif args.command == "plan-pr":
            result = plan_pull_request(ROOT)
        elif args.command == "status":
            result = status(ROOT)
        else:
            result = plan(requested=args.requested_tag)
        print(json.dumps(result, sort_keys=True))
        if args.command == "status":
            # A report only: nothing for a workflow to read, so GITHUB_OUTPUT is not written.
            parser.exit(0 if result["ok"] else 1)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                for key in ("release_tag", "source_commit", "build"):
                    output.write(f"{key}={result[key]}\n")
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"legacy-release: {exc}\n")


if __name__ == "__main__":
    main()
