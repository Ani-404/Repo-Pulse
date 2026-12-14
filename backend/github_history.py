"""Collect public GitHub timelines in batches for live and historical scoring."""
import asyncio
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from backend.features import HISTORY, WEEK, Pull, is_person, snapshot
from backend.readiness import EXTERNAL, TEAM


def github_token():
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if token:
        return token.strip()
    local = Path(__file__).resolve().parents[1] / ".env"
    if local.is_file():
        for line in local.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "GITHUB_TOKEN":
                return value.strip().strip("'\"")
    return None


class HistoryError(Exception):
    """Safe to display. Never include a server response, account name or token."""


class UnavailableRepo(HistoryError):
    """A deleted or private project cannot contribute public training data."""


class IncompleteHistory(HistoryError):
    """A transient response error prevents scoring this repository."""


TIMELINE = """
  timelineItems(first: SIZE, after: CURSOR,
    itemTypes: [ISSUE_COMMENT, PULL_REQUEST_REVIEW, CLOSED_EVENT, REOPENED_EVENT, MERGED_EVENT]) {
    pageInfo { hasNextPage endCursor }
    nodes {
      __typename
      ... on IssueComment { createdAt authorAssociation author { __typename login } }
      ... on PullRequestReview { submittedAt authorAssociation author { __typename login } }
      ... on ClosedEvent { createdAt }
      ... on ReopenedEvent { createdAt }
      ... on MergedEvent { createdAt }
    }
  }
"""
PAGES = """
query($owner:String!, $repo:String!, $after:String, $order:IssueOrderField!, $size:Int! = 100) {
  repository(owner:$owner, name:$repo) {
    visibility
    pullRequests(first:$size, after:$after, orderBy:{field:$order, direction:DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number createdAt updatedAt authorAssociation author { __typename login }
        TIMELINE
      }
    }
  }
}
""".replace("TIMELINE", TIMELINE.replace("SIZE", "20").replace("CURSOR", "null"))
MORE = """
query($owner:String!, $repo:String!, $number:Int!, $after:String!) {
  repository(owner:$owner, name:$repo) {
    visibility
    pullRequest(number:$number) { TIMELINE }
  }
}
""".replace("TIMELINE", TIMELINE.replace("SIZE", "100").replace("CURSOR", "$after"))


def timestamp(value):
    return int(datetime.fromisoformat(value).timestamp())


def next_cursor(page, previous):
    info = page["pageInfo"]
    if not info["hasNextPage"]:
        return None
    cursor = info["endCursor"]
    if not cursor or cursor == previous:
        raise HistoryError("Incomplete GitHub pagination.")
    return cursor


@dataclass
class Thread:
    opened: int
    events: list

    def at(self, when):
        """Replay only events before the prediction, even for since-reopened PRs."""
        pr = Pull(self.opened, "")
        for time, event, actor in self.events:
            if time >= when:
                break
            if event == "unknown":
                if time <= self.opened + WEEK and pr.first_reply is None:
                    pr.outcome = "unknown"
            elif event == "reply":
                if pr.first_reply is None:
                    pr.first_reply, pr.responder = time, actor
                    if time <= self.opened + WEEK:
                        pr.outcome = "reply"
            elif pr.status != "merged":
                pr.status = event
        return pr


def inputs_at(threads, when):
    return snapshot([t.at(when) for t in threads.values() if when - HISTORY <= t.opened < when], when)


def thread_from_nodes(opened, author, nodes):
    events = []
    status = {"ClosedEvent": "closed", "ReopenedEvent": "open", "MergedEvent": "merged"}
    for node in nodes:
        if not node:
            raise HistoryError("Incomplete GitHub timeline.")
        kind = node["__typename"]
        if kind in status:
            events.append((timestamp(node["createdAt"]), status[kind], ""))
            continue
        when = node.get("submittedAt") if kind == "PullRequestReview" else node["createdAt"]
        if not when:  # unsubmitted review
            continue
        actor = node.get("author") or {}
        login = actor.get("login", "").lower()
        role = node["authorAssociation"]
        if actor.get("__typename") == "Bot" or (login and (login == author or not is_person(login))):
            continue
        if actor.get("__typename") != "User" or not login or role not in TEAM | EXTERNAL:
            events.append((timestamp(when), "unknown", ""))
        elif role in TEAM:
            events.append((timestamp(when), "reply", login))
    return Thread(opened, sorted(events, key=lambda e: e[0]))


