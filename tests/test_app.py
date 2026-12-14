from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "local-test")
    with TestClient(app) as browser:
        calls = []

        async def fake_get(url, *, headers, params):
            calls.append((url, params))
            req = httpx.Request("GET", url)
            assert url.startswith("https://api.github.com/")
            assert headers["Authorization"] == "Bearer local-test"
            if url.endswith("/search/issues"):
                if "limited" in params["q"]:
                    return httpx.Response(429)
                issue = dict(repository_url="https://api.github.com/repos/a/b", state="open",
                             title="Add tests", number=4, labels=[{"name": "help wanted"}],
                             updated_at="2026-12-12T00:00:00Z", comments=1)
                return httpx.Response(200, request=req, json={"items": [
                    issue, {**issue, "number": 5}, {**issue, "state": "closed"},
                    {**issue, "assignees": ["dev"]}, {**issue, "pull_request": {"id": 1}},
                ]})
            if url.endswith("/issues"):
                return httpx.Response(200, request=req, json=[{"state": "closed", "pull_request": {}},
                                                 {"state": "open"}, {"state": "closed"}])
            if url.endswith("/releases/latest") or url.endswith("missing"):
                return httpx.Response(404)
            if url.endswith("/down"):
                raise httpx.ConnectError("offline", request=req)
            return httpx.Response(200, request=req, json={
                "private": url.endswith("private"), "archived": url.endswith("c/d"),
                "full_name": url.split("/repos/")[-1], "stargazers_count": 100,
                "pushed_at": datetime.now(timezone.utc).isoformat(),
            })

        monkeypatch.setattr(app.state.service.http, "get", fake_get)
        async def graph(url, **kwargs):
            return httpx.Response(200, request=httpx.Request("POST", url), json={"data": {
                "repository": {"visibility": "PUBLIC", "pullRequests": {
                    "nodes": [], "pageInfo": {"hasNextPage": False}}}}})

        monkeypatch.setattr(app.state.service.http, "post", graph)
        yield browser, calls


def test_demo_without_upstream(client):
    browser, calls = client
    assert browser.get("/health").json() == {"status": "healthy"}
    home = browser.get("/").text
    assert "Find your next contribution" in home
    assert home.count("data-tab=") == 2
    assert 'data-tab="discover"' in home and 'data-tab="compare"' in home
    sample = browser.get("/static/examples.json").json()
    assert set(sample) == {"date", "discover", "compare"}
    assert sample["discover"] and len(sample["compare"]) == 2
    assert not calls


def test_discovery_filters_and_cache(client):
    browser, calls = client
    for _ in range(2):
        issues = browser.post("/api/discover", json={"query": "tests", "language": "Python"}).json()
        assert [i["number"] for i in issues] == [4]
    assert len(calls) == 1
    query = calls[0][1]["q"]
    assert "no:assignee" in query and "language:Python" in query and 'label:"good first issue"' in query
    issues = browser.post("/api/discover", json={"repo": "a/b", "label": ""}).json()
    assert [i["number"] for i in issues] == [4, 5]
    assert "repo:a/b" in calls[-1][1]["q"]
    assert browser.post("/api/discover", json={"query": "limited"}).status_code == 429


def test_comparison(client):
    browser, _ = client
    rows = browser.post("/api/compare", json={"repos": ["https://github.com/a/b.git", "c/d"]}).json()
    assert [r["status"] for r in rows] == ["Recent", "Archived"]
    assert rows[0]["sample"] == 2 and rows[0]["closed"] == 1
    assert rows[0]["release"] is None


def test_discover_and_compare_share_a_live_estimate(client, monkeypatch):
    browser, _ = client
    calls = []

    async def collect(repo, since):
        from backend.github_history import Thread
        calls.append(repo)
        return {i: Thread(since + i, []) for i in range(1, 7)}

    monkeypatch.setattr(app.state.service.github, "collect", collect)
    reply = browser.post("/api/reply", json={"repo": "https://github.com/a/b"}).json()
    assert reply["checked"] == 6 and 0 <= reply["probability"] <= 1
    rows = browser.post("/api/compare", json={"repos": ["a/b", "c/d"]}).json()
    assert reply == rows[0]["reply"]
    assert calls == ["a/b"]


def test_discover_reply_respects_public_status_and_missing_data(client, monkeypatch):
    browser, _ = client
    def fetch(repo):
        return browser.post("/api/reply", json={"repo": repo})

    assert fetch("other/private").status_code == 404
    assert fetch("../bad").status_code == 422
    assert "archived" in fetch("c/d").json()["reason"]
    assert "Too few" in fetch("a/b").json()["reason"]

    async def timeout(repo):
        raise TimeoutError

    monkeypatch.setattr(app.state.service, "_forecast", timeout)
    assert "Try again later" in fetch("a/b").json()["reason"]


@pytest.mark.parametrize("bad", ["other/missing", "other/private", "other/down"])
def test_partial_failures(client, bad):
    browser, _ = client
    good, bad = browser.post("/api/compare", json={"repos": ["a/b", bad]}).json()
    assert good["repo"] == "a/b" and "error" in bad


@pytest.mark.parametrize("repos", [["a/b", "A/B"], ["other"], ["a/b", "../bad"], ["a/b", "https://other.org/a/b"]])
def test_bad_repos(client, repos):
    browser, calls = client
    assert browser.post("/api/compare", json={"repos": repos}).status_code == 422
    assert not calls
