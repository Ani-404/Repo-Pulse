"""Freeze the reply model, calibrate on past predictions and test on new projects."""
import json

import numpy as np
import pandas as pd
from scipy.special import expit
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

from backend.forecast import ARTIFACTS as OUT, artifact as load_artifact, forecast, score
from ml.dataset import OUTPUT as DATA

TARGET = "team_reply_7d"
FEATURES = [
    "prior_prs", "prior_labeled", "prior_replied", "past_rate",
    "arrivals_7d", "weekly_volume_change", "awaiting_reply_30d", "responders_30d",
    "top_responder_share_30d", "median_reply_hours_30d", "hours_since_reply_30d",
    "reply_rate_30d", "merge_rate_90d",
]
TEST = pd.Timestamp("2025-04-01", tz="UTC")
GAP = pd.Timedelta(days=7)


def booster():
    return HistGradientBoostingClassifier(max_leaf_nodes=15, min_samples_leaf=100,
                                          early_stopping=False, random_state=42)


def fit(earlier, cutoff=TEST):
    # Fit a sigmoid to out-of-time logits, never to in-sample scores.
    logits, outcomes = [], []
    for start in (cutoff - pd.DateOffset(months=4), cutoff - pd.DateOffset(months=2)):
        train = earlier[earlier.opened_at < start - GAP]
        valid = earlier[(earlier.opened_at >= start) & (earlier.opened_at < start + pd.DateOffset(months=2))]
        model = booster().fit(train[FEATURES], train[TARGET])
        logits.extend(model.decision_function(valid[FEATURES]))
        outcomes.extend(valid[TARGET])
    sigmoid = LogisticRegression().fit(np.array(logits).reshape(-1, 1), outcomes)
    final = booster().fit(earlier[FEATURES], earlier[TARGET])
    return final, float(sigmoid.coef_[0, 0]), float(sigmoid.intercept_[0])


def export(model, slope, offset, cutoff=TEST):
    # Numeric features only. Each internal node stores its split and training counts.
    trees = []
    for tree, in model._predictors:
        nodes = []
        for node in tree.nodes:
            if node["is_categorical"]:
                raise ValueError("Only numeric splits can be exported")
            if node["is_leaf"]:
                nodes.append([int(node["count"]), float(node["value"])])
            else:
                nodes.append([int(node["count"]), int(node["feature_idx"]), float(node["num_threshold"]),
                              bool(node["missing_go_to_left"]), int(node["left"]), int(node["right"])])
        trees.append(nodes)
    return dict(features=FEATURES, trees=trees, base=float(model._baseline_prediction[0, 0]),
                slope=slope, offset=offset, trained_before=str((cutoff - GAP).date()))


def evaluate(data, model, slope, offset, baseline):
    y = data[TARGET].to_numpy()
    logits = model.decision_function(data[FEATURES])
    predictions = {
        "history": ((data.prior_replied + 5 * baseline) / (data.prior_labeled + 5)).to_numpy(),
        "raw": expit(logits), "calibrated": expit(slope * logits + offset),
    }
    report = dict(prs=len(data), repositories=data.repo.nunique(), observed=float(y.mean()))
    losses = {}
    for name, p in predictions.items():
        loss = pd.Series((y - p) ** 2, index=data.index)
        losses[name] = loss.groupby(data.repo).mean()
        bins = np.minimum((p * 10).astype(int), 9)
        ece = sum(abs((p - y)[bins == i].sum()) for i in range(10)) / len(y)
        report[name] = dict(brier=float(loss.mean()), repo_brier=float(losses[name].mean()),
                            auc=float(roc_auc_score(y, p)), ece=float(ece), predicted=float(p.mean()))
    # Each reserved project has a unique owner. Resample paired project errors.
    delta = (losses["history"] - losses["calibrated"]).to_numpy()
    draws = np.random.default_rng(134).choice(delta, size=(20000, len(delta))).mean(axis=1)
    report["repo_brier_gain_95pct"] = np.quantile(draws, [.025, .975]).tolist()
    return report


def package(train, model, slope, offset, cutoff=TEST):
    artifact = export(model, slope, offset, cutoff)
    # Reference for monitoring score distribution without logging user lookups.
    reference = train[train.prior_labeled.ge(5) & train.prior_labeled.ge(.8 * train.prior_prs)]
    probabilities = expit(slope * model.decision_function(reference[FEATURES]) + offset)
    bins, _ = np.histogram(probabilities, bins=5, range=(0, 1))
    artifact["reference"] = (bins / bins.sum()).tolist()
    # Verify the portable scorer against the original estimator, including missing inputs.
    check = train[FEATURES].sample(24, random_state=42)
    # Preserve exact float thresholds on export, including repeating fractions.
    portable = [score(artifact, row)[0] for row in check.astype(object).where(check.notna(), None).to_dict("records")]
    np.testing.assert_allclose(portable, expit(slope * model.decision_function(check) + offset), atol=1e-8)
    return artifact


def main():
    rows = pd.read_csv(DATA, parse_dates=["opened_at"])
    rows["past_rate"] = rows.prior_replied / rows.prior_labeled.replace(0, np.nan)
    known = rows.dropna(subset=[TARGET])
    train = known[(known.split == "train") & (known.opened_at < TEST - GAP)]
    test = known[(known.split == "holdout") & (known.opened_at >= TEST)]
    def owners(df):
        return set(df.repo.str.lower().str.split("/").str[0])

    if owners(train) & owners(test):
        raise ValueError("Project owner shared between training and test")
    model, slope, offset = fit(train)
    report = evaluate(test, model, slope, offset, train[TARGET].mean())
    report.update(train_prs=len(train), test_start=str(TEST.date()), test_end=str(test.opened_at.max().date()))
    print(json.dumps(report, indent=2))
    artifact = package(train, model, slope, offset)
    examples_path = OUT.parent / "static" / "examples.json"
    demo = json.loads(examples_path.read_text(encoding="utf-8"))
    # Keep only the two frozen examples used by the website.
    names = {row["repo"].lower() for row in demo["compare"]}
    eligible = rows[(rows.opened_at >= TEST) & rows.repo.str.lower().isin(names)]
    recent = eligible.sort_values("opened_at").groupby("repo").tail(1)
    replays = {}
    for _, row in recent.iterrows():
        if row.prior_labeled < 5 or row.prior_labeled < .8 * row.prior_prs:
            continue
        inputs = {name: None if pd.isna(row[name]) else float(row[name]) for name in FEATURES}
        replays[row.repo.lower()] = dict(date=str(row.opened_at.date()), pr=int(row.pr), inputs=inputs)
    if set(replays) != names:
        raise ValueError("Missing historical inputs for a demo repository")
    OUT.mkdir(exist_ok=True)
    (OUT / "replays.json").write_text(json.dumps(replays, allow_nan=False, separators=(",", ":")) + "\n")
    (OUT / "reply_model.json").write_text(json.dumps(artifact, allow_nan=False, separators=(",", ":")) + "\n")
    (OUT / "evaluation.json").write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
    load_artifact.cache_clear()
    for row in demo["compare"]:
        sample = replays[row["repo"].lower()]
        row["reply"] = forecast(sample["inputs"], sample["date"], replay_pr=sample["pr"])
        row["reply"]["reason"] = "Example from a past pull request."
    examples_path.write_text(json.dumps(demo, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
