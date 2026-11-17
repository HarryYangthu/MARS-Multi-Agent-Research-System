"""Verification parity and historical-result compatibility regressions."""

import copy
import json
import statistics
from types import SimpleNamespace

import pytest

from mars import api
from mars_app import hpo, verify


METRICS = {"primary": "score", "fields": {"score": {"better": "lower"}, "quality": {"better": "higher"}}}


def verification(candidate=0.5, baseline=1.0):
    return {
        "steps": 0,
        "metrics": METRICS,
        "implementation": {"ok": True, "measure_checks": {"branches": {"rows": {"A": {"value": 1}, "B": {}}}}},
        "results": {
            "set-a": {
                "candidate": {"ok": True, "metrics": {"score": candidate}},
                "baseline": {"ok": True, "metrics": {"score": baseline}},
            }
        },
    }


@pytest.mark.parametrize(
    "gate,candidate,baseline,expected",
    [
        ({"metric": "score", "max": 0.1, "acceptable": 0.2}, 0.5, 1.0, False),
        ({"metric": "score", "max_worse": 0}, 2e-11, 1e-11, False),
        ({"metric": "score", "max_worse": 0.1, "relative": True}, 109.0, 100.0, True),
        ({"metric": "score", "min": 0.4}, 0.5, 1.0, True),
        ({"metric": "quality", "min": 0.4}, 0.5, 1.0, False),
        ({"check": "branches", "field": "rows.*.value", "max": 2}, 0.5, 1.0, False),
    ],
)
def test_b03_verification_uses_kernel_threshold_semantics(gate, candidate, baseline, expected):
    job = verification(candidate, baseline)
    before = copy.deepcopy(job)
    compared = verify.compare(job, {"targets": {"gates": [gate]}})
    assert compared["all_ok"] is expected
    assert job == before


def test_b03_compare_preserves_full_precision():
    compared = verify.compare(verification(2e-11, 1e-11), {"targets": {"gates": [{"metric": "score", "max_worse": 0}]}})
    assert compared["datasets"]["set-a"]["metrics"]["score"]["worse_by"] == 1e-11


def test_b03_manager_calls_injected_public_api_and_preserves_saved_conclusion(tmp_path):
    root = tmp_path / "verify"
    vid = "20261117-010203-abcd"
    directory = root / vid
    directory.mkdir(parents=True)
    saved = {"id": vid, "run_id": "legacy", "stage": "done", "all_ok": True, **verification()}
    path = directory / "job.json"
    path.write_text(json.dumps(saved))
    before, calls = path.read_bytes(), []
    sentinel = {"all_ok": True, "datasets": {}, "metrics": METRICS, "check_gates": {}, "full_budget": True}

    def compare(job, contract, **kwargs):
        calls.append((job, contract, kwargs))
        return sentinel

    manager = verify.VerifyManager(
        root, tmp_path / "runs", lambda selected: SimpleNamespace(list=lambda: [], compare_verification=compare)
    )
    result = manager.detail(vid)
    assert result["comparison"] == sentinel and len(calls) == 1
    assert path.read_bytes() == before


def test_b03_readonly_api_keeps_recorded_historical_verdict():
    compared = api.compare_verification(
        {**verification(), "stage": "done", "all_ok": True},
        {"targets": {"gates": [{"metric": "score", "max": 0.1}]}},
        historical=True,
    )
    assert compared["all_ok"] is True
    unknown = api.compare_verification({**verification(), "stage": "done"}, {}, historical=True)
    assert unknown["all_ok"] is None


def test_b03_failed_evaluation_with_numeric_payload_cannot_pass():
    job = verification()
    job["results"]["set-a"]["candidate"]["ok"] = False
    assert not verify.compare(job, {"targets": {"gates": [{"metric": "score", "max": 2}]}})["all_ok"]


def test_b04_legacy_hpo_aggregate_retains_precision():
    assert hpo.aggregate([1e-5, 2e-5]) == statistics.mean([1e-5, 2e-5])
    assert hpo.aggregate([1e-6, 2e-6]) < hpo.aggregate([1e-5, 2e-5])


def test_b03_missing_secondary_metric_cannot_be_dropped():
    job = verification()
    targets = {"gates": [{"metric": "score", "max": 1}, {"metric": "quality", "min": 0.4}]}
    assert not verify.compare(job, {"targets": targets})["all_ok"]


@pytest.mark.parametrize("missing_dataset", [True, False])
def test_b03_verification_requires_every_requested_dataset_and_seed(missing_dataset):
    job = {**verification(), "datasets": ["set-a", "set-b"]}
    contract = {"targets": {"gates": [{"metric": "score", "max_worse": 0}]}}
    if not missing_dataset:
        job["datasets"] = ["set-a"]
        job["seeds"] = [1, 2]
        worse = copy.deepcopy(job["results"]["set-a"])
        worse["candidate"]["metrics"]["score"] = 2
        job["seed_results"] = {"set-a": {"1": worse, "2": job["results"]["set-a"]}}
    assert not verify.compare(job, contract)["all_ok"]


def test_b03_completed_task_reads_saved_comparison_verbatim():
    job = {**verification(), "comparison": {"all_ok": True, "recorded": "old conclusion"}}
    before = copy.deepcopy(job)
    assert api.compare_verification(job, {"targets": {"gates": [{"metric": "score", "max": 0}]}}) == job["comparison"]
    assert job == before


@pytest.mark.parametrize("baseline_fingerprint", [None, "older-condition"])
def test_b03_incomparable_legacy_measurements_remain_readable(baseline_fingerprint):
    job = verification()
    pair = job["results"]["set-a"]
    pair["candidate"]["condition_fingerprint"] = "current-condition"
    if baseline_fingerprint:
        pair["baseline"]["condition_fingerprint"] = baseline_fingerprint
    before = copy.deepcopy(job)
    result = api.compare_verification(job, {"targets": {"gates": [{"metric": "score", "max_worse": 0}]}})
    assert result["all_ok"] is None and result["assessment"] is None and "指纹" in result["error"]
    assert result["datasets"]["set-a"]["metrics"]["score"]["worse_by"] is None
    assert job == before
