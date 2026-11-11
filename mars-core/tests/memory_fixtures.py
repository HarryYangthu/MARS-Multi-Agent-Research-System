"""Kernel-owned HTTP-test archive setup; the application never writes the database."""
import json
import sys
from pathlib import Path

from mars.store import Store


def seed(root: Path, outside: Path) -> dict:
    store = Store(root)
    eid = store.record_experiment({"ok": True, "conditions": "old", "metrics": {"score": 1}})
    store.record_insight("I1", body="Measured fact", evidence=[eid], conditions="old", source="model")
    path = root / "runs/run/context/call.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entries": [{"id": "contract", "precision": "full", "tokens": 10}],
                                "dropped": [], "tokens": 10, "budget": 8000}))
    cid = store.record_call({"role": "strong", "model": "local", "context_manifest": "runs/run/context/call.json", "family": "F", "iteration": 1})
    outside.write_text('{}')
    bad = store.record_call({"role": "strong", "model": "local", "context_manifest": str(outside)})
    return {"experiment": eid, "call": cid, "bad": bad}


if __name__ == "__main__":
    print(json.dumps(seed(Path(sys.argv[1]), Path(sys.argv[2]))))
