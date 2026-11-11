"""Context-only ablation group for the stage-4 benchmark; no production runtime switch.

Run the same in-process research entry and configuration under run_group. Models, file
permissions, seeds and evaluation budgets belong to the caller and are not changed here.
"""
from __future__ import annotations

import json
import uuid
from unittest.mock import patch

GROUPS = ("mars", "mars-truncated")


def _truncated(llm, role, messages, tag, params, *, requested_role=None):
    run = getattr(llm, "context_run", None)
    if run is None or (requested_role or role) == "coder":
        return messages, ""
    from mars.context import tokens
    from mars.store import Store
    from mars.knowledge import KnowledgeBase
    # Reproduce the removed reference() path only inside the benchmark process.
    kb = KnowledgeBase(run.kernel.knowledge_files(), Store(run.kernel.scope.root).history())
    text = "\n".join(c["text"] for c in kb.chunks if c["kind"] in ("project_context", "mars_history"))[:24000]
    packed = [{"role": "user", "content": text}, *messages] if text else messages
    manifest = run.path("context/ablation-" + uuid.uuid4().hex + ".json")
    manifest.write_text(json.dumps({"group": "mars-truncated", "tag": tag, "role": role,
        "tokens": sum(tokens(json.dumps(m, ensure_ascii=False)) + 16 for m in packed),
        "budget": llm.context_budget(role), "reference_chars": len(text)}), encoding="utf-8")
    return packed, str(manifest.relative_to(run.kernel.scope.root))


def run_group(group, research, *args, **kwargs):
    """The caller must use one group per process; all call accounting remains in the normal store."""
    if group not in GROUPS:
        raise ValueError("Unknown context benchmark group")
    if group == "mars":
        return research(*args, **kwargs)
    with patch("mars.context.prepare_call", _truncated):
        return research(*args, **kwargs)
