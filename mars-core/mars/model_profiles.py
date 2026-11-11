"""Local model observations, keyed by provider and model, with atomic cross-process updates."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from mars.osutil import lock, unlock


def profile_key(spec: dict[str, Any]) -> str:
    return json.dumps([spec["provider"], spec["model"]], ensure_ascii=False)


def effective_profile(spec: dict[str, Any], observed: dict[str, Any]) -> dict[str, Any]:
    context = int(spec.get("context_length") or observed.get("context_length", 8192))
    automatic = "strong" if observed.get("json_successes", 0) >= 4 and context >= 100000 else "weak"
    override = spec.get("tier", "auto")
    tier = override if override in ("strong", "weak") else automatic
    return {**observed, "context_length": context, "context_source": "config" if spec.get("context_length") else
            observed.get("context_source", "default"), "automatic_tier": automatic, "tier": tier,
            "context_budget_ratio": 0.6 if tier == "strong" else 0.4}


def context_budget(profile: dict[str, Any]) -> int:
    """Token allowance for the future context assembler, including legacy unprofiled models."""
    return int(profile["context_length"] * profile["context_budget_ratio"])


def vendor(spec: dict[str, Any], provider: dict[str, Any]) -> str:
    if provider.get("vendor"):
        return str(provider["vendor"]).lower()
    model = str(spec.get("model", "")).lower()
    for prefix, name in (("glm", "zhipu"), ("qwen", "alibaba"), ("deepseek", "deepseek"),
                         ("gpt", "openai"), ("o1", "openai"), ("o3", "openai"),
                         ("claude", "anthropic"), ("gemini", "google")):
        if model.startswith(prefix):
            return name
    return str(provider.get("api_base", spec["provider"])).rstrip("/").lower()


class ModelProfiles:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or Path.home() / ".mars/model_profiles.json"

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
                data[key] = effective_profile(spec, {**data.get(key, {}), **changes})
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                                 prefix="model-profiles-", delete=False) as temporary:
                    tmp = Path(temporary.name)
                    json.dump(data, temporary, ensure_ascii=False, indent=1)
                try:
                    tmp.replace(self.path)
                finally:
                    tmp.unlink(missing_ok=True)
                return data[key]
            finally:
                unlock(handle)
