from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import app
from backend.services import LookupFailure


@pytest.fixture
def report(monkeypatch):
    now = datetime.now(timezone.utc)
    opened = now - timedelta(days=5)

    def pr(number, login, role, merged=False, kind="User"):
        return dict(number=number, user=dict(type=kind, login=login), author_association=role,
                    created_at=opened.isoformat(), state="closed",
                    merged_at=now.isoformat() if merged else None)

    def comment(login, role, hours, kind="User"):
        return dict(user=dict(type=kind, login=login), author_association=role,
                    created_at=(opened + timedelta(hours=hours)).isoformat())

    routes = {
        "": dict(full_name="org/project", pushed_at=now.isoformat(),
                 archived=False, private=False, stargazers_count=5),
        "/community/profile": {"files": {"contributing": {"html_url": "https://github.com/org/project/guide"}}},
        "/pulls": [pr(8, "alice", "NONE", True), pr(7, "bob", "CONTRIBUTOR"),
                   pr(6, "staff", "MEMBER", True), pr(5, "bot", "NONE", True, "Bot"),
                   {**pr(4, "ann", "NONE"), "state": "open"},
                   {**pr(3, "new", "NONE"), "state": "open", "created_at": now.isoformat()}],
        "/issues/8/comments": [comment("staff", "MEMBER", 4), comment("bot", "MEMBER", 1, "Bot"),
                               comment("alice", "MEMBER", 1), comment("visitor", "NONE", 1)],
        "/pulls/8/reviews": [{**comment("reviewer", "COLLABORATOR", 9),
                              "submitted_at": (opened + timedelta(hours=2)).isoformat()}],
        "/issues/7/comments": [comment("staff", "OWNER", 6)],
        "/pulls/7/reviews": [], "/issues/4/comments": [], "/pulls/4/reviews": [],
        "alice": {"items": [{"number": 8}]}, "bob": {"items": [{"number": 1}]},
        "first": {"total_count": 0, "items": []},
        "all": {"items": [dict(number=2, title="Update docs", state="open", labels=[],
                               repository_url="https://api.github.com/repos/org/project",
                               updated_at=now.isoformat(), comments=0)]},
    }

    async def read(url, **params):
        if url.endswith("/search/issues"):
            q = params["q"]
            assert "repo:org/project" in q
            if "author:" in q:
                assert params["order"] == "asc" and params["sort"] == "created"
                key = q.split("author:")[-1]
            else:
                key = "first" if "good first issue" in q else "all"
        else:
            key = url.removeprefix("https://api.github.com/repos/org/project")
        value = routes[key]
        if isinstance(value, Exception):
            raise value
        return value

    with TestClient(app) as browser:
        monkeypatch.setattr(app.state.service, "_read", read)
        yield browser, routes


@pytest.mark.parametrize("name", ["org/project", "github.com/org/project", "https://github.com/org/project/",
                                  "https://github.com/org/project.git", "https://github.com/org/project?tab=readme"])
def test_report_from_url(report, name):
    client, _ = report
    data = client.post("/api/report", json={"repo": name}).json()
    assert data["external"] == {"merged": 1, "closed": 2}
    assert data["first_time"] == {"merged": 1, "closed": 1}
    assert data["responses"] == {"median_hours": 4, "responded": 2, "checked": 3, "maintainers": 2}
    assert data["guide"].endswith("guide")
    assert data["good_first"] == 0 and data["issues"][0]["number"] == 2
    assert data["verdict"] == "Worth exploring"


def test_report_without_open_tasks(report):
    client, routes = report
    routes["all"]["items"] = []
    routes["/pulls"] = []
    result = client.post("/api/report", json={"repo": "org/project"}).json()
    assert result["issues"] == [] and result["responses"]["median_hours"] is None
    assert result["first_time"]["closed"] == 0
    assert result["verdict"] == "Check with the team"


def test_report_first_only(report):
    client, routes = report
    routes["first"] = {"items": routes.pop("all")["items"], "total_count": 23}
    data = client.post("/api/report", json={"repo": "org/project"}).json()
    assert data["good_first"] == 23 and len(data["issues"]) == 1
    assert data["verdict"] == "Worth a first contribution"


def test_report_partial_data(report):
    client, routes = report
    routes["/pulls/7/reviews"] = routes["first"] = routes["alice"] = LookupFailure("Try later.", 429)
    data = client.post("/api/report", json={"repo": "org/project"}).json()
    assert data["issues"] is None and data["good_first"] is None
    assert data["first_time"]["closed"] == 0
    assert data["responses"]["median_hours"] == 2
    assert len(data["warnings"]) == 3


def test_report_archived_and_missing_pr_data(report):
    client, routes = report
    routes[""]["archived"] = True
    routes["/pulls"] = routes["/community/profile"] = LookupFailure("Unavailable")
    data = client.post("/api/report", json={"repo": "org/project"}).json()
    assert data["verdict"] == "Look elsewhere"
    assert not data["guide_checked"] and data["external"] is None and not data["issues"]


def test_reject_bad_repo(report):
    client, routes = report
    for name in ["https://example.org/org/project", "broken", "owner/..", "github.com/no-repo"]:
        assert client.post("/api/report", json={"repo": name}).status_code == 422
    routes[""]["private"] = True
    assert client.post("/api/report", json={"repo": "org/project"}).status_code == 404
