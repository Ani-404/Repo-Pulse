"""Build Compare's historical PR sample offline. No GitHub token or database required."""
import csv
import re
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path
from time import sleep

import httpx

from backend.features import DAY, HISTORY, WEEK, Pull, is_person, snapshot
from backend.readiness import EXTERNAL, TEAM

PILOT = (
    "fastapi/fastapi", "pallets/flask", "encode/httpx", "pallets/click",
    "pydantic/pydantic", "pytest-dev/pytest", "psf/requests", "psf/black",
    "django/django", "scikit-learn/scikit-learn", "pandas-dev/pandas", "numpy/numpy",
    "vitejs/vite", "vuejs/core", "expressjs/express", "gin-gonic/gin",
    "rust-lang/cargo", "cli/cli", "astral-sh/ruff", "encode/starlette",
)
START = int(datetime(2024, 6, 1, tzinfo=timezone.utc).timestamp())
END = int(datetime(2025, 6, 1, tzinfo=timezone.utc).timestamp())  # exclusive
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "pr_responses.csv"
COVERAGE = OUTPUT.with_name("repo_coverage.csv")
BANDS = ("5-14", "15-49", "50-149", "150-400")
EVENTS = f"""
    created_at >= toDateTime({START}) AND created_at < toDateTime({END})
    AND ((event_type = 'PullRequestEvent' AND action IN ('opened', 'closed', 'reopened'))
      OR (event_type IN ('PullRequestReviewEvent', 'IssueCommentEvent') AND action = 'created'))
"""


def query(client, sql):
    for attempt in range(3):
        response = client.get("https://play.clickhouse.com/", params={
            "user": "play", "query": sql + " FORMAT JSONCompact",
        })
        if response.status_code not in (429, 502, 503, 504) or attempt == 2:
            response.raise_for_status()
            return response.json()["data"]
        sleep(max(int(response.headers.get("retry-after", 0)), 2 ** (attempt + 1)))


def candidates(client):
    # Select only on the warm-up period, without looking at later responses.
    warmup = f"created_at >= toDateTime({START}) AND created_at < toDateTime({START + HISTORY})"
    return query(client, f"""
        SELECT repo_name, multiIf(prs < 15, 1, prs < 50, 2, prs < 150, 3, 4) AS band
        FROM (
            SELECT repo_name, uniqExact(number) AS prs FROM github_events
            WHERE event_type = 'PullRequestEvent' AND action = 'opened' AND {warmup}
              AND author_association IN ('NONE', 'CONTRIBUTOR')
              AND actor_login != '' AND NOT endsWith(actor_login, '[bot]')
              AND repo_name IN (
                  SELECT repo_name FROM github_events WHERE event_type = 'WatchEvent'
                  AND {warmup} GROUP BY repo_name HAVING count() >= 10
              )
            GROUP BY repo_name
            HAVING prs BETWEEN 5 AND 400 AND uniqExact(actor_login) >= 4
              AND uniqExact(toMonth(created_at)) >= 2
        )
        ORDER BY cityHash64(repo_name), repo_name LIMIT 250 BY band
    """)


def select_repos(pool, per_band=125):
    roster = {name: ("pilot", "train") for name in PILOT}
    owners = {name.split("/")[0].lower() for name in PILOT}
    counts = Counter()
    for repo, band in pool:
        if not re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+", repo):
            continue
        owner = repo.split("/")[0].lower()
        if owner in owners or counts[band] >= per_band:
            continue
        split = "holdout" if counts[band] % 5 == 0 else "train"
        roster[repo] = (BANDS[band - 1], split)
        owners.add(owner)
        counts[band] += 1
    if len(roster) != len(PILOT) + per_band * len(BANDS):
        raise ValueError(f"Insufficient distinct owners per activity band: {counts}")
    return roster


