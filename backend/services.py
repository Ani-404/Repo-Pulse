"""Public data lookups shared by the HTTP routes and other Python callers."""
import asyncio
import re
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from time import monotonic

import httpx

from backend.features import HISTORY, WEEK, Pull, is_person, snapshot
from backend.forecast import ScoreMonitor, forecast
from backend.github_history import GitHubHistory, HistoryError, github_token, inputs_at
from backend.readiness import EXTERNAL, TEAM, external_prs, human, merge_counts, recommendation, response_stats

GITHUB = "https://api.github.com"
REPO = re.compile(r"(?:https?://(?:www\.)?github\.com/)?([a-z0-9-]{1,39})/([\w.-]{1,100})/?", re.I | re.ASCII)


class LookupFailure(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def repo_name(raw: str) -> str:
    raw = raw.strip()
    if re.match(r"^(?:https?://)?(?:www\.)?github\.com/", raw, re.I):
        raw = "/".join(re.split(r"[?#]", raw)[0].split("://")[-1].split("/")[1:3])
    match = REPO.fullmatch(raw)
    if not match or match[2].removesuffix(".git") in ("", ".", ".."):
        raise ValueError("Enter a GitHub URL or owner/repository.")
    return match[1] + "/" + match[2].removesuffix(".git")


class RepoPulse:
    def __init__(self, client: httpx.AsyncClient):
        self.http = client
        self.token = github_token()
        self.github = GitHubHistory(client, self.token) if self.token else None
        self.forecasts = OrderedDict()
        self.collectors = [asyncio.Lock() for _ in range(32)]
        self.graph_slots = asyncio.Semaphore(2)
        self.cache = OrderedDict()
        self.scores = ScoreMonitor()
        self.slots = asyncio.Semaphore(5)
        self.locks = [asyncio.Lock() for _ in range(32)]

    async def _read(self, url: str, **params) -> dict | list:
        key = (url, tuple(params.items()))
        async with self.locks[hash(key) % len(self.locks)]:
            expiry, data = self.cache.get(key, (0, None))
            if expiry > monotonic():
                self.cache.move_to_end(key)
                return data
            headers = {}
            if url.startswith(GITHUB + "/") and self.token:
                headers["Authorization"] = "Bearer " + self.token
            async with self.slots:
                try:
                    r = await self.http.get(url, params=params, headers=headers)
                    if r.status_code == 404:
                        raise LookupFailure("No public record found.", 404)
                    if r.status_code in (403, 429):
                        raise LookupFailure("Request limit reached. Try again later.", 429)
                    if r.status_code == 422:
                        raise LookupFailure("Check the repository name or search keywords.", 422)
                    r.raise_for_status()
                    data = r.json()
                except (httpx.HTTPError, ValueError) as exc:
                    raise LookupFailure("Source unavailable. Try again later.") from exc
            # Keep large GitHub responses out of the cache.
            if len(r.content) > 1_000_000:
                return data
            self.cache[key] = (monotonic() + 300, data)
            self.cache.move_to_end(key)
            if len(self.cache) > 100:
                self.cache.popitem(last=False)
            return data

    async def discover(self, query: str = "", language: str = "", label: str = "good first issue",
                       repo: str = "") -> list[dict]:
        issues, _ = await self._issues(query, language, label, repo)
        return issues

    async def _issues(self, query="", language="", label="", repo=""):
        parts = ["is:issue is:open is:public archived:false no:assignee"]
        if query:
            parts.append(" ".join(re.findall(r"[\w.+#-]+", query)) + " in:title,body")
        if repo:
            parts.append("repo:" + repo_name(repo))
        if language:
            parts.append("language:" + language)
        if label:
            parts.append(f'label:"{label}"')
        result = await self._read(GITHUB + "/search/issues", q=" ".join(parts),
                                  sort="updated", order="desc", per_page=30)
        issues, seen = [], set()
        for row in result["items"]:
            name = "/".join(row["repository_url"].split("/")[-2:])
            if row.get("pull_request") or row.get("assignees") or row.get("locked") or row["state"] != "open":
                continue
            if not repo and name.lower() in seen:
                continue
            seen.add(name.lower())
            issues.append({"repo": name, "number": row["number"], "title": row["title"],
                           "labels": [item["name"] for item in row["labels"]],
                           "updated": row["updated_at"], "comments": row["comments"]})
            if len(issues) == 10:
                break
        count = None if result.get("incomplete_results") else result.get("total_count")
        return issues, count

    async def report(self, repo: str, label: str = "good first issue") -> dict:
        project = await self._project(repo)
        name = project["repo"]
        base = f"{GITHUB}/repos/{name}"
        unavailable = set()

        async def optional(section, call):
            try:
                return await call
            except LookupFailure as exc:
                unavailable.add(f"{section} — {exc}")
                return None

        async def tasks():
            if project["status"] == "Archived":
                return None, [], label
            first = await optional("Beginner issues", self._issues(repo=name, label="good first issue"))
            count = first[1] if first else None
            if label == "good first issue" and (first is None or first[0]):
                return count, first[0] if first else None, label
            # Still offer actionable work when this project has no beginner labels.
            chosen = "" if label == "good first issue" else label
            other = await optional("Open issues", self._issues(repo=name, label=chosen))
            issues = other[0] if other else None
            if issues and not chosen:
                def priority(issue):
                    labels = {tag.lower() for tag in issue["labels"]}
                    return 0 if "good first issue" in labels else 1 if "help wanted" in labels else 2
                issues.sort(key=priority)
            return count, issues, chosen

        profile, pulls, (count, issues, shown) = await asyncio.gather(
            optional("Contribution guide", self._read(base + "/community/profile")),
            optional("PR history", self._read(base + "/pulls", state="all", sort="created",
                                              direction="desc", per_page=30)),
            tasks(),
        )
        guide = ((profile or {}).get("files") or {}).get("contributing") or {}
        result = {**project, "good_first": count, "issues": issues, "label": shown,
                  "guide": guide.get("html_url") if profile is not None else None,
                  "guide_checked": profile is not None, "external": None, "first_time": None,
                  "responses": None, "sample": None}
        if pulls is not None:
            now = datetime.now(timezone.utc)
            external = external_prs(pulls)
            # Allow new open PRs at least two days to attract a response.
            sample = [p for p in external if p["state"] == "closed" or
                      datetime.fromisoformat(p["created_at"]) <= now - timedelta(days=2)][:5]
            # Issue lookups already ran first. Keep the report within five search calls.
            authors = list(dict.fromkeys(human(p) for p in external if p["state"] == "closed"))[:3]

            async def discussion(pr):
                n = pr["number"]
                comments, reviews = await asyncio.gather(
                    optional("PR comments", self._read(f"{base}/issues/{n}/comments", per_page=100)),
                    optional("PR reviews", self._read(f"{base}/pulls/{n}/reviews", per_page=100)),
                )
                return pr, comments, reviews

            async def first_number(author):
                found = await optional("First PRs", self._read(
                    GITHUB + "/search/issues", q=f"repo:{name} is:pr author:{author}",
                    sort="created", order="asc", per_page=1))
                if found and not found.get("incomplete_results") and found.get("items"):
                    return found["items"][0]["number"]
                return None

            threads, firsts = await asyncio.gather(
                asyncio.gather(*(discussion(p) for p in sample)),
                asyncio.gather(*(first_number(a) for a in authors)),
            )
            newcomers = [p for p in external if p["number"] in firsts]
            result.update(sample=len(pulls), external=merge_counts(external),
                          checked_prs=[p["number"] for p, comments, reviews in threads
                                       if comments is not None and reviews is not None],
                          first_time=merge_counts(newcomers),
                          responses=response_stats(pulls, threads, now))
        result["warnings"] = sorted(unavailable)
        result["verdict"], result["reason"] = recommendation(result)
        return result

    async def _project(self, name: str) -> dict:
        repo = await self._read(f"{GITHUB}/repos/{repo_name(name)}")
        if repo["private"] or repo.get("visibility", "public") != "public":
            raise LookupFailure("No public repository found.", 404)
        pushed = repo["pushed_at"]
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(pushed)).days if pushed else None
        status = ("Archived" if repo["archived"] else "Unknown" if age is None else
                  "Quiet" if age >= 180 else "Recent" if age <= 30 else "Check activity")
        return {"repo": repo["full_name"], "status": status, "pushed": pushed,
                "stars": repo["stargazers_count"], "license": (repo.get("license") or {}).get("spdx_id")}

    async def _details(self, name: str) -> dict:
        try:
            result = await self._project(name)
        except LookupFailure as exc:
            return {"repo": name, "error": str(exc)}
        base = GITHUB + "/repos/" + result["repo"]
        release, feed = await asyncio.gather(
            self._read(base + "/releases/latest"),
            self._read(base + "/issues", state="all", per_page=100),
            return_exceptions=True,
        )
        result["release"] = release.get("tag_name") if isinstance(release, dict) else None
        result["released"] = release.get("published_at") if isinstance(release, dict) else None
        if isinstance(feed, list):
            issues = [i for i in feed if "pull_request" not in i][:50]
            result["sample"] = len(issues)
            result["closed"] = sum(i["state"] == "closed" for i in issues)
        if result["status"] != "Archived":
            result["reply"] = await self._estimate(result["repo"])
        return result

    async def reply(self, repo: str) -> dict:
        project = await self._project(repo)
        if project["status"] == "Archived":
            return {"reason": "This project is archived."}
        return await self._estimate(project["repo"])

    async def _estimate(self, repo):
        try:
            return await asyncio.wait_for(self._forecast(repo), timeout=60)
        except HistoryError as exc:
            return {"reason": str(exc)}
        except (LookupFailure, TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError):
            return {"reason": "Could not verify the full 90-day history. Try again later."}

    async def _forecast(self, repo):
        key = repo.lower()
        async with self.collectors[hash(key) % len(self.collectors)]:
            now = datetime.now(timezone.utc)
            stamp = int(now.timestamp())
            cached = self.forecasts.get(key)
            if cached and 0 <= stamp - cached[0] < 6 * 3600:
                self.forecasts.move_to_end(key)
                return cached[1]
            threads = None
            full = stamp
            if self.github:
                options = {}
                if cached and stamp - cached[3] < 24 * 3600:
                    options = dict(previous=cached[2], updated_since=cached[0] - 300)
                    full = cached[3]
                async with self.graph_slots:
                    threads = await self.github.collect(repo, stamp - HISTORY, **options)
                inputs = inputs_at(threads, stamp)
                reply = await asyncio.to_thread(forecast, inputs, str(now.date()))
                source = "graphql"
            else:
                reply = await self._rest_forecast(repo, now)
                source = "rest"
            reply.update(source=source, fetched_at=now.isoformat())
            self.scores.observe(reply)
            self.forecasts[key] = (stamp, reply, threads, full)
            self.forecasts.move_to_end(key)
            while len(self.forecasts) > 64 or sum(len(item[2] or {}) for item in self.forecasts.values()) > 25000:
                self.forecasts.popitem(last=False)
            return reply

    async def _rest_forecast(self, repo, now):
        base = f"{GITHUB}/repos/{repo}"
        timestamp = int(now.timestamp())
        cutoff = timestamp - HISTORY
        pulls = await self._read(base + "/pulls", state="all", sort="created",
                                 direction="desc", per_page=100)
        if not isinstance(pulls, list):
            raise LookupFailure("Missing PRs")
        history = []
        for pr in pulls:
            opened = int(datetime.fromisoformat(pr["created_at"]).timestamp())
            if opened < cutoff:
                break
            author = human(pr)
            if opened >= timestamp or not is_person(author) or pr.get("author_association") not in EXTERNAL:
                continue
            status = "merged" if pr.get("merged_at") else pr["state"]
            history.append((pr["number"], Pull(opened, author, status)))
        else:
            if len(pulls) >= 100:
                return {"reason": "High activity. Enable authenticated GitHub access for full history."}
        if len(history) > 12:
            return {"reason": "More than 12 external PRs. Enable authenticated GitHub access."}
        if sum(p.opened + WEEK < timestamp for _, p in history) < 5:
            return {"reason": "Fewer than five external PRs with seven days of history."}

        async def check(number, pr):
            thread = await self._read(f"{base}/issues/{number}/timeline", per_page=100)
            if not isinstance(thread, list) or len(thread) >= 100:
                raise LookupFailure("Incomplete timeline")
            for item in thread:
                if item.get("event") not in ("reviewed", "commented"):
                    continue
                actor = human(item)
                if not is_person(actor) or actor == pr.author:
                    continue
                value = item.get("submitted_at") or item.get("created_at")
                if not value:
                    raise LookupFailure("Incomplete timeline")
                time = int(datetime.fromisoformat(value).timestamp())
                if not pr.opened <= time < timestamp:
                    continue
                role = item.get("author_association")
                if role in TEAM and (pr.first_reply is None or time < pr.first_reply):
                    pr.first_reply, pr.responder = time, actor
                    if time <= pr.opened + WEEK:
                        pr.outcome = "reply"
                elif role not in TEAM | EXTERNAL and time <= pr.opened + WEEK and pr.outcome != "reply":
                    pr.outcome = "unknown"

        await asyncio.gather(*(check(n, pr) for n, pr in history))
        inputs = snapshot([pr for _, pr in history], timestamp)
        return await asyncio.to_thread(forecast, inputs, str(now.date()))

    async def compare(self, repos: list[str]) -> list[dict]:
        names = [repo_name(r) for r in repos]
        if not 2 <= len(names) <= 3 or len(set(n.lower() for n in names)) != len(names):
            raise ValueError("Choose two or three different repositories.")
        return list(await asyncio.gather(*(self._details(n) for n in names)))
