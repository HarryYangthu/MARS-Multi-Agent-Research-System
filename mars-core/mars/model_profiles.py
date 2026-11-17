"""Local model observations, keyed by provider and model, with atomic cross-process updates."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from mars.osutil import lock, unlock


def profile_key(spec: dict[str, Any]) -> str:
    return json.dumps([spec["provider"], spec["model"]], ensure_ascii=False)


def effective_profile(spec: dict[str, Any], observed: dict[str, Any]) -> dict[str, Any]:
    measured = observed.get('context_length') if observed.get('context_source') not in ('config', 'default') else None
    context = int(spec.get("context_length") or measured or 32768)
    checked = bool(observed.get("checked_at") or 'json_successes' in observed)
    automatic = (
        ("strong" if observed.get("json_successes", 0) >= 4 and context >= 100000 else "weak") if checked else None
    )
    override = spec.get("tier", "auto")
    tier = override if override in ("strong", "weak") else automatic or "weak"
    source = observed.get('context_source', 'default') if measured else 'default'
    if spec.get('context_length'):
        source = 'config'
    return {
        **observed,
        "context_length": context,
        "context_source": source,
        "checked": checked,
        "automatic_tier": automatic,
        "tier": tier,
        "supports_images": bool(spec.get("supports_images", observed.get("supports_images", False))),
        "context_budget_ratio": 0.6 if tier == "strong" else 0.4,
    }


def context_budget(profile: dict[str, Any]) -> int:
    """Token allowance for the future context assembler, including legacy unprofiled models."""
    return int(profile["context_length"] * profile["context_budget_ratio"])


def vendor(spec: dict[str, Any], provider: dict[str, Any]) -> str:
    if provider.get("vendor"):
        return str(provider["vendor"]).lower()
    model = str(spec.get("model", "")).lower()
    for prefix, name in (
        ("glm", "zhipu"),
        ("qwen", "alibaba"),
        ("deepseek", "deepseek"),
        ("gpt", "openai"),
        ("o1", "openai"),
        ("o3", "openai"),
        ("claude", "anthropic"),
        ("gemini", "google"),
    ):
        if model.startswith(prefix):
            return name
    return str(provider.get("api_base", spec["provider"])).rstrip("/").lower()


class ModelProfiles:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or Path(os.environ.get("MARS_HOME", Path.home() / ".mars")) / "model_profiles.json"

    def read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("model_profiles.json must contain an object")
        return data

    def get(self, spec: dict[str, Any]) -> dict[str, Any]:
        return effective_profile(spec, self.read().get(profile_key(spec), {}))

    def update(self, spec: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a+") as handle:
            lock(handle, blocking=True)
            try:
                data = self.read()
                key = profile_key(spec)
                observations = changes.copy()
                if observations.get('context_source') == 'config':
                    observations.pop('context_length', None)
                    observations.pop('context_source')
                data[key] = {**data.get(key, {}), **observations}
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent, prefix="model-profiles-", delete=False
                ) as temporary:
                    tmp = Path(temporary.name)
                    json.dump(data, temporary, ensure_ascii=False, indent=1)
                try:
                    tmp.replace(self.path)
                finally:
                    tmp.unlink(missing_ok=True)
                return effective_profile(spec, data[key])
            finally:
                unlock(handle)
