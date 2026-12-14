"""Collect recent public PRs and evaluate a challenger without changing the running model."""
import argparse
import asyncio
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from ml.dataset import write_csv
from backend.features import DAY, HISTORY, WEEK
from backend.github_history import GitHubHistory, IncompleteHistory, UnavailableRepo, github_token, inputs_at
from ml.model_gate import digest, improves
from ml.train import GAP, OUT, TARGET, evaluate, fit, package

ROOT = Path(__file__).resolve().parents[1]
RECENT = ROOT / "data" / "recent.csv"


def examples(repo, split, threads, now):
    for number, thread in threads.items():
        opened = thread.opened
        if not now - 365 * DAY <= opened < now - WEEK:
            continue
        outcome = thread.at(opened + WEEK + 1).outcome
        yield dict(repo=repo, split=split, pr=number,
                   opened_at=datetime.fromtimestamp(opened, timezone.utc).isoformat(),
                   **inputs_at(threads, opened),
                   team_reply_7d=None if outcome == "unknown" else int(outcome == "reply"))


async def collect(now):
    token = github_token()
    if not token:
        raise SystemExit("Set GITHUB_TOKEN for the authenticated training collector.")
    cache = RECENT.parent / "refresh-cache" / str(now // DAY)
    cache.mkdir(parents=True, exist_ok=True)
    slots = asyncio.Semaphore(2)
    retry = []
    async with httpx.AsyncClient() as client:
        github = GitHubHistory(client, token, wait_for_limit=True)
        async def project(row):
            repo = row["repo"]
            path = cache / (digest(repo.encode()) + ".json")
            if path.exists():
                return json.loads(path.read_text())
            async with slots:
                try:
                    threads = await github.collect(repo, now - 365 * DAY - HISTORY)
                except UnavailableRepo:
                    print(f"Skipping unavailable project {repo}")
                    return []
                except IncompleteHistory:
                    print(f"Interrupted history for {repo}, scheduling another attempt.", flush=True)
                    retry.append(row)
                    return []
            batch = list(examples(repo, row["split"], threads, now))
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(batch, allow_nan=False))
            tmp.replace(path)
            print(f"{repo} | {len(batch)} PRs", flush=True)
            return batch
        with Path(__file__).with_name("repos.csv").open() as roster:
            batches = await asyncio.gather(*(project(row) for row in csv.DictReader(roster)))
        if retry:
            pending, retry = retry, []
            batches.extend(await asyncio.gather(*(project(row) for row in pending)))
            if retry:
                raise IncompleteHistory("Incomplete projects: " + ", ".join(r["repo"] for r in retry))
    rows = [row for batch in batches for row in batch]
    if not rows:
        raise ValueError("No recent examples collected")
    RECENT.parent.mkdir(exist_ok=True)
    write_csv(RECENT, rows)


def predict(model, frame):
    """Vectorized traversal of the exact numeric artifact currently in production."""
    x = frame[model["features"]].to_numpy(dtype=float)
    logits = np.full(len(frame), model["base"], dtype=float)
    for tree in model["trees"]:
        indices = np.zeros(len(frame), dtype=int)
        for i, node in enumerate(tree):
            mask = indices == i
            if len(node) == 2:
                logits[mask] += node[1]
            else:
                _, feature, threshold, missing_left, left, right = node
                values = x[mask, feature]
                choose_left = np.where(np.isnan(values), missing_left, values <= threshold)
                indices[mask] = np.where(choose_left, left, right)
    return 1 / (1 + np.exp(-(model["slope"] * logits + model["offset"])))


def compare(train, test, incumbent, cutoff):
    if len(train) < 1000 or len(test) < 100 or test.repo.nunique() < 10:
        raise ValueError("Insufficient recent data to evaluate a replacement.")
    if train.opened_at.max() >= cutoff - GAP or test.opened_at.min() < cutoff:
        raise ValueError("Invalid training or evaluation window")
    if set(train.repo.str.lower().str.split("/").str[0]) & set(test.repo.str.lower().str.split("/").str[0]):
        raise ValueError("Shared owners across training and test groups")
    model, slope, offset = fit(train, cutoff)
    candidate = package(train, model, slope, offset, cutoff)
    report = evaluate(test, model, slope, offset, train[TARGET].mean())
    old = (predict(incumbent, test) - test[TARGET]) ** 2
    new = (predict(candidate, test) - test[TARGET]) ** 2
    np.testing.assert_allclose(new.mean(), report["calibrated"]["brier"], atol=1e-8)
    report["incumbent"] = dict(brier=float(old.mean()), repo_brier=float(old.groupby(test.repo).mean().mean()))
    report["start"] = str(cutoff.date())
    report["train_prs"] = len(train)
    return candidate, report


def run(now, destination):
    data = pd.read_csv(RECENT, parse_dates=["opened_at"]).dropna(subset=[TARGET])
    data["past_rate"] = data.prior_replied / data.prior_labeled.replace(0, np.nan)
    data = data[(data.prior_labeled >= 5) & (data.prior_labeled >= .8 * data.prior_prs)]
    if data.duplicated(["repo", "pr"]).any():
        raise ValueError("Duplicate PRs")
    end = pd.Timestamp(now - WEEK, unit="s", tz="UTC").normalize()
    if data.opened_at.max() < end - GAP:
        raise ValueError("Recent dataset is stale")
    active = (OUT / "reply_model.json").read_bytes()
    incumbent = json.loads(active)
    reports = []
    for start in [end - pd.Timedelta(days=120), end - pd.Timedelta(days=60)]:
        train = data[(data.split == "train") & (data.opened_at < start - GAP)]
        test = data[(data.split == "holdout") & (data.opened_at >= start)
                    & (data.opened_at < start + pd.Timedelta(days=60))]
        candidate, report = compare(train, test, incumbent, start)
        reports.append(report)
    encoded = (json.dumps(candidate, allow_nan=False, separators=(",", ":")) + "\n").encode()
    summary = dict(windows=reports, incumbent_sha256=digest(active), candidate_sha256=digest(encoded))
    destination.mkdir(parents=True, exist_ok=False)
    (destination / "evaluation.json").write_text(json.dumps(summary, indent=2, allow_nan=False))
    print(json.dumps(summary, indent=2))
    if not improves(reports):
        print("Retaining incumbent. No model published.")
        return
    (destination / "reply_model.json").write_bytes(encoded)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reuse-data", action="store_true", help="Use an existing fresh recent.csv")
    parser.add_argument("--output", type=Path, default=ROOT / "candidate")
    args = parser.parse_args()
    now = int(datetime.now(timezone.utc).timestamp())
    if not args.reuse_data:
        asyncio.run(collect(now))
    run(now, args.output)
