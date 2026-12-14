"""Fail deployment of an untested replacement or a stale candidate."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path


def improves(reports):
    return len(reports) == 2 and all(
        row["calibrated"]["repo_brier"] < min(row["incumbent"]["repo_brier"], row["history"]["repo_brier"])
        and row["calibrated"]["brier"] <= row["incumbent"]["brier"]
        and row["prs"] >= 100 and row["repositories"] >= 10 for row in reports)


def digest(data):
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def verify(old, new, report):
    if digest(old) == digest(new):
        return
    if (report.get("incumbent_sha256") != digest(old)
            or report.get("candidate_sha256") != digest(new)
            or not improves(report.get("windows", []))):
        raise ValueError("No passing comparison for this model and its predecessor")


if __name__ == "__main__":
    base = sys.argv[1]
    model = "artifacts/reply_model.json"
    if base.strip("0"):
        subprocess.run(["git", "rev-parse", "--verify", base + "^{commit}"], check=True)
        if subprocess.check_output(["git", "ls-tree", base, "--", model]):
            previous = subprocess.check_output(["git", "show", f"{base}:{model}"])
            verify(previous, Path(model).read_bytes(), json.loads(Path("artifacts/evaluation.json").read_text()))