class GitHubHistory:
    def __init__(self, client, token, *, wait_for_limit=False):
        self.client = client
        self.token = token
        self.wait_for_limit = wait_for_limit
        self.resume_at = 0

    def _throttle(self, response, attempt):
        if not self.wait_for_limit or attempt == 3:
            raise HistoryError("GitHub request limit reached. Try again later.")
        delay = int(response.headers.get("retry-after", 60 * 2 ** attempt))
        if response.headers.get("x-ratelimit-remaining") == "0":
            delay = max(delay, int(response.headers.get("x-ratelimit-reset", 0)) - int(time.time()) + 1)
        self.resume_at = max(self.resume_at, time.monotonic() + delay)
        print(f"GitHub throttled collection. Pausing for {delay} seconds.", flush=True)

    async def _query(self, query, **variables):
        for attempt in range(4):
            while self.resume_at > time.monotonic():
                await asyncio.sleep(self.resume_at - time.monotonic())
            try:
                response = await self.client.post(
                    "https://api.github.com/graphql", follow_redirects=False,
                    headers={"Authorization": "Bearer " + self.token},
                    json={"query": query, "variables": variables}, timeout=30)
                if response.status_code == 401:
                    raise HistoryError("GitHub authentication failed.")
                if response.status_code in (403, 429):
                    self._throttle(response, attempt)
                    continue
                if response.status_code < 500:
                    response.raise_for_status()
                    result = response.json()
                    errors = result.get("errors", [])
                    if any(e.get("type") == "RATE_LIMITED" for e in errors):
                        self._throttle(response, attempt)
                        continue
                    if not errors or any(e.get("type") in ("NOT_FOUND", "FORBIDDEN")
                                         for e in errors):
                        break
            except (httpx.TransportError, ValueError):
                pass  # A dropped connection can also yield a truncated JSON body.
            if attempt == 3:
                raise IncompleteHistory("GitHub returned incomplete history. Try again later.")
            if query == PAGES:
                variables["size"] = 50
            await asyncio.sleep(2 ** attempt)
        if result.get("errors"):
            if all(error.get("type") == "NOT_FOUND" and error.get("path") == ["repository"]
                   for error in result["errors"]):
                raise UnavailableRepo("Public repository unavailable.")
            raise HistoryError("GitHub returned incomplete history. Try again later.")
        repo = result["data"]["repository"]
        if not repo or repo["visibility"] != "PUBLIC":
            raise UnavailableRepo("Public repository unavailable.")
        return repo

    async def collect(self, name, since, *, previous=None, updated_since=None):
        """Cold start by creation time, then refresh changed threads with overlap."""
        owner, repo = name.split("/")
        threads = {n: t for n, t in (previous or {}).items() if t.opened >= since}
        order = "UPDATED_AT" if updated_since is not None else "CREATED_AT"
        cursor = None
        while True:
            result = await self._query(PAGES, owner=owner, repo=repo, after=cursor, order=order)
            page = result["pullRequests"]
            for pr in page["nodes"]:
                opened = timestamp(pr["createdAt"])
                if updated_since is None and opened < since:
                    return threads
                if updated_since is not None and timestamp(pr["updatedAt"]) < updated_since:
                    return threads
                if opened < since:
                    continue
                number = pr["number"]
                actor = pr.get("author") or {}
                login = actor.get("login", "").lower()
                if (pr["authorAssociation"] not in EXTERNAL or actor.get("__typename") != "User"
                        or not is_person(login)):
                    threads.pop(number, None)
                    continue
                timeline = pr["timelineItems"]
                nodes = list(timeline["nodes"])
                after = next_cursor(timeline, None)
                while after:
                    detail = await self._query(MORE, owner=owner, repo=repo, number=number, after=after)
                    timeline = detail["pullRequest"]["timelineItems"]
                    nodes.extend(timeline["nodes"])
                    after = next_cursor(timeline, after)
                threads[number] = thread_from_nodes(opened, login, nodes)
            cursor = next_cursor(page, cursor)
            if not cursor:
                return threads
