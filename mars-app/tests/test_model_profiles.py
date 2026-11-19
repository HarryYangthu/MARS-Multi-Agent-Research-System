"""Model settings and facade checks with a real loopback HTTP service."""

from __future__ import annotations

import json
import time
from pathlib import Path

from mars_app import models_config as mc

ROOT = Path(__file__).resolve().parents[2]


def config():
    return {
        "providers": {"local": {"api_base": "http://model.example/v1", "api_key_env": "LOCAL_TEST_KEY"}},
        "roles": {
            name: {"provider": "local", "model": "test-model", "max_tokens": 1024, "timeout": 10, "stream": "auto"}
            for name in (*mc.ROLES, "judge")
        },
        "retry_window_minutes": 30,
    }


def test_auto_optional_judge_context_and_manual_tier_round_trip(tmp_path: Path):
    cfg = config()
    cfg["roles"]["strong"].update(context_length=32768, tier="weak")
    cfg["providers"]["local"]["vendor"] = "local-vendor"
    assert mc.validate(cfg) == []
    path = tmp_path / "models.yaml"
    mc.save(path, cfg)
    before = mc.load(path)
    merged = mc.merge(before, {**before, "retry_window_minutes": 2.5})
    assert merged["roles"]["strong"]["stream"] == "auto"
    assert merged["roles"]["strong"]["tier"] == "weak"
    assert merged["roles"]["strong"]["context_length"] == 32768
    assert merged["providers"]["local"]["vendor"] == "local-vendor"
    assert merged["retry_window_minutes"] == 2.5 and "retries" not in merged
    assert "judge" in merged["roles"]


def test_new_settings_reject_invalid_values_without_changing_file(tmp_path: Path):
    cfg = config()
    path = tmp_path / "models.yaml"
    mc.save(path, cfg)
    before = path.read_bytes()
    cfg["roles"]["strong"].update(stream="wrong", tier="wrong", context_length=0)
    cfg["retry_window_minutes"] = -1
    errors = " ".join(mc.validate(cfg))
    for field in ("stream", "tier", "context_length", "retry_window_minutes"):
        assert field in errors
    assert path.read_bytes() == before


def test_check_runner_calls_facade_and_exposes_persisted_profile(tmp_path: Path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "mars-core/tests"))
    from model_upstream import Upstream

    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "local-test-token")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    with Upstream([False]) as peer:
        path = peer.config(tmp_path / "models.yaml", judge=True)
        monkeypatch.setenv("MARS_MODELS_CONFIG", str(path))
        runner = mc.CheckRunner(ROOT / "mars-core", ROOT / "mars-deploy", tmp_path / "checks")
        cid = runner.start("judge", skip_thinking=True, full=True)
        deadline = time.monotonic() + 10
        while runner.get(cid)["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        checked = runner.get(cid)
        assert checked["status"] == "done" and checked["passed"] is True
        assert checked["report"]["profile"]["transport"] == "nonstream"
        assert (tmp_path / "checks" / cid / "models.json").is_file()
        view = mc.view(ROOT / "mars-core")
        assert view["profiles"]["judge"]["tier"] == "strong"
        assert view["same_vendor"] is False and "local-test-token" not in json.dumps(view)
        assert runner.latest()["judge"]["id"] == cid


def test_check_runner_defaults_to_a_single_connectivity_request(tmp_path: Path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "mars-core/tests"))
    from model_upstream import Upstream

    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "local-test-token")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    with Upstream([False]) as peer:
        path = peer.config(tmp_path / "models.yaml")
        monkeypatch.setenv("MARS_MODELS_CONFIG", str(path))
        runner = mc.CheckRunner(ROOT / "mars-core", ROOT / "mars-deploy", tmp_path / "checks")
        cid = runner.start("strong", skip_thinking=False)
        deadline = time.monotonic() + 10
        while runner.get(cid)["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        checked = runner.get(cid)
        assert checked["status"] == "done" and checked["passed"] is True
        assert checked["report"]["mode"] == "ping" and checked["report"]["transport"] == "nonstream"
        assert len(peer.requests) == 1
        assert mc.view(ROOT / "mars-core")["profiles"]["strong"]["automatic_tier"] is None


def test_models_http_routes_save_manual_tier_and_return_profiles(tmp_path: Path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "mars-core/tests"))
    from model_upstream import Upstream
    from fastapi.testclient import TestClient

    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "local-test-token")
    monkeypatch.setenv("MARS_APP_DATA", str(tmp_path / "app-data"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    with Upstream() as peer:
        path = peer.config(tmp_path / "models.yaml", judge=True)
        monkeypatch.setenv("MARS_MODELS_CONFIG", str(path))
        from mars_app import main

        with TestClient(main.app, base_url="http://localhost") as client:
            view = client.get("/api/models").json()
            assert view["retry_window_minutes"] == 0 and view["same_vendor"] is False
            edited = mc.load(path)
            edited["roles"]["strong"].update(tier="strong", context_length=32768)
            edited["retry_window_minutes"] = 30
            response = client.put("/api/models", json=edited)
            assert response.status_code == 200, response.text
            saved = response.json()
            assert saved["profiles"]["strong"]["tier"] == "strong"
            assert saved["profiles"]["strong"]["context_budget_ratio"] == 0.6
            assert saved["profiles"]["strong"]["context_length"] == 32768
            assert "local-test-token" not in response.text
            invalid = {**edited, "retry_window_minutes": True}
            assert client.put("/api/models", json=invalid).status_code == 422
            assert mc.load(path)["retry_window_minutes"] == 30
            assert client.get("/api/models").json()["roles"]["judge"]["model"] == "local-judge"
