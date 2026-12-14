"""Small, dependency-free scorer for the exported numeric gradient-boosted trees."""
import json
import logging
from functools import lru_cache
from math import exp, sqrt
from pathlib import Path

ARTIFACTS = Path(__file__).resolve().parents[1] / "artifacts"
LABELS = {
    "prior_prs": "Earlier PR volume", "prior_labeled": "PRs with known outcomes",
    "prior_replied": "Earlier replies", "past_rate": "90-day reply rate",
    "arrivals_7d": "New PRs this week", "weekly_volume_change": "Change in PR volume",
    "awaiting_reply_30d": "Unanswered open PRs", "responders_30d": "Active responders",
    "top_responder_share_30d": "Reliance on one responder",
    "median_reply_hours_30d": "Typical reply time", "hours_since_reply_30d": "Time since last reply",
    "reply_rate_30d": "Recent reply rate", "merge_rate_90d": "Merge rate",
}


@lru_cache
def artifact(filename):
    return json.loads((ARTIFACTS / filename).read_text(encoding="utf-8"))


class ScoreMonitor:
    """Track live traffic mix in memory, excluding examples and abstentions."""
    def __init__(self):
        self.bins = [0] * 5

    def observe(self, reply):
        if reply.get("replay_pr") or "probability" not in reply:
            return
        self.bins[min(int(reply["probability"] * 5), 4)] += 1
        if sum(self.bins) == 100:
            reference = artifact("reply_model.json")["reference"]
            shift = sum(abs(n / 100 - p) for n, p in zip(self.bins, reference)) / 2
            logging.getLogger("uvicorn.error").log(
                logging.WARNING if shift >= .2 else logging.INFO,
                "reply_score_drift n=100 total_variation=%.3f bins=%s", shift, self.bins)
            self.bins = [0] * 5


def tree_effects(tree, values, effects):
    """Exact path-dependent Shapley attribution for one tree on the logit scale."""
    def visit(index, path):
        node = tree[index]
        if len(node) == 2:
            # For each split feature, average over all possible predecessor sets.
            # A known feature follows the sample, an unknown one follows node counts.
            for feature, (absent, present) in path.items():
                weights = [1.0]
                for other, (a, b) in path.items():
                    if other == feature:
                        continue
                    # Integral of the product of a + (b-a)t on [0,1] gives
                    # each predecessor set its Shapley weight.
                    weights.append(0.0)
                    for k in range(len(weights) - 1, 0, -1):
                        weights[k] = weights[k] * a + weights[k-1] * (b-a)
                    weights[0] *= a
                effects[feature] += node[1] * (present - absent) * sum(
                    w / (k + 1) for k, w in enumerate(weights))
            return node[1]
        count, feature, threshold, missing_left, left, right = node
        value = values[feature]
        go_left = missing_left if value is None else value <= threshold
        absent, present = path.get(feature, (1.0, 1.0))
        result = 0.0
        for child, chosen in ((left, go_left), (right, not go_left)):
            branch = path.copy()
            branch[feature] = (absent * tree[child][0] / count, present * chosen)
            leaf = visit(child, branch)
            if chosen:
                result = leaf
        return result

    return visit(0, {})


def score(model, inputs):
    values = [inputs[name] for name in model["features"]]
    effects = [0.0] * len(values)
    raw = model["base"] + sum(tree_effects(tree, values, effects) for tree in model["trees"])
    probability = 1 / (1 + exp(-(model["slope"] * raw + model["offset"])))
    return probability, {name: model["slope"] * effect for name, effect in zip(model["features"], effects)}


def wilson(replies, total):
    """95% Wilson interval for the observed fraction, not the ML prediction."""
    p, z = replies / total, 1.96
    center = p + z*z / (2*total)
    radius = z * sqrt((p*(1-p) + z*z/(4*total)) / total)
    return [round((center + sign*radius) / (1 + z*z/total), 4) for sign in (-1, 1)]


def forecast(inputs, as_of, *, replay_pr=None):
    n, replies = inputs["prior_labeled"], inputs["prior_replied"]
    if n < 5 or n < .8 * inputs["prior_prs"]:
        return {"reason": "Too few PRs with known outcomes in the last 90 days."}
    inputs = {**inputs, "past_rate": replies / n}
    model = artifact("reply_model.json")
    probability, effects = score(model, inputs)
    top = sorted(effects, key=lambda name: abs(effects[name]), reverse=True)[:3]
    return {
        "probability": round(probability, 4), "as_of": as_of, "replay_pr": replay_pr,
        "replies": replies, "checked": n, "observed_interval": wilson(replies, n),
        "drivers": [{"label": LABELS[name], "effect": round(effects[name], 4)}
                    for name in top if abs(effects[name]) >= .01],
        "trained_before": model["trained_before"],
    }
