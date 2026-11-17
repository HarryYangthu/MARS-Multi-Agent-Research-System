"""Project-local experience: condition changes and evidence-backed incremental operations."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field

from mars.context import Entry, dump, structured
from mars.knowledge import KnowledgeBase
from mars.osutil import lock, unlock
from mars.project import digest
from mars.store import Store, conditions


def refresh_conditions(context) -> str:
    current = conditions(context)
    store = Store(context.scope.root)
    with store.connection() as db:
        db.execute("UPDATE insights SET status='pending_review' WHERE conditions!=?", (current,))
    from mars_memory.integration import notify

    notify(store, epoch=current)
    return current


def edit(project_root, id: str, changes: dict) -> dict:
    store = Store(project_root)
    found = store.rows("insights", id=id)
    if not found:
        raise ValueError("经验不存在")
    if set(changes) - {"body", "scope", "evidence", "disabled"}:
        raise ValueError("只能编辑经验正文、范围、证据或停用状态")
    row = {**found[0], **changes}
    if "disabled" in changes and not isinstance(changes["disabled"], bool):
        raise ValueError("停用状态必须是布尔值")
    if any(key in changes for key in ("body", "scope", "evidence")):
        row["user_edited"] = 1
    store.record_insight(id, **{k: v for k, v in row.items() if k != "id"})
    return store.rows("insights", id=id)[0]


def apply_operations(
    store: Store, operations: list[dict], current: str, *, source: str, merge_threshold: float = 2.0
) -> dict:
    """Apply independently, preserve user edits/disabled items, and never replace the collection."""
    applied, rejected = [], []
    for op in operations:
        try:
            action = op["op"]
            if action not in ("add", "update", "refute"):
                raise ValueError("未知增量操作")
            existing = store.rows("insights", limit=10000)
            old = next((r for r in existing if r["id"] == op.get("id")), None)
            if action != "add" and old is None:
                raise ValueError("经验不存在")
            if old and old["disabled"]:
                raise ValueError("经验已被用户停用")
            evidence = list(dict.fromkeys(op.get("evidence") or []))
            if not evidence:
                raise ValueError("增量操作必须提供实验证据")
            supporting = []
            for eid in evidence:
                rows = store.rows(id=eid)
                if not rows or rows[0]["external_import"] or rows[0]["status"] not in ("completed", "legacy"):
                    raise ValueError("证据必须是项目内已完成的实测实验")
                supporting.append(rows[0])
            supported_now = any(r["conditions"] == current and r["status"] == "completed" for r in supporting)
            status = "refuted" if action == "refute" else op.get("status", "valid")
            if status not in ("valid", "pending_review", "refuted"):
                raise ValueError("无效的经验状态")
            if status in ("valid", "refuted") and not supported_now:
                raise ValueError("当前条件下没有支持或反驳的实测证据")
            body = op.get("body") or (old or {}).get("body", "")
            scope = op.get("scope") or (old or {}).get("scope", "*")
            if (
                not isinstance(body, str)
                or not body.strip()
                or len(body) > 200
                or not isinstance(scope, str)
                or not scope
            ):
                raise ValueError("经验需要正文（不超过 200 字）和适用范围")
            if action == "add":
                pool = [
                    r
                    for r in existing
                    if not r["disabled"]
                    and r["scope"] == scope
                    and (r["status"] == status or r["status"] == "pending_review")
                ]
                kb = KnowledgeBase([], [{"source": r["id"], "title": "", "text": r["body"]} for r in pool])
                similar = kb.search(body, k=1)
                match = next((r for r in pool if r["body"] == body), None)
                if match is None and similar and similar[0]["score"] >= merge_threshold:
                    match = next(r for r in pool if r["id"] == similar[0]["source"])
                old = match
            id = old["id"] if old else "I" + digest([scope, body, current])[:24]
            row = {
                "body": body,
                "scope": scope,
                "evidence": evidence,
                "status": status,
                "conditions": current,
                "source": source,
                "user_edited": 0,
                "disabled": 0,
            }
            if old:
                row.update(
                    evidence=list(dict.fromkeys([*old["evidence"], *evidence])),
                    source=old["source"],
                    user_edited=old["user_edited"],
                    disabled=old["disabled"],
                )
                if action == "add" or old["user_edited"]:
                    row.update(body=old["body"], scope=old["scope"])
            store.record_insight(id, **row)
            applied.append({"id": id, "op": "merge" if action == "add" and old else action})
        except (KeyError, TypeError, ValueError) as error:
            rejected.append({"operation": op, "error": str(error)})
    return {"applied": applied, "rejected": rejected}


class InsightOperation(BaseModel):
    op: Literal["add", "update", "refute"]
    id: str = ""
    body: str = Field(default="", max_length=200)
    scope: str = "*"
    evidence: list[str] = Field(min_length=1)
    status: Literal["valid", "pending_review", "refuted"] = "valid"


class InsightOperations(BaseModel):
    operations: list[InsightOperation]


def distill(run, trigger: str, *, family: str = "", round_: int | None = None) -> dict:
    """Public hook for family_disabled, every fifth round, and run_end. Replay is idempotent."""
    if trigger not in ("family_disabled", "round", "run_end"):
        raise ValueError("未知提炼时机")
    if trigger == "round" and (not round_ or round_ % 5):
        return {"skipped": True}
    current = refresh_conditions(run.kernel.context)
    store = Store(run.kernel.scope.root)
    cursor = store.scope.path("runs/insights/cursor.json")
    cursor.parent.mkdir(parents=True, exist_ok=True)
    with cursor.with_suffix(".lock").open("a+") as handle:
        try:
            lock(handle)
        except BlockingIOError:
            return {"skipped": "extraction_in_progress"}
        try:
            seen = set(json.loads(cursor.read_text()) if cursor.exists() else [])
            candidates = {c["id"]: c for c in store.rows("candidates", limit=10000)}
            fresh = [
                e
                for e in store.rows(limit=10000)
                if not e["external_import"]
                and e["status"] == "completed"
                and e["id"] not in seen
                and (not family or candidates.get(e["candidate_id"], {}).get("family") == family)
            ]
            if not fresh:
                return {"skipped": True}
            cards = [
                {
                    "experiment": e["id"],
                    "conditions": e["conditions"],
                    "metrics": e["metrics"],
                    "card": (
                        candidates.get(e["candidate_id"], {}).get("card")
                        or candidates.get(e["candidate_id"], {}).get("summary", "")
                    ),
                }
                for e in fresh
            ]
            # Existing entries are shown individually; the model returns operations, never a replacement list.
            prompt = (
                "提炼项目经验。只输出增量新增 add、修改 update、标为已否定 refute 操作。正文不超过 200 字。"
                "每项引用至少一个实验 id。不得覆盖用户编辑或停用的经验。条件改变后，只有新条件的实测证据才可恢复有效或否定。\n"
                + dump(
                    {
                        "conditions": current,
                        "trigger": trigger,
                        "family": family,
                        "existing": store.rows("insights", limit=10000),
                    }
                )
            )
            result = structured(
                run,
                "strong",
                [{"role": "user", "content": prompt}],
                InsightOperations,
                tag="insights.distill",
                family=family,
                query=family or run.contract.get("objective", ""),
                entries=[
                    Entry(
                        "new_records",
                        "current_evidence",
                        dump(cards),
                        card=dump(cards),
                        index=dump([e["id"] for e in fresh]),
                        required=True,
                    )
                ],
            )
            applied = apply_operations(
                store, [op.model_dump() for op in result.operations], current, source="llm:" + run.run_dir.name
            )
            run.save(f"insights/{digest([trigger, sorted(e['id'] for e in fresh)])[:20]}.json", applied)
            cursor.write_text(dump(sorted(seen | {e["id"] for e in fresh})), encoding="utf-8")
            return applied
        finally:
            unlock(handle)
