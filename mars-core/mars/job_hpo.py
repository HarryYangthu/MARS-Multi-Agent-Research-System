"""Optuna ask/tell tasks. Interrupted trials retain their number, parameters and dataset results."""

from __future__ import annotations

import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import optuna
from optuna.trial import TrialState

from mars import jobs
from mars_memory.model import finite

optuna.logging.set_verbosity(optuna.logging.WARNING)


def study_at(path: Path, spec: dict[str, Any]) -> optuna.Study:
    return optuna.create_study(
        study_name=path.name,
        storage=f"sqlite:///{path / 'study.db'}",
        direction=spec.get("direction", "minimize"),
        load_if_exists=True,
    )


def suggest(trial: optuna.Trial, param: dict[str, Any]) -> Any:
    if param["mode"] == "range":
        if param["type"] == "int":
            return trial.suggest_int(param["key"], int(param["low"]), int(param["high"]), log=param["log"])
        return trial.suggest_float(param["key"], float(param["low"]), float(param["high"]), log=param["log"])
    return trial.suggest_categorical(param["key"], param["choices"])


def dataset_results(trial: Any, spec: dict[str, Any]) -> dict[str, Any]:
    return trial.user_attrs.get(
        "datasets",
        {dataset: trial.user_attrs[f"d{dataset}"] for dataset in spec["datasets"] if f"d{dataset}" in trial.user_attrs},
    )


def view(path: Path, spec: dict[str, Any], ready: bool = True) -> dict[str, Any]:
    path = Path(spec["legacy_storage"]) if spec.get("legacy_storage") else path
    if not ready or not (path / "study.db").is_file() or (path / "study.db").stat().st_size == 0:
        return {
            "spec": spec,
            "counts": {s: 0 for s in ("complete", "fail", "running", "interrupted")},
            "reference": None,
            "best": None,
            "best_gain": None,
            "trials": [],
        }
    study = optuna.load_study(study_name=path.name, storage=f"sqlite:///{path / 'study.db'}")
    trials = []
    for trial in study.get_trials(deepcopy=False):
        started, completed = trial.datetime_start, trial.datetime_complete
        trials.append(
            {
                "number": trial.number,
                "state": "interrupted"
                if trial.state == TrialState.FAIL and "error" not in trial.user_attrs
                else trial.state.name.lower(),
                "value": trial.value,
                "slot": trial.user_attrs.get("retry_of", trial.number),
                "params": trial.params,
                "datasets": dataset_results(trial, spec),
                "error": trial.user_attrs.get("error"),
                "started": str(started) if started else None,
                "seconds": round((completed - started).total_seconds()) if started and completed else None,
            }
        )
    latest = {trial['slot']: trial for trial in trials}
    trials = [
        {**trial, 'attempts': [t['number'] for t in trials if t['slot'] == slot]} for slot, trial in latest.items()
    ]
    complete = [trial for trial in trials if trial["state"] == "complete"]
    maximize = spec.get("direction") == "maximize"
    best = (max if maximize else min)(complete, key=lambda trial: trial["value"]) if complete else None
    reference = study.user_attrs.get("reference")
    return {
        "spec": spec,
        "counts": {
            s: sum(trial["state"] == s for trial in trials) for s in ("complete", "fail", "running", "interrupted")
        },
        "reference": reference,
        "best": best,
        "best_gain": (best["value"] - reference["value"]) * (1 if maximize else -1)
        if best and reference and reference.get("value") is not None
        else None,
        "trials": trials,
    }


