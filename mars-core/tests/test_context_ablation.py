"""The truncated-context benchmark is isolated from the shipped execution path."""
import importlib.util
from pathlib import Path

import pytest

from mars import context
from test_context import memory_run


def test_benchmark_has_context_ablation_and_restores_normal_assembler(memory_run):
    run, peer = memory_run
    path = Path(__file__).parents[2] / "bench/context_ablation.py"
    spec = importlib.util.spec_from_file_location("context_ablation", path)
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    original = context.prepare_call
    roles = dict(run.llm.roles)
    def research():
        return run.llm.text("strong", [{"role": "user", "content": "same goal and budget"}], tag="bench")
    assert bench.run_group("mars", research) == bench.run_group("mars-truncated", research) == "pong"
    assert context.prepare_call is original and run.llm.roles == roles
    assert peer.requests[0]["model"] == peer.requests[1]["model"]
    def failure(): raise RuntimeError("interrupted benchmark")
    with pytest.raises(RuntimeError): bench.run_group("mars-truncated", failure)
    assert context.prepare_call is original
    with pytest.raises(ValueError): bench.run_group("unknown", research)