def check_coverage(client):
    # A missing archive hour could turn a real reply into a false negative.
    counts = query(client, f"""
        SELECT event_type, action, uniqExact(toStartOfHour(created_at)) FROM github_events
        WHERE {EVENTS} AND action != 'reopened' GROUP BY event_type, action
    """)
    if len(counts) != 4 or any(int(n) != (END - START) // 3600 for _, _, n in counts):
        raise ValueError(f"Archive coverage failed: {counts}")


def fetch(client, repos):
    # Fetch small batches. Keep raw account names in memory only.
    names = ", ".join(f"'{repo}'" for repo in repos)
    rows = query(client, f"""
        SELECT repo_name, toUnixTimestamp(created_at),
               multiIf(action = 'reopened', 'reopened',
                       action = 'closed' AND merged_at > 0, 'merged',
                       action = 'closed', 'closed', toString(event_type)) AS kind,
               number, lower(actor_login),
               author_association, count() OVER ()
        FROM github_events WHERE repo_name IN ({names}) AND {EVENTS}
        ORDER BY repo_name, created_at, event_type, number, actor_login
    """)
    if not rows or len(rows) != int(rows[0][-1]):
        raise ValueError(f"Missing or truncated events for {repos}")
    grouped = defaultdict(list)
    for repo, *event, _ in rows:
        grouped[repo].append(event)
    if set(grouped) != set(repos):
        raise ValueError(f"Missing repositories: {set(repos) - set(grouped)}")
    return grouped


def examples(repo, events):
    """Replay one repository chronologically, freezing features before each opening."""
    roles, pulls, features = {}, {}, {}
    history = deque()
    for when, same_second in groupby(events, key=lambda event: event[0]):
        batch = list(same_second)
        # No event in this second can influence a prediction made in this second.
        if any(kind == "PullRequestEvent" for _, kind, *_ in batch):
            while history and history[0].opened < when - HISTORY:
                history.popleft()
            before = None
            for _, kind, number, actor, role in batch:
                if (kind != "PullRequestEvent" or role not in EXTERNAL or number in pulls
                        or not number or not is_person(actor) or when + WEEK >= END):
                    continue
                if when >= START + HISTORY:
                    if before is None:
                        before = snapshot(history, when)
                    features[number] = before
                pulls[number] = Pull(when, actor)
                history.append(pulls[number])

        for _, kind, number, actor, role in batch:
            pr = pulls.get(number)
            if kind in ("closed", "merged", "reopened"):
                # A bot can close a real contributor's PR.
                if pr is not None:
                    pr.status = "open" if kind == "reopened" else kind
                continue
            if not number or not is_person(actor):
                continue
            if kind == "IssueCommentEvent":
                # Archived comments can carry the thread author's role.
                role = roles.get(actor)
            else:
                roles[actor] = role
            if kind == "PullRequestEvent" or pr is None or actor == pr.author or pr.first_reply is not None:
                continue
            if role in TEAM:
                pr.first_reply, pr.responder = when, actor
                if when <= pr.opened + WEEK:
                    pr.outcome = "review" if kind == "PullRequestReviewEvent" else "comment"
            elif role not in EXTERNAL and when <= pr.opened + WEEK:
                pr.outcome = "unknown"

    for number, inputs in features.items():
        pr = pulls[number]
        yield {
            "repo": repo, "pr": number,
            "opened_at": datetime.fromtimestamp(pr.opened, timezone.utc).isoformat(),
            **inputs,
            "team_reply_7d": None if pr.outcome == "unknown" else int(pr.outcome != "none"),
            "evidence": pr.outcome,
        }


def write_csv(path, rows):
    temp = path.with_suffix(".csv.tmp")
    with temp.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)


def main():
    rows, coverage = [], []
    with httpx.Client(timeout=60) as client:
        check_coverage(client)
        roster = select_repos(candidates(client))
        names = list(roster)
        for start in range(0, len(names), 10):
            for repo, events in fetch(client, names[start:start + 10]).items():
                band, split = roster[repo]
                sample = list(examples(repo, events))
                labeled = sum(row["team_reply_7d"] is not None for row in sample)
                coverage.append(dict(repo=repo, band=band, split=split, prs=len(sample), labeled=labeled))
                rows.extend({**row, "split": split} for row in sample)
            print(f"{len(coverage)}/{len(names)} repositories, {len(rows)} PRs", flush=True)
    rows.sort(key=lambda row: (row["opened_at"], row["repo"], row["pr"]))
    OUTPUT.parent.mkdir(exist_ok=True)
    write_csv(OUTPUT, rows)
    write_csv(COVERAGE, coverage)
    print(OUTPUT, len(rows), Counter(row["evidence"] for row in rows))


if __name__ == "__main__":
    main()