def run(spec: dict[str, Any], project: str) -> dict[str, Any]:
    path = Path(spec["legacy_storage"]) if spec.get("legacy_storage") else jobs.current_directory()
    study = study_at(path, spec)
    jobs.update(study_ready=True)
    previous = jobs.status(jobs.current_directory().name, project_root=project).get('result', {})
    if previous.get('counts', {}).get('fail'):
        latest = {t.user_attrs.get('retry_of', t.number): t for t in study.get_trials(deepcopy=False)}
        for slot, trial in latest.items():
            if trial.state == TrialState.FAIL and 'error' in trial.user_attrs:
                study.enqueue_trial(
                    trial.params,
                    user_attrs={
                        'retry_of': slot,
                        'datasets': {d: r for d, r in dataset_results(trial, spec).items() if r.get('ok')},
                    },
                )

    def evaluate(name: str, dataset: str, overrides: dict[str, Any] | None, stage: str) -> dict[str, Any]:
        return jobs.evaluate_step(
            name,
            {
                "candidate_dir": spec["target"]["dir"],
                "dataset": dataset,
                "steps": spec["steps"],
                "seed": spec["seed"],
                "overrides": overrides,
                "baseline": spec["target"]["kind"] == "baseline",
                "environment": spec.get("environment"),
                "stage": stage,
            },
            project,
        )

    def aggregate(results: dict[str, Any]) -> float | None:
        values = [(result.get("metrics") or {}).get(spec["metric"]) for result in results.values() if result.get("ok")]
        if len(values) != len(spec["datasets"]):
            return None
        if not all(finite(value) for value in values):
            raise ValueError(f"主指标 {spec['metric']} 必须是有限实数")
        return statistics.mean(values)

    def archive(stage: str, dataset: str, result: dict[str, Any]) -> dict[str, Any]:
        return jobs.archive_evaluation(
            stage,
            result,
            {
                "candidate_dir": spec["target"]["dir"],
                "baseline": spec["target"]["kind"] == "baseline",
                "dataset": dataset,
                "steps": spec["steps"],
                "seed": spec["seed"],
            },
            project,
        )

    if "reference" not in study.user_attrs or any(
        not r.get('ok') for r in study.user_attrs['reference']['datasets'].values()
    ):
        reference = {
            dataset: jobs.step(
                f"reference/{dataset}", lambda: evaluate(f"reference/{dataset}", dataset, None, "reference")
            )
            for dataset in spec["datasets"]
        }
        study.set_user_attr("reference", {"datasets": reference, "value": aggregate(reference)})
    reference = study.user_attrs["reference"]
    reference["datasets"] = {
        dataset: archive("reference", dataset, value) for dataset, value in reference["datasets"].items()
    }
    study.set_user_attr("reference", reference)
    for trial in study.get_trials(deepcopy=False):
        if trial.state != TrialState.RUNNING:
            for dataset, value in dataset_results(trial, spec).items():
                archive(f"trial-{trial.number}", dataset, value)

    def objective(trial: optuna.Trial, overrides: dict[str, Any]) -> None:
        results = dict(dataset_results(trial, spec))
        try:
            for dataset in spec["datasets"]:
                if dataset not in results:
                    results[dataset] = jobs.step(
                        f"trial/{trial.number}/{dataset}",
                        lambda: evaluate(
                            f"trial/{trial.number}/{dataset}", dataset, overrides, f"trial-{trial.number}"
                        ),
                    )
                results[dataset] = archive(f"trial-{trial.number}", dataset, results[dataset])
                trial.set_user_attr("datasets", results)
                if not results[dataset].get("ok"):
                    raise ValueError(results[dataset].get("error") or "Evaluation failed")
            study.tell(trial, aggregate(results))
        except Exception as error:
            trial.set_user_attr("error", f"{type(error).__name__}: {error}"[:1200])
            study.tell(trial, state=TrialState.FAIL)
        jobs.step(f"trial/{trial.number}", lambda: {"number": trial.number})

    while True:
        trials = study.get_trials(deepcopy=False)
        latest = {t.user_attrs.get('retry_of', t.number): t for t in trials}
        completed = sum(
            trial.state == TrialState.COMPLETE or (trial.state == TrialState.FAIL and "error" in trial.user_attrs)
            for trial in latest.values()
        )
        if completed >= int(spec["n_trials"]):
            break
        pending = [optuna.Trial(study, trial._trial_id) for trial in trials if trial.state == TrialState.RUNNING]
        width = min(int(spec.get("parallel", 1)), int(spec["n_trials"]) - completed)
        pending = pending[:width]
        while len(pending) < width:
            pending.append(study.ask())
        tasks = []
        for trial in pending:
            sampler_seed = (int(spec.get("seed", 2026)) + trial.number) % (2**32)
            study.sampler = optuna.samplers.TPESampler(seed=sampler_seed)
            overrides = {param["key"]: suggest(trial, param) for param in spec["params"]}
            tasks.append((trial, overrides))
        with ThreadPoolExecutor(max_workers=width) as pool:
            futures = [pool.submit(objective, trial, overrides) for trial, overrides in tasks]
            for future in futures:
                future.result()
    result = view(path, spec)
    if not result["counts"]["complete"] and result["counts"]["fail"]:
        jobs.update(result=result)
        reason = next((trial['error'] for trial in result['trials'] if trial.get('error')), 'Evaluation failed')
        raise RuntimeError(str(reason).splitlines()[0] + '。All search trials failed')
    return result
