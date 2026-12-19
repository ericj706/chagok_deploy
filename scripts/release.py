"""Resolve source versions from successful main CI runs; never accept arbitrary refs."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config/sources.json").read_text(encoding="utf-8"))
SHA = re.compile(r"[0-9a-f]{40}")


class NotReady(RuntimeError):
    """The current main revision has not completed its source CI."""


def api(path, *, method="GET", payload=None):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if payload is None else json.dumps(payload).encode()
    request = Request("https://api.github.com/" + path.lstrip("/"), data=data,
                      headers=headers, method=method)
    try:
        with urlopen(request, timeout=45) as response:
            body = response.read()
            return json.loads(body) if body else {}
    except HTTPError as error:
        raise RuntimeError(f"GitHub API {error.code}: {method} {path}") from error


def accepted_repositories(name):
    own = {"spring": "chagok_java", "python": "chagok_python",
           "react": "chagok_react", "flutter": "chagok_flutter"}
    values = {CONFIG[name]["repository"], "ericj706/" + own[name]}
    if name == "flutter":
        values.add("ericj706/chagok_app")
    return values


def validate_manifest(value):
    if not isinstance(value, dict) or set(value) != set(CONFIG):
        raise ValueError("The manifest must contain spring, python, react and flutter.")
    for name, item in value.items():
        if not isinstance(item, dict) or set(item) != {"repository", "sha"}:
            raise ValueError(f"{name}: repository and sha are required.")
        if item["repository"] not in accepted_repositories(name):
            raise ValueError(f"{name}: repository is not allowed.")
        if not isinstance(item["sha"], str) or not SHA.fullmatch(item["sha"]):
            raise ValueError(f"{name}: a full 40-character SHA is required.")
    return value


def green_run(name, repository, sha):
    query = urlencode({"branch": "main", "event": "push", "head_sha": sha, "per_page": 30})
    workflow = CONFIG[name]["workflow"]
    runs = api(f"repos/{repository}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]
    passing = [
        run for run in runs
        if run.get("head_sha") == sha and run.get("head_branch") == "main"
        and run.get("event") == "push" and run.get("status") == "completed"
        and run.get("conclusion") == "success"
    ]
    if not passing:
        raise NotReady(f"{name}: main {sha[:12]} has no successful {workflow} push run.")
    return max(passing, key=lambda run: run["updated_at"])


def resolve(component="all", repository="", ref="", require_ci=False):
    if component not in {"all", *CONFIG}:
        raise ValueError("Unknown source_component.")
    if component == "all" and (repository or ref):
        raise ValueError("Do not set source_repository/source_ref for all.")
    if component != "all":
        if repository not in accepted_repositories(component) or not SHA.fullmatch(ref):
            raise ValueError("Invalid source repository/SHA.")
    manifest, runs = {}, {}
    for name, item in CONFIG.items():
        repo = repository if name == component else item["repository"]
        head = api(f"repos/{repo}/commits/main")["sha"]
        selected = ref if name == component else head
        if require_ci and selected != head:
            raise ValueError(f"{name}: stale request; only the current main head may deploy.")
        manifest[name] = {"repository": repo, "sha": selected}
        if require_ci and (item["aws_deploy"] or name == component):
            runs[name] = green_run(name, repo, selected)
    return validate_manifest(manifest), runs


def resolve_web(component='all', repository='', ref=''):
    if component not in ('all', 'react'):
        raise ValueError('Web deployment accepts source_component=all or react.')
    if component == 'all' and (repository or ref):
        raise ValueError('Leave repository/ref empty when source_component=all.')
    repo = CONFIG['react']['repository'] if component == 'all' else repository
    if repo not in accepted_repositories('react'):
        raise ValueError('React repository is not allowed.')
    head = api(f'repos/{repo}/commits/main')['sha']
    if not isinstance(head, str) or not SHA.fullmatch(head):
        raise ValueError('Invalid React main SHA.')
    if component == 'react' and ref != head:
        raise ValueError('Only the current React main SHA may deploy.')
    run = green_run('react', repo, head)
    return {'react': {'repository': repo, 'sha': head}}, {'react': run}


def resolve_spring(component='all', repository='', ref=''):
    if component not in ('all', 'spring'):
        raise ValueError('Spring deployment accepts source_component=all or spring.')
    if component == 'all' and (repository or ref):
        raise ValueError('Leave repository/ref empty when source_component=all.')
    repo = CONFIG['spring']['repository'] if component == 'all' else repository
    if repo not in accepted_repositories('spring'):
        raise ValueError('Spring repository is not allowed.')
    head = api(f'repos/{repo}/commits/main')['sha']
    if not isinstance(head, str) or not SHA.fullmatch(head):
        raise ValueError('Invalid Spring main SHA.')
    if component == 'spring' and ref != head:
        raise ValueError('Only the current Spring main SHA may deploy.')
    run = green_run('spring', repo, head)
    return {'spring': {'repository': repo, 'sha': head}}, {'spring': run}


def release_id(manifest, config_sha, models_uri, revision="1", scope='all'):
    names = ({'web': ['react'], 'spring': ['spring']}.get(scope)
             or [name for name in CONFIG if CONFIG[name]['aws_deploy']])
    payload = {
        "sources": {name: manifest[name] for name in names},
        "deployment_config": config_sha,
        "models_uri": models_uri if scope == 'all' else '',
        "revision": revision,
        "deployment_scope": scope,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]


def emit(values):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            for key, value in values.items():
                if "\n" in str(value):
                    raise ValueError("Workflow outputs must be single-line values.")
                out.write(f"{key}={value}\n")


def summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            out.write(text + "\n")
    print(text)


def preflight(scope='all'):
    if scope not in ('all', 'web', 'spring'):
        raise ValueError('deployment_scope must be all, web or spring.')
    required = ['AWS_REGION', 'DEPLOY_BUCKET', 'PUBLIC_BASE_URL']
    if scope != 'spring':
        required += ['WEB_BUCKET', 'CLOUDFRONT_DISTRIBUTION_ID']
    if scope in ('all', 'spring'):
        required += ['EC2_INSTANCE_ID']
    if scope == 'all':
        required += ['MODELS_S3_URI']
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise ValueError("Set repository Actions Variables: " + ", ".join(missing))
    bucket = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
    for name in (['DEPLOY_BUCKET'] if scope == 'spring' else ['DEPLOY_BUCKET', 'WEB_BUCKET']):
        if not bucket.fullmatch(os.environ[name]):
            raise ValueError(f"Invalid {name}.")
    if scope != 'spring' and os.environ['DEPLOY_BUCKET'] == os.environ['WEB_BUCKET']:
        raise ValueError("DEPLOY_BUCKET and WEB_BUCKET must be different.")
    if scope in ('all', 'spring') and not re.fullmatch(r"i-[0-9a-f]{8,17}", os.environ["EC2_INSTANCE_ID"]):
        raise ValueError("Invalid EC2_INSTANCE_ID.")
    if not os.environ["PUBLIC_BASE_URL"].startswith("https://"):
        raise ValueError("PUBLIC_BASE_URL must be an HTTPS CloudFront/custom-domain URL.")
    if scope == 'all' and not os.environ["MODELS_S3_URI"].startswith("s3://"):
        raise ValueError("MODELS_S3_URI must be a versioned s3:// prefix.")


def plan():
    scope = os.environ.get('DEPLOYMENT_SCOPE') or 'all'
    preflight(scope)
    arguments = (
        os.environ.get("SOURCE_COMPONENT", "all") or "all",
        os.environ.get("SOURCE_REPOSITORY", ""),
        os.environ.get("SOURCE_REF", ""),
    )
    if scope == 'web':
        manifest, runs = resolve_web(*arguments)
    elif scope == 'spring':
        manifest, runs = resolve_spring(*arguments)
    else:
        manifest, runs = resolve(*arguments, require_ci=True)
    rid = release_id(manifest, os.environ["GITHUB_SHA"], os.environ.get("MODELS_S3_URI", ''),
                     os.environ.get("DEPLOY_CONFIG_VERSION") or "1", scope=scope)
    Path("release.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    outputs = {"manifest_json": json.dumps(manifest, separators=(",", ":")), "release_id": rid}
    for name in ("spring", "python", "react"):
        if name not in manifest:
            continue
        outputs[name + "_repository"] = manifest[name]["repository"]
        outputs[name + "_sha"] = manifest[name]["sha"]
    emit(outputs)
    summary(f"## Verified {scope} deployment candidate\n" + "\n".join(
        f"- {name}: {manifest[name]['repository']} @ {manifest[name]['sha']} "
        f"([CI]({run['html_url']}))" for name, run in runs.items()
    ))


def collect():
    """Poll public source CI results; dispatch only when a new verified version exists."""
    try:
        manifest, runs = resolve(require_ci=True)
    except NotReady as error:
        summary("No deployment request: " + str(error))
        return
    repo = os.environ["GITHUB_REPOSITORY"]
    branch_sha = api(f"repos/{repo}/branches/deploy")["commit"]["sha"]
    query = urlencode({"branch": "deploy", "event": "workflow_dispatch", "per_page": 30})
    history = api(f"repos/{repo}/actions/workflows/cd.yml/runs?{query}")["workflow_runs"]
    if any(run["status"] != "completed" for run in history):
        summary("A deployment is already queued/running; the next scheduled check will retry.")
        return
    successes = [run for run in history if run.get("conclusion") == "success"]
    # Partial deployments must not suppress a later complete deployment.
    successes = [run for run in successes if run.get('display_title') not in
                 ('CHAGOK web deployment', 'CHAGOK spring deployment')]
    latest_ci = max(run["updated_at"] for run in runs.values())
    if successes:
        last = max(successes, key=lambda run: run["updated_at"])
        if last["head_sha"] == branch_sha and last["created_at"] >= latest_ci:
            summary("No newer successful source CI: deployment request skipped.")
            return
    api(f"repos/{repo}/actions/workflows/cd.yml/dispatches", method="POST",
        payload={"ref": "deploy", "inputs": {"source_component": "all"}})
    summary("Verified source CI; requested the deploy-branch CD workflow.\n" + "\n".join(
        f"- {name}: {manifest[name]['sha']}" for name in ("spring", "python", "react")
    ))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["plan", "collect"])
    args = parser.parse_args()
    try:
        {"plan": plan, "collect": collect}[args.command]()
    except (ValueError, RuntimeError, KeyError) as error:
        print(f"::error::{error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
