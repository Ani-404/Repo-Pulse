from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import app
from services import package_names, project_repo


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "local-test")
    with TestClient(app) as browser:
        calls = []

        async def fake_get(url, *, headers, params):
            calls.append((url, params))
            req = httpx.Request("GET", url)
            if url.startswith("https://pypi.org/"):
                assert not headers
                return httpx.Response(200, request=req, json={"info": {"project_urls": {"Source": "https://github.com/a/b"}}})
            if url.startswith("https://registry.npmjs.org/"):
                assert not headers
                return httpx.Response(200, request=req, json={"repository": {"url": "git+https://github.com/c/d.git"}})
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
        yield browser, calls


def test_demo_without_upstream(client):
    browser, calls = client
    assert browser.get("/health").json() == {"status": "healthy"}
    assert "Find your next contribution" in browser.get("/").text
    sample = browser.get("/static/examples.json").json()
    assert sample["discover"] and len(sample["compare"]) == 2 and sample["audit"]["packages"]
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


def test_audit(client):
    browser, calls = client
    audit = browser.post("/api/audit", json={"manifest": "foo[bar]>=1 # demo\n-r local\nFoo\n"}).json()
    assert audit["skipped"] == 1 and audit["packages"][0]["repo"] == "a/b"
    audit = browser.post("/api/audit", json={"manifest": '{"dependencies":{"@team/foo":"^2"}}'}).json()
    assert audit["packages"][0]["status"] == "Archived"
    assert any("@team%2Ffoo" in url for url, _ in calls)


@pytest.mark.parametrize("manifest", ["", "{}", "{oops", "-r packages.txt", "pkg @ https://example.org/private"])
def test_bad_manifests(client, manifest):
    browser, calls = client
    assert browser.post("/api/audit", json={"manifest": manifest}).status_code == 422
    assert not calls


def test_audit_limit_and_source_selection():
    _, names, skipped = package_names("\n".join("pkg" + str(n) for n in range(15)))
    assert len(names) == 10 and skipped == 5
    repo = project_repo("PyPI", {"info":{"project_urls":{
        "Homepage":"https://github.com/a/docs", "Source code":"https://github.com/a/b/tree/main"}}})
    assert repo == "a/b"
    assert project_repo("npm", {"repository":"https://example.org/a/b"}) is None
