"""Shared, point-in-time features for archived and live external PRs."""
from collections import Counter
from dataclasses import dataclass
from statistics import median

# Some automation uses ordinary accounts rather than GitHub App logins.
AUTOMATION = {"bors", "rustbot", "rfcbot", "vue-bot", "scikit-learn-bot", "cliautomation"}
DAY = 86400
WEEK = 7 * DAY
HISTORY = 90 * DAY


def is_person(actor):
    return bool(actor) and not actor.endswith("[bot]") and actor not in AUTOMATION


@dataclass
class Pull:
    opened: int
    author: str
    status: str = "open"
    first_reply: int | None = None
    responder: str | None = None
    outcome: str = "none"


def snapshot(history, now):
    """All windows refer to the opening times of earlier external PRs."""
    mature = [p for p in history if p.opened + WEEK < now and p.outcome != "unknown"]
    recent = [p for p in history if p.opened >= now - 30 * DAY]
    recent_mature = [p for p in mature if p.opened >= now - 30 * DAY]
    answered = [p for p in recent if p.first_reply is not None]
    responders = Counter(p.responder for p in answered)
    closed = [p for p in history if p.status != "open"]
    arrivals = sum(p.opened >= now - WEEK for p in recent)
    previous = sum(now - 5 * WEEK <= p.opened < now - WEEK for p in history)
    return {
        "prior_prs": sum(p.opened + WEEK < now for p in history),
        "prior_labeled": len(mature),
        "prior_replied": sum(p.outcome != "none" for p in mature),
        "arrivals_7d": arrivals,
        "weekly_volume_change": arrivals - previous / 4,
        "awaiting_reply_30d": sum(p.status == "open" and p.first_reply is None for p in recent),
        "responders_30d": len(responders),
        "top_responder_share_30d": max(responders.values()) / len(answered) if answered else None,
        "median_reply_hours_30d": median(p.first_reply - p.opened for p in answered) / 3600 if answered else None,
        "hours_since_reply_30d": (now - max(p.first_reply for p in answered)) / 3600 if answered else None,
        "reply_rate_30d": (sum(p.outcome != "none" for p in recent_mature) / len(recent_mature)
                           if recent_mature else None),
        "merge_rate_90d": sum(p.status == "merged" for p in closed) / len(closed) if closed else None,
    }
