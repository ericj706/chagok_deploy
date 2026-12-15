"""Find newly merged CHAGOK commits and send marked commits to Jira."""

import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from datetime import datetime, timedelta, timezone

import yaml


PARTS = ("spring", "python", "react", "flutter")
MARKER = "[ZU2] "
GITHUB_API = "https://api.github.com"
PAGE_SIZE = 100


def github_json(path):
    request = Request(
        f"{GITHUB_API}/{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "CHAGOK-jira-sync",
        },
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def commits_since(repository, before, after):
    if before == after:
        return []

    commits = []
    page = 1
    while True:
        comparison = github_json(
            f"repos/{repository}/compare/{before}...{after}"
            f"?per_page={PAGE_SIZE}&page={page}"
        )
        if comparison["behind_by"] != 0:
            raise ValueError(
                "main 이력이 바뀌었습니다. 상태 브랜치의 기준 SHA를 확인하세요."
            )

        batch = comparison["commits"]
        commits.extend(batch)
        expected_count = comparison["ahead_by"]
        if len(commits) == expected_count:
            return commits
        if not batch or len(commits) > expected_count:
            raise ValueError("GitHub에서 비교 범위의 커밋 전체를 읽지 못했습니다.")
        page += 1


def send_to_jira(payload):
    url = os.environ.get("JIRA_WEBHOOK_URL", "")
    secret = os.environ.get("JIRA_WEBHOOK_SECRET", "")
    if not url or not secret:
        raise ValueError("chagok_deploy에 Jira 웹훅 Secrets 두 개를 등록하세요.")

    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Automation-Webhook-Token": secret,
        },
        method="POST",
    )
    with urlopen(request, timeout=30) as response:
        return response.status


def sync_repository(part, configured_repository, previous, preview):
    metadata = github_json(f"repos/{configured_repository}")
    repository = metadata["full_name"]
    repository_id = metadata["id"]
    tip = github_json(f"repos/{repository}/branches/main")["commit"]["sha"]
    current = {
        "repository": repository,
        "repositoryId": repository_id,
        "sha": tip,
    }

    if previous is None or previous["repositoryId"] != repository_id:
        print(f"[{part}] 기준 {tip[:7]} | 이후 main에 들어오는 커밋부터 처리합니다.")
        return current

    commits = commits_since(repository, previous["sha"], tip)
    sent = 0

    for entry in commits:
        sha = entry["sha"]
        subject = entry["commit"]["message"].partition("\n")[0].strip()
        if not subject.startswith(MARKER):
            continue

        summary = subject[len(MARKER):].strip()
        if not summary:
            continue

        if preview:
            print(f"[{part}] 등록 대상 {sha[:7]} | {summary}")
            sent += 1
            continue

        commit_date = (
            datetime.fromisoformat(entry["commit"]["author"]["date"])
            .astimezone(timezone(timedelta(hours=9)))
            .date()
            .isoformat()
        )

        status = send_to_jira({
            "summary": summary[:255],
            "repository": repository,
            "commitUrl": f"{metadata['html_url']}/commit/{sha}",
            "commitLabel": f"github-{repository_id}-{sha}",
            "commitDate": commit_date,
        })
        print(f"[{part}] 웹훅 전송 {sha[:7]} | HTTP {status}")
        sent += 1

    description = "등록 대상" if preview else "웹훅 전송"
    print(f"[{part}] 새 커밋 {len(commits)}개 | {description} {sent}건")
    return current


def save_state(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def main():
    state_path = Path(sys.argv[1])
    preview = os.environ.get("JIRA_SYNC_PREVIEW", "").lower() == "true"

    with Path("deploy/release.yml").open(encoding="utf-8-sig") as stream:
        release = yaml.safe_load(stream)

    state = (
        json.loads(state_path.read_text(encoding="utf-8"))
        if state_path.exists()
        else {}
    )
    failures = []

    for part in PARTS:
        previous = state.get(part)
        try:
            current = sync_repository(
                part,
                release[part]["repository"],
                previous,
                preview,
            )
        except HTTPError as error:
            print(f"[{part}] HTTP {error.code} 응답을 받았습니다. 확인 기준을 보존합니다.")
            failures.append(part)
        except (URLError, TimeoutError):
            print(f"[{part}] 연결에 실패했습니다. 확인 기준을 보존합니다.")
            failures.append(part)
        except (KeyError, ValueError) as error:
            print(f"[{part}] {error}")
            failures.append(part)
        else:
            if not preview and current != previous:
                state[part] = current
                save_state(state_path, state)

    if failures:
        raise SystemExit("다시 확인할 저장소 " + ", ".join(failures))


if __name__ == "__main__":
    main()
