import pytest

from ml.model_gate import digest, improves, verify


def test_both_windows_must_improve_and_match_production():
    current, candidate = b"original", b"replacement"
    window = {"incumbent": {"brier": .18, "repo_brier": .19},
              "history": {"repo_brier": .20}, "prs": 250, "repositories": 15,
              "calibrated": {"brier": .17, "repo_brier": .18}}
    report = dict(windows=[window, window], incumbent_sha256=digest(current),
                  candidate_sha256=digest(candidate))
    verify(current, candidate, report)
    for old, new in [(b"another model", candidate), (current, b"untested")]:
        with pytest.raises(ValueError):
            verify(old, new, report)
    assert not improves([window])
    for change in [{"prs": 99}, {"repositories": 9}, {"history": {"repo_brier": .16}},
                   {"calibrated": {"repo_brier": .19, "brier": .16}},
                   {"calibrated": {"repo_brier": .17, "brier": .20}}]:
        with pytest.raises(ValueError):
            verify(current, candidate, {**report, "windows": [window, {**window, **change}]})
