import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from backend.features import DAY, WEEK
from backend.github_history import GitHubHistory, HistoryError, inputs_at, thread_from_nodes
from backend.services import RepoPulse


NOW = int(datetime.now(timezone.utc).timestamp())


def date(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def page(nodes, cursor=None):
    return {"nodes": nodes, "pageInfo": {"endCursor": cursor, "hasNextPage": bool(cursor)}}


def pr(n):
    return {"number": n, "author": {"login": "external", "__typename": "User"},
            "authorAssociation": "NONE", "createdAt": date(NOW - 14 * DAY),
            "updatedAt": date(NOW), "timelineItems": page([])}


def review(actor="owner", when=NOW - DAY * 12):
    return {"__typename": "PullRequestReview", "authorAssociation": "OWNER",
            "submittedAt": date(when), "author": {"login": actor, "__typename": "User"}}


def test_pagination_cache_and_incremental_refresh(monkeypatch):
    monkeypatch.setattr("backend.services.github_token", lambda: "test-only")
    calls = []

    def handler(request):
        assert request.headers["Authorization"] == "Bearer test-only"
        variables = json.loads(request.content)["variables"]
        calls.append(variables)
        result = {"visibility": "PUBLIC"}
        if "number" in variables:
            assert variables["after"] == "more-comments"
            result["pullRequest"] = {"timelineItems": page([review()])}
        elif variables["order"] == "UPDATED_AT":
            result["pullRequests"] = page([{**pr(2), "timelineItems": page([review()])}])
        elif variables["after"] == "more-prs":
            result["pullRequests"] = page([pr(n) for n in range(51, 107)])
        else:
            items = [pr(n) for n in range(1, 51)]
            items[0]["timelineItems"] = page([review("external")], "more-comments")
            result["pullRequests"] = page(items, "more-prs")
        return httpx.Response(200, json={"data": {"repository": result}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            svc = RepoPulse(client)
            a, b = await asyncio.gather(svc._forecast("org/repo"), svc._forecast("Org/Repo"))
            assert len(calls) == 3 and a == b
            assert a["source"] == "graphql" and a["checked"] == 106 and a["replies"] == 1
            stamp, value, threads, _ = svc.forecasts["org/repo"]
            old = stamp - 7 * 3600
            svc.forecasts["org/repo"] = (old, value, threads, old)
            updated = await svc._forecast("org/repo")
            assert updated["replies"] == 2 and updated["checked"] == 106
            assert len(calls) == 4 and calls[-1]["order"] == "UPDATED_AT"
            svc.forecasts["org/repo"] = (old, value, threads, stamp - 2 * DAY)
            await svc._forecast("org/repo")
            assert len(calls) == 7 and calls[-3]["order"] == "CREATED_AT"

    asyncio.run(run())


@pytest.mark.parametrize("result", [
    {"data": {"repository": None}},
    {"data": {"repository": {"visibility": "PRIVATE"}}},
    {"errors": [{"message": "secret detail"}], "data": {"repository": {}}},
])
def test_incomplete_or_private_response_is_never_scored(result, monkeypatch):
    async def no_delay(seconds):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_delay)
    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=result))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(HistoryError) as err:
                await GitHubHistory(client, "secret").collect("org/name", NOW)
            assert "secret" not in str(err.value)
    asyncio.run(run())


def test_replay_uses_only_information_available_at_opening():
    events = [review("external"), review("robot[bot]"), review(when=NOW + WEEK),
              {"__typename": "ClosedEvent", "createdAt": date(NOW + DAY)},
              {"__typename": "ReopenedEvent", "createdAt": date(NOW + 2 * DAY)},
              {"__typename": "MergedEvent", "createdAt": date(NOW + 8 * DAY)}]
    thread = thread_from_nodes(NOW, "external", events)
    assert thread.at(NOW + DAY + 1).status == "closed"
    assert thread.at(NOW + WEEK).status == "open"
    assert thread.at(NOW + WEEK).outcome == "none"
    assert thread.at(NOW + WEEK + 1).outcome == "reply"
    assert inputs_at({1: thread}, NOW + WEEK + 1)["merge_rate_90d"] is None
    assert inputs_at({1: thread}, NOW + 9 * DAY)["merge_rate_90d"] == 1


def test_truncated_page_retries_same_cursor_with_smaller_batch(monkeypatch):
    calls = []

    async def no_delay(seconds):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_delay)

    def handler(request):
        variables = json.loads(request.content)["variables"]
        calls.append((variables["after"], variables.get("size", 100)))
        if len(calls) == 2:
            return httpx.Response(200, content=b'{"data":')
        prs = page([pr(1)], "second") if len(calls) == 1 else page([pr(2)])
        result = {"visibility": "PUBLIC", "pullRequests": prs}
        return httpx.Response(200, json={"data": {"repository": result}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            threads = await GitHubHistory(client, "test-only").collect("org/name", NOW - 90 * DAY)
            assert set(threads) == {1, 2}
            assert calls == [(None, 100), ("second", 100), ("second", 50)]

    asyncio.run(run())


def test_rate_limit_waits_for_training_only(monkeypatch):
    limited = httpx.Response(429, headers={"Retry-After": "80"})
    success = {"visibility": "PUBLIC", "pullRequests": page([])}
    responses = iter([limited, limited, httpx.Response(200, json={"data": {"repository": success}})])

    async def run():
        transport = httpx.MockTransport(lambda request: next(responses))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(HistoryError, match="limit"):
                await GitHubHistory(client, "test-only").collect("org/name", NOW)
            training = GitHubHistory(client, "test-only", wait_for_limit=True)
            waits = []

            async def elapsed(seconds):
                waits.append(seconds)
                training.resume_at = 0

            monkeypatch.setattr(asyncio, "sleep", elapsed)
            assert await training.collect("org/name", NOW) == {}
            assert len(waits) == 1 and 79 < waits[0] <= 80

    asyncio.run(run())
