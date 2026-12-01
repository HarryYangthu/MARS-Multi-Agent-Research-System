"""Optuna ask/tell tasks. Interrupted trials retain their number, parameters and dataset results."""

from __future__ import annotations

import statistics
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import optuna
from optuna.trial import TrialState

from mars import jobs
from mars_memory.model import finite
from mars.project import digest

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


def configuration_acquisition(feasible, trials, seed):
    """Additive component means with a count-based uncertainty bonus, on feasible points only."""
    measured = {}
    for trial in trials:
        index = getattr(trial, 'user_attrs', {}).get('actual_point', trial.params.get('point'))
        if trial.state == TrialState.COMPLETE and index in feasible and finite(trial.value):
            measured.setdefault(index, trial.value)
    observed = [(feasible[index]['configuration'], value) for index, value in sorted(measured.items())]
    center = statistics.mean(value for _, value in observed) if observed else 0.0
    scale = statistics.pstdev(value for _, value in observed) if len(observed) > 1 else 1.0
    scale = max(scale, 1e-12)
    used = {
        index
        for trial in trials
        if trial.state != TrialState.WAITING
        for index in (trial.params.get('point'), getattr(trial, 'user_attrs', {}).get('actual_point'))
    }
    predictions = []
    for index, row in feasible.items():
        if index in used:
            continue
        prediction, variance = center, 0.0
        for key, value in row['configuration'].items():
            values = [loss for config, loss in observed if digest(config.get(key)) == digest(value)]
            if values:
                prediction += statistics.mean(values) - center
            variance += 1 / (1 + len(values))
        uncertainty = scale * math.sqrt(variance)
        predictions.append(
            {
                'index': index,
                'prediction': prediction,
                'uncertainty': uncertainty,
                'acquisition': prediction - uncertainty,
                'observations': len(observed),
                'rule': 'additive-lcb-v1',
            }
        )
    return (
        min(predictions, key=lambda item: (item['acquisition'], digest([seed, item['index']]))) if predictions else None
    )


def configuration_research(run, round_):
    """Use the HPO ask/tell engine on the resource map's finite feasible domain."""
    from optuna.distributions import CategoricalDistribution
    from mars import pretest, resource_map, step1
    from mars.schemas import Proposal
    from mars.step2 import Evolver

    resource = resource_map.build(run)
    feasible = {row['index']: row for row in resource['rows'] if row['feasible']}
    if not feasible:
        raise ValueError('资源地图没有可行配置；请查看 resource_map/map.json 中的失败与门槛记录')
    directory = run.path('resource_map/search/manifest.json').parent
    study = study_at(directory, {'direction': 'minimize'})
    selection_path = f'resource_map/search/selection-r{round_}.json'
    count = int(run.contract['budget'].get('configuration_trials', run.contract['budget']['routes']))
    if run.has(selection_path):
        selection = run.load(selection_path)
    else:
        selection = {'trials': count, 'round': round_, 'before': run.budget.snapshot()['used']}
        run.save(selection_path, selection)
    evolver = Evolver(run)
    evolver.ledger.phase = 'pretest'
    evolver.policy['initialization_repairs'] = min(1, evolver.policy['initialization_repairs'])
    distribution = CategoricalDistribution(sorted(feasible))
    while True:
        trials = study.get_trials(deepcopy=False)
        used = {
            index
            for t in trials
            if t.state != TrialState.RUNNING
            for index in (t.params.get('point'), t.user_attrs.get('actual_point'))
        }
        current = [
            t
            for t in trials
            if t.user_attrs.get('round') == round_
            and 'pretest' in t.user_attrs
            and t.state in (TrialState.COMPLETE, TrialState.FAIL)
        ]
        pending = next((t for t in trials if t.state == TrialState.RUNNING), None)
        if len(current) >= selection['trials'] or not (set(feasible) - used) and pending is None:
            break
        run.budget.check()
        if pending:
            trial = optuna.Trial(study, pending._trial_id)
        else:
            prediction = configuration_acquisition(feasible, trials, run.kernel.cfg['configuration']['seed'])
            if prediction is None:
                break
            study.enqueue_trial({'point': prediction['index']}, skip_if_exists=True)
            trial = study.ask(fixed_distributions={'point': distribution})
            trial.set_user_attr('acquisition', prediction)
        index = trial.params['point']
        if index in used:
            study.tell(trial, state=TrialState.PRUNED)
            # A queued unused point prevents repeated acquisition of an already measured configuration.
            study.enqueue_trial({'point': min(set(feasible) - used)}, skip_if_exists=True)
            continue
        trial.set_user_attr('round', round_)
        row = feasible[index]
        pid = f'C{index:06d}'
        proposal = Proposal(
            id=pid,
            title=pid,
            direction_id='configuration',
            components=['configuration'],
            one_sentence='Evaluate declared configuration ' + str(index),
            implementation_spec='Assign the declared configuration values exactly.',
            resource_estimate=str(row['resources']),
            config_change=resource_map.assignments(run.kernel.cfg['configuration'], row['configuration']),
        ).model_dump()
        item = {'proposal': proposal, 'precheck': [], 'rebuttals': [], 'critiques': [], 'resource_index': index}
        trial.set_user_attr('proposal', item)
        result = trial.user_attrs.get('pretest')
        if not result or result.get('status') == 'budget':
            with pretest.measurement_phase(run):
                result = pretest.one(evolver, round_, item)
        trial.set_user_attr('pretest', result)
        actual = result.get('prepared', {}).get('implementation', {}).get('configuration_index', index)
        trial.set_user_attr('actual_point', actual)
        if actual != index:
            item['resource_index'] = actual
            item['original_resource_index'] = index
            item['proposal']['config_change'] = result['prepared']['task']['config_change']
            item['proposal']['resource_estimate'] = str(feasible[actual]['resources'])
            trial.set_user_attr('proposal', item)
        if result.get('status') == 'budget':
            from mars.control import ResearchStopped, StageBudgetExhausted

            status = run.budget.snapshot()
            if status['exhausted']:
                raise ResearchStopped('budget:' + ','.join(status['exhausted']))
            raise StageBudgetExhausted('小测阶段预算已用完')
        value = result.get('improvement')
        if result['passed'] and finite(value):
            study.tell(trial, -value)
        else:
            study.tell(trial, state=TrialState.FAIL)
    selected = [
        t
        for t in study.get_trials(deepcopy=False)
        if t.user_attrs.get('round') == round_ and t.user_attrs.get('proposal')
    ]
    revised = [t.user_attrs['proposal'] for t in selected]
    if not revised:
        return None
    target = f'step1/r{round_}'
    for artifact in ('proposals', 'debate', 'judged_proposals'):
        run.save(f'{target}/{artifact}.json', revised)
    if not run.has(f'{target}/cards.json'):
        run.save(f'{target}/cards.json', [])
    run.save(
        f'{target}/pretest.json',
        {
            'version': 1,
            'status': 'completed',
            'items': [t.user_attrs['pretest'] for t in selected],
            'budget_before': selection['before'],
            'budget_after': run.budget.snapshot()['used'],
        },
    )
    return step1.rank(run, round_, revised, {})
