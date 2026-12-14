"""Contribution evidence derived from public GitHub PRs, reviews and comments."""
from datetime import datetime, timedelta
from statistics import median

TEAM = {"COLLABORATOR", "MEMBER", "OWNER"}
EXTERNAL = {"CONTRIBUTOR", "FIRST_TIMER", "FIRST_TIME_CONTRIBUTOR", "NONE"}


def human(item):
    user = item.get("user") or {}
    return user.get("login") if user.get("type") == "User" else None


def external_prs(pulls):
    return [p for p in pulls if human(p) and not p.get("draft") and p.get("author_association") in EXTERNAL]


def merge_counts(pulls):
    closed = [p for p in pulls if p["state"] == "closed"]
    return {"merged": sum(bool(p.get("merged_at")) for p in closed), "closed": len(closed)}


def response_stats(pulls, threads, now):
    """Only complete threads enter the median. Never turn a missing reply into zero hours."""
    cutoff = now - timedelta(days=90)
    team = {human(p) for p in pulls if human(p) and p.get("author_association") in TEAM
            and datetime.fromisoformat(p["created_at"]) >= cutoff}
    hours, checked = [], 0
    for pr, comments, reviews in threads:
        if comments is None or reviews is None:
            continue
        checked += 1
        start = datetime.fromisoformat(pr["created_at"])
        replies = []
        for item in comments + reviews:
            login = human(item)
            when = item.get("submitted_at") or item.get("created_at")
            if not login or login == human(pr) or not when or item.get("author_association") not in TEAM:
                continue
            timestamp = datetime.fromisoformat(when)
            if timestamp < start:
                continue
            if timestamp >= cutoff:
                team.add(login)
            replies.append(timestamp)
        if replies:
            hours.append((min(replies) - start).total_seconds() / 3600)
    return {
        "median_hours": round(median(hours), 2) if hours else None,
        "responded": len(hours), "checked": checked, "maintainers": len(team),
    }


def recommendation(report):
    if report["status"] == "Archived":
        return "Look elsewhere", "This project is archived. Check its README for a successor."
    if report["status"] == "Quiet":
        return "Ask before starting", "No pushes in at least 180 days. Confirm that someone can review a change."
    merges = report["external"]
    replies = report["responses"]
    if replies and replies["checked"] >= 3 and not replies["responded"]:
        return "Ask before starting", "No team replies appeared on the PRs checked. Confirm reviewer availability first."
    if merges and merges["closed"] >= 5 and not merges["merged"]:
        return "Check the contribution rules", "None of the sampled closed external PRs merged. Discuss your approach before coding."
    if report["status"] == "Recent" and merges and merges["merged"] and replies["responded"]:
        reason = "The project has recent pushes, team replies and merged external contributions."
        if report["good_first"]:
            return "Worth a first contribution", reason + " Start with an unassigned good first issue."
        return "Worth exploring", reason + " Confirm the scope of a small issue with the team."
    return "Check with the team", "The signals are limited or mixed. Ask whether the issue is still available before investing time."
