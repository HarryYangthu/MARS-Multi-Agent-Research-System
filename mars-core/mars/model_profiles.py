"""Local model observations, keyed by provider and model, with atomic cross-process updates."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from mars.osutil import lock, unlock


def profile_key(spec: dict[str, Any]) -> str:
    return json.dumps([spec["provider"], spec["model"]], ensure_ascii=False)


def normalize_api_base(value: str) -> str:
    parts = urlsplit(value.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip('/'), parts.query, ''))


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
    def __init__(self, path: Path | None = None, *, providers: dict | None = None) -> None:
        self.path = path or Path(os.environ.get("MARS_HOME", Path.home() / ".mars")) / "model_profiles.json"
        self.providers = providers or {}

    def api_base(self, spec: dict) -> str:
        value = spec.get('api_base') or self.providers.get(spec['provider'], {}).get('api_base')
        return normalize_api_base(value) if value else ''

    def read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("model_profiles.json must contain an object")
        return data

    def get(self, spec: dict[str, Any]) -> dict[str, Any]:
        data, endpoint = self.read(), self.api_base(spec)
        key = profile_key(spec)
        observed = data.get(key, {})
        if endpoint and observed.get('api_base') and normalize_api_base(observed['api_base']) != endpoint:
            observed = {}
        checked = bool(observed.get('checked_at') or 'json_successes' in observed)
        if not checked and endpoint:
            candidates = []
            for source, profile in data.items():
                if source == key:
                    continue
                try:
                    provider, model = json.loads(source)
                except (ValueError, TypeError):
                    continue
                if (
                    model == spec['model']
                    and profile.get('api_base')
                    and normalize_api_base(profile['api_base']) == endpoint
                    and (not observed or profile.get('checked_at') or 'json_successes' in profile)
                ):
                    candidates.append((source, provider, profile))
            if candidates:
                source, provider, profile = max(candidates, key=lambda row: row[2].get('checked_at', 0))
                observed = {
                    **profile,
                    'reused_from': {
                        'profile_key': source,
                        'provider': provider,
                        'model': spec['model'],
                        'api_base': endpoint,
                        'checked_at': profile.get('checked_at'),
                    },
                }
                return self.update(spec, observed)
        return effective_profile(spec, observed)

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
                endpoint = self.api_base(spec)
                previous = data.get(key, {})
                if endpoint and previous.get('api_base') and normalize_api_base(previous['api_base']) != endpoint:
                    previous = {}
                data[key] = {**previous, **observations, **({'api_base': endpoint} if endpoint else {})}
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
