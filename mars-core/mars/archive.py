"""Measured candidate selection, Pareto layers, merges and reviewer calibration."""

from __future__ import annotations

import random
import statistics
from collections import Counter
from itertools import combinations

from mars.objectives import numeric
from mars.store import Store


def dominates(left: list, right: list) -> bool:
    return (
        len(left) == len(right) and all(a <= b for a, b in zip(left, right)) and any(a < b for a, b in zip(left, right))
    )


def layers(candidates: list[dict]) -> list[list[dict]]:
    pending = [
        c
        for c in candidates
        if c.get("details", {}).get("feasible")
        and all(map(numeric, c["details"].get("vector", [])))
        and c["details"].get("vector")
    ]
    result = []
    while pending:
        front = [
            c
            for c in pending
            if not any(dominates(other["details"]["vector"], c["details"]["vector"]) for other in pending)
        ]
        result.append(front)
        ids = {c["id"] for c in front}
        pending = [c for c in pending if c["id"] not in ids]
    return result


def select(candidates: list[dict], baseline: dict, families: list[dict], count: int, rng: random.Random) -> list[dict]:
    counts = Counter(c["family"] for c in candidates)
    children = Counter(p for c in candidates for p in c.get("parents", []))
    eligible = {
        f["id"]: f for f in families if f.get("status", "active") == "active" and f.get("refuted_streak", 0) < 4
    }
    ranked = layers([*[c for c in candidates if c["family"] in eligible], baseline])
    pool = [c for layer in ranked for c in layer]
    weights = {
        c["id"]: 1
        / rank
        / (1 + children[c["id"]])
        * (0.5 if eligible.get(c["family"], {}).get("refuted_streak", 0) >= 2 else 1)
        for rank, layer in enumerate(ranked, 1)
        for c in layer
    }
    selected = []
    for _ in range(count):
        unused = [c for c in pool if c["id"] not in {s["id"] for s in selected}] or pool
        choices = unused
        if eligible and rng.random() < 0.2:
            family = min(eligible, key=lambda f: (counts[f], f))
            choices = (
                next(
                    (
                        [c for c in layer if c["family"] == family and c in unused]
                        for layer in ranked
                        if any(c["family"] == family and c in unused for c in layer)
                    ),
                    [],
                )
                or unused
            )
        selected.append(rng.choices(choices, weights=[weights[c["id"]] for c in choices], k=1)[0])
    return selected


def merge_pair(candidates: list[dict], margins: list[float]) -> list[dict]:
    by_id = {c["id"]: c for c in candidates}
    used = {tuple(sorted(c.get("parents", []))) for c in candidates if len(c.get("parents", [])) == 2}

    def improved(c):
        parent = by_id.get(next(iter(c.get("parents", [])), ""))
        return parent and any(
            a - b > m for a, b, m in zip(parent["details"]["vector"], c["details"]["vector"], margins)
        )

    front = next(iter(layers(candidates)), [])
    return next(
        (
            [a, b]
            for a, b in combinations(sorted(front, key=lambda c: c["id"]), 2)
            if a["family"] != b["family"]
            and tuple(sorted((a["id"], b["id"]))) not in used
            and improved(a)
            and improved(b)
        ),
        [],
    )


def correlation(families: list[dict], candidates: list[dict]) -> dict | None:
    samples = []
    for family in families:
        values = [
            c["details"]["primary_improvement"]
            for c in candidates
            if c["family"] == family["id"] and numeric(c.get("details", {}).get("primary_improvement"))
        ]
        if values and numeric(family.get("score")):
            samples.append((family["score"], max(values)))
    if len(samples) < 5:
        return None

    def ranks(values):
        ordered = sorted(values)
        return [statistics.mean(i + 1 for i, item in enumerate(ordered) if item == value) for value in values]

    x, y = (ranks([row[i] for row in samples]) for i in (0, 1))
    denominator = sum((a - statistics.mean(x)) ** 2 for a in x) * sum((b - statistics.mean(y)) ** 2 for b in y)
    rho = (
        sum((a - statistics.mean(x)) * (b - statistics.mean(y)) for a, b in zip(x, y)) / denominator**0.5
        if denominator
        else None
    )
    return {"spearman": rho, "samples": len(samples)}


class Archive:
    def __init__(self, run):
        self.run = run
        self.store = Store(run.kernel.scope.root)

    def candidates(self) -> list[dict]:
        rows, offset = [], 0
        while batch := self.store.rows("candidates", limit=10000, offset=offset):
            rows.extend(c for c in batch if c["details"].get("run") == self.run.run_dir.name)
            offset += len(batch)
        return rows

    def summary(self, families: list[dict] | None = None) -> dict:
        candidates = self.candidates()
        front = next(iter(layers(candidates)), [])
        ids = {c["id"] for c in front}
        for candidate in candidates:
            candidate["frontier"] = int(candidate["id"] in ids)
            self.store.record_candidate(candidate["id"], frontier=candidate["frontier"])
        measured = [c for c in candidates if c.get("stage") in ("verify", "confirm") and c["details"].get("feasible")]
        levels = [c["details"].get("level") for c in measured]
        level = next((level for level in ("expected", "acceptable") if level in levels), "not_reached")
        failed = sorted(
            (
                c
                for c in candidates
                if not c["details"].get("feasible")
                and (
                    (c["details"].get("violation") or c["details"].get("known_violation", 0)) > 0
                    or c["details"].get("missing_hard", 0)
                )
            ),
            key=lambda c: (
                c["details"].get("missing_hard", 0),
                c["details"].get("violation")
                if numeric(c["details"].get("violation"))
                else c["details"].get("known_violation", 0),
                c["id"],
            ),
        )[:3]
        result = {
            "frontier": front,
            "closest": failed,
            "result_level": level,
            "review_correlation": correlation(families or [], candidates),
        }
        self.run.save("step2/frontier.json", result)
        return result
