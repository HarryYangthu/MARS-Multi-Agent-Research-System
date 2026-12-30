"""The history view must match current events and current diagnostic inputs."""

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException


def test_unicode_events_survive_history_and_replay(tmp_path):
    from mars_app import evolution, projects

    messages = ["start", "first\u2028second\u2029third\u0085last", "end"]
    path = tmp_path / "events.jsonl"
    rows = [json.dumps({"stage": "operator", "message": s}, ensure_ascii=False) for s in messages]
    path.write_bytes(("\n".join(rows) + "\n").encode() + b'{"message":"\xe4')
    assert [e["message"] for e in projects.saved_events(tmp_path, 1)] == messages[1:]
    assert [e["message"] for e in evolution.human_events(tmp_path)] == messages


def test_diagnostic_reloads_changed_dataset_after_success_and_error(tmp_path, monkeypatch):
    from mars_app import main

    data = tmp_path / "data.csv"

    def count(*_):
        return {"dataset": {"steps_per_epoch": len(data.read_text().splitlines())}}

    monkeypatch.setattr(main, "_api", lambda: SimpleNamespace(steps_per_epoch=count))
    monkeypatch.setattr(main, "_project_root", lambda: str(tmp_path))
    body = main.EpochRequest()
    for size in [2, 1]:
        data.write_text("x\n" * size)
        assert main.steps_per_epoch(body)["dataset"]["steps_per_epoch"] == size
        data.unlink()
        with pytest.raises(HTTPException):
            main.steps_per_epoch(body)
    assert not main._epoch_pending
