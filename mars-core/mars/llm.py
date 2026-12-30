"""Role-based model calls with adaptive transport, time-window retries and resumable waiting."""

from __future__ import annotations

import copy
import ast
import json
import math
import os
import sys
import re
import threading
import time
import uuid
from pathlib import Path
from contextlib import contextmanager, nullcontext
from typing import Any, Callable, TypeVar

import yaml
from pydantic import BaseModel, ValidationError, create_model

from mars.model_profiles import ModelProfiles, context_budget, vendor
from mars.model_errors import (
    ModelAccountError,
    ModelConfigurationError,
    ModelUnavailable,
    account_failure,
    always_thinking_rejection,
    configuration_failure,
    http_status,
    error_text,
    output_limit_rejection,
)
from mars.nostream import IncompleteStream, UpstreamHTTPError, complete, stream_complete

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
ROOT = Path(__file__).resolve().parents[1]
Schema = TypeVar("Schema", bound=BaseModel)
StateCallback = Callable[[str, dict[str, Any]], None]
DECISION_RECOVERY = {'retries': 2, 'total_seconds': 120, 'backoff_seconds': 2, 'format_repairs': 2}
_ALWAYS_THINKING: set[tuple[str, str, str]] = set()
_THINKING_LOCK = threading.RLock()


class ModelStopped(InterruptedError):
    pass


class ModelReplyError(RuntimeError):
    """A complete transport response whose answer needs a bounded output repair."""

    def __init__(self, message: str, response: dict | None = None):
        super().__init__(message)
        self.response = response or {}

    @property
    def truncated(self) -> bool:
        choices = self.response.get('choices') or []
        return any(c.get('finish_reason') == 'length' for c in choices) or (
            not choices and 'finish_reason=length' in str(self)
        )


class StructuredOutputError(RuntimeError):
    def __init__(self, tag, failure, content=""):
        super().__init__(f"{tag}: 模型回复无法解析：{failure}")
        self.tag, self.content = tag, content


def read_env_files(paths: list[Path]) -> dict[str, str]:
    values: dict[str, str] = {}
    for path in paths:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return values


def strip_thinking(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    return text.split("</think>")[-1].strip()


def token_usage(usage: Any) -> dict[str, int | None]:
    get = lambda o, k: o.get(k) if isinstance(o, dict) else getattr(o, k, None)
    details = get(usage, "prompt_tokens_details") if usage else None
    return {
        "input_tokens": get(usage, "prompt_tokens") if usage else None,
        "output_tokens": get(usage, "completion_tokens") if usage else None,
        "cached_tokens": get(details, "cached_tokens") if details else None,
    }


def thinking_params(spec: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    extra = dict(spec.get('extra_body') or {})
    if isinstance(spec.get("thinking"), bool):
        if not any(key in extra for key in ('thinking', 'enable_thinking')) and 'enable_thinking' not in (
            extra.get('chat_template_kwargs') or {}
        ):
            if spec.get('vendor') in ('alibaba', 'dashscope', 'qwen') or str(spec.get('model', '')).lower().startswith(
                'qwen'
            ):
                extra['enable_thinking'] = spec['thinking']
            else:
                extra['thinking'] = {'type': 'enabled' if spec['thinking'] else 'disabled'}
    if extra:
        params['extra_body'] = extra
    if spec.get("reasoning_effort"):
        params["reasoning_effort"] = spec["reasoning_effort"]
    return params


def without_disabled_thinking(params: dict) -> dict:
    """Remove only disabling switches; keep unrelated request/provider parameters."""
    params = params.copy()
    thinking = params.get('thinking')
    if thinking is False or isinstance(thinking, dict) and thinking.get('type') == 'disabled':
        params.pop('thinking')
    if params.get('enable_thinking') is False:
        params.pop('enable_thinking')
    for key in ('extra_body', 'chat_template_kwargs'):
        if isinstance(params.get(key), dict):
            params[key] = without_disabled_thinking(params[key])
            if not params[key]:
                params.pop(key)
    return params


def schema_message(schema):
    instruction = "只输出一个 JSON 对象，不要输出其他文字。思考与字段表述保持简洁，优先完成所有必填字段。JSON 必须符合下面的 JSON Schema：\n"
    spec = schema.model_json_schema()
    # Score field names carry their own labels. Keep required fields, enums and bounds intact.
    if schema.__name__ == 'Judgement':
        for field in spec.get('$defs', {}).get('Score', {}).get('properties', {}).values():
            field.pop('title', None)
    return {"role": "user", "content": instruction + json.dumps(spec, ensure_ascii=False)}


def extract_json(text: str) -> Any:
    """Read fenced/prose-wrapped JSON, Python-style quotes and trailing commas, without eval."""
    decoder = json.JSONDecoder()
    text = strip_thinking(text)
    for match in re.finditer(r"[\{\[]", text):
        try:
            value, _ = decoder.raw_decode(text[match.start() :])
            return value
        except ValueError:
            stack, quote, escape = [], "", False
            for index in range(match.start(), len(text)):
                ch = text[index]
                if quote:
                    if escape:
                        escape = False
                    elif ch == "\\":
                        escape = True
                    elif ch == quote:
                        quote = ""
                elif ch in "\"'":
                    quote = ch
                elif ch in "[{":
                    stack.append(ch)
                elif ch in "]}":
                    if not stack or stack.pop() != ("]" == ch and "[" or "{"):
                        break
                    if not stack:
                        try:
                            candidate = text[match.start() : index + 1]
                            if candidate.startswith('{') and ':' not in candidate and candidate.strip() != '{}':
                                break
                            try:
                                value = ast.literal_eval(candidate)
                            except (ValueError, SyntaxError):
                                value = yaml.safe_load(candidate)
                            if isinstance(value, (dict, list)):
                                return json.loads(json.dumps(value, default=str))
                        except (yaml.YAMLError, ValueError):
                            pass
                        break
    raise ValueError("模型回复缺少完整的 JSON 对象")


def normalize_fields(schema, value):
    if not isinstance(value, dict):
        return value
    key = lambda s: re.sub(r"[\W_]", "", str(s)).lower()
    aliases = {
        "proposalid": "proposal_id",
        "sourceid": "source_id",
        "questionid": "question_id",
        "replacements": "fields",
        "patches": "edits",
        "replacement": "new",
        "original": "old",
    }
    names = {key(name): f.alias or name for name, f in schema.model_fields.items()}
    names.update({key(f.alias): f.alias for f in schema.model_fields.values() if f.alias})
    if not set(value) & set(schema.model_fields):
        for wrapper in ("result", "data", "output"):
            if isinstance(value.get(wrapper), dict):
                value = value[wrapper]
                break
    normalized = {names.get(key(name), aliases.get(key(name), name)): item for name, item in value.items()}
    malformed = []
    for name in ('components', 'new_components', 'blocks'):
        if name not in schema.model_fields or name not in normalized:
            continue
        labels = normalized[name]
        if not isinstance(labels, list) or any(not isinstance(label, str) for label in labels):
            from mars_memory.components import UNCLASSIFIED

            malformed.append(name)
            valid = [label for label in labels if isinstance(label, str)] if isinstance(labels, list) else []
            normalized[name] = list(dict.fromkeys([*valid, UNCLASSIFIED])) if name != 'new_components' else valid
    if (
        'primary_block' in schema.model_fields
        and 'primary_block' in normalized
        and not isinstance(normalized['primary_block'], str)
    ):
        from mars_memory.components import UNCLASSIFIED

        malformed.append('primary_block')
        normalized['primary_block'] = UNCLASSIFIED
    if malformed:
        from mars.proposal_audit import record

        record('degraded', '标签字段归入未归类：' + ', '.join(malformed), value, stage='labels.normalize')
    return normalized


def safe_error(error: object, spec: dict[str, Any]) -> str:
    text = f"{type(error).__name__}: {error}"
    return text.replace(spec["api_key"], "[redacted]") if spec.get("api_key") else text


def redact(value: Any, secret: str) -> Any:
    if isinstance(value, str):
        return value.replace(secret, "[redacted]") if secret else value
    if isinstance(value, dict):
        return {key: redact(item, secret) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secret) for item in value]
    return value


def output_request(spec, params):
    keys = ('max_tokens', 'max_completion_tokens')
    extra = params.get('extra_body', spec.get('extra_body')) or {}
    field = spec.get('output_token_parameter') or (
        'max_completion_tokens'
        if 'max_completion_tokens' in params or 'max_completion_tokens' in extra
        else 'max_tokens'
    )
    values = [int(part[key]) for part in (params, extra) for key in keys if part.get(key) is not None]
    requested = min(values) if values else int(spec.get('max_tokens', 4096))
    return field, max(1, min(requested, int(spec.get('max_output_tokens') or requested)))


def raw_completion(
    spec: dict[str, Any],
    messages: list[dict[str, Any]],
    stream: bool,
    *,
    allow_incomplete: bool = False,
    on_delta=None,
    cancel_check=None,
    **params: Any,
) -> tuple[dict[str, Any], float | None, float]:
    """One HTTP request. Health checks and normal calls use the same parser and timeouts."""
    if spec.get("single_user") and len(messages) > 1 and not params.get("tools"):
        if any(isinstance(m.get('content'), list) for m in messages):
            content = []
            for message in messages:
                content.append({'type': 'text', 'text': '[' + message['role'] + ']\n'})
                value = message.get('content') or ''
                content.extend(value if isinstance(value, list) else [{'type': 'text', 'text': value}])
        else:
            content = "\n\n".join(f"[{m['role']}]\n{m.get('content') or ''}" for m in messages)
        messages = [{"role": "user", "content": content}]
    body = {
        "model": spec["model"],
        "messages": messages,
        **thinking_params(spec),
        **params,
    }
    token_key, requested = output_request(spec, body)
    body.update(body.pop('extra_body', {}) or {})
    body.pop('max_tokens', None)
    body.pop('max_completion_tokens', None)
    body[token_key] = requested
    body = {k: v for k, v in body.items() if v is not None}
    started = time.monotonic()
    if stream:
        data, first, _ = stream_complete(
            spec["api_base"],
            spec["api_key"],
            body,
            float(spec["timeout"]),
            float(spec.get("idle_timeout", 180)),
            on_delta=on_delta,
            first_output_timeout=spec.get('first_output_timeout'),
            **({'cancel_check': cancel_check} if cancel_check else {}),
        )
    else:
        data = complete(
            spec["api_base"],
            spec["api_key"],
            body,
            float(spec["timeout"]),
            float(spec.get("idle_timeout", 180)),
            **({'cancel_check': cancel_check} if cancel_check else {}),
        )
        first = None  # the first token is unobservable in a buffered response
    try:
        choice = data["choices"][0]
        message = choice["message"]
        if choice.get("finish_reason") in ("length", "content_filter") and not allow_incomplete:
            raise ModelReplyError(f"incomplete model reply: finish_reason={choice['finish_reason']}", data)
        if not (
            message.get("content")
            or message.get("tool_calls")
            or (allow_incomplete and (message.get("reasoning_content") or message.get("reasoning")))
        ):
            raise ModelReplyError("empty model output", data)
    except (KeyError, IndexError, TypeError, AttributeError) as error:
        raise ValueError(f"invalid chat response: {data!r}"[:800]) from error
    return data, first, time.monotonic() - started


def compatible_completion(spec, messages, streaming, *, observe, adapt_thinking=False, **params):
    """Retry a specifically rejected option once on the same endpoint within the original deadline."""
    deadline = time.monotonic() + float(spec['timeout'])
    tried = set()
    while True:
        try:
            return raw_completion(spec, messages, streaming, **params)
        except Exception as error:
            if http_status(error) not in (400, 422) or account_failure(error):
                raise
            token_key, requested = output_request(spec, params)
            upper = output_limit_rejection(error, requested)
            message = error_text(error).lower()
            suggested = re.search(
                r"""(?:\buse\b|\breplaced by\b|使用|改用)\s*['"`]*(max_(?:completion_)?tokens)\b""", message
            )
            if upper is not None:
                change = {'max_output_tokens': upper}
            elif suggested and suggested[1] != token_key and token_key in message:
                change = {'output_token_parameter': suggested[1]}
            elif (
                params.get('response_format')
                and 'response_format' in message
                and re.search(r'not support|unsupported|unknown|not available|not allowed|不支持', message)
            ):
                change = {'json_mode': False}
                params.pop('response_format')
            elif adapt_thinking and always_thinking_rejection(error):
                merged = {**thinking_params(spec), **params}
                params = without_disabled_thinking(merged)
                if merged == params:
                    raise
                spec = without_disabled_thinking(spec)
                change = {'thinking_policy': 'always'}
            else:
                raise
            field = next(iter(change))
            remaining = deadline - time.monotonic()
            if field in tried or remaining <= 0:
                raise
            tried.add(field)
            observe(change)
            spec = {**spec, **change, 'timeout': remaining}


def protocol_failure(error: Exception) -> bool:
    if isinstance(error, ModelConfigurationError):
        return False
    if isinstance(error, IncompleteStream):
        return False
    if isinstance(error, UpstreamHTTPError):
        return error.status_code in (400, 422) and bool(
            re.search(
                r'\bstream(?:ing)?\b|\bstream_(?:options|mode)\b|流式',
                error.body.removeprefix('upstream stream error: '),
                re.I,
            )
        )
    return isinstance(error, (ValueError, KeyError, TypeError))


class LLM:
    def __init__(
        self,
        config_path: Path | None = None,
        log_path: Path | None = None,
        *,
        profiles_path: Path | None = None,
        state_callback: StateCallback | None = None,
        stop_event: threading.Event | None = None,
        wait_probe_seconds: float = 300,
        backoff_seconds: float = 5,
    ) -> None:
        config_path = config_path or Path(os.environ.get("MARS_MODELS_CONFIG") or ROOT / "configs/models.yaml")
        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        self.env_paths = [(config_path.parent / p).resolve() for p in cfg.get("env_files", [])]
        self.providers: dict[str, dict[str, Any]] = cfg["providers"]
        self.roles: dict[str, dict[str, Any]] = cfg["roles"]
        if self.roles.get("coder", {}).get("agent", "zcode") != "zcode":
            raise ValueError("coder.agent 只支持 zcode")
        self.fallbacks: dict[str, str] = cfg.get("fallbacks", {})
        self.retry_window_minutes = float(cfg.get("retry_window_minutes", 30))
        if not math.isfinite(self.retry_window_minutes) or self.retry_window_minutes < 0:
            raise ValueError("retry_window_minutes must be nonnegative")
        recovery = cfg.get('decision_recovery', {})
        if not isinstance(recovery, dict) or set(recovery) - DECISION_RECOVERY.keys():
            raise ValueError('decision_recovery contains invalid fields')
        self.decision_recovery = {**DECISION_RECOVERY, **recovery}
        for name, number in self.decision_recovery.items():
            if (
                isinstance(number, bool)
                or not isinstance(number, (int, float))
                or not math.isfinite(number)
                or number < 0
                or (name in ('retries', 'format_repairs') and int(number) != number)
            ):
                raise ValueError(
                    'decision_recovery values must be finite nonnegative numbers; retry counts must be integers'
                )
        self.profiles = ModelProfiles(profiles_path, providers=self.providers)
        self.state_callback = state_callback
        self.event_callback: StateCallback | None = None
        self.stop_event = stop_event or threading.Event()
        self.wait_probe_seconds, self.backoff_seconds = wait_probe_seconds, backoff_seconds
        self._slots = {role: threading.Semaphore(int(spec.get("concurrency", 2))) for role, spec in self.roles.items()}
        self.log_path = log_path
        self._log_lock, self._transport_lock, self._state_lock = threading.Lock(), threading.Lock(), threading.RLock()
        self._waiting, self._wait_started, self._wait_seconds = 0, 0.0, 0.0
        self._account_error = None
        self._configuration_error = None
        self.preflight_warnings: list[dict] = []
        self._local = threading.local()
        self.project_root: Path | None = None
        self.task_id = ""
        if log_path and log_path.parent.parent.name == "runs":
            self.project_root, self.task_id = log_path.parent.parent.parent, log_path.parent.name
        from mars import jobs

        jobs.bind_llm(self)

    def deployment(self, role: str) -> dict[str, Any]:
        spec = self.roles[role]
        provider = self.providers[spec["provider"]]
        key = self._key(provider)
        if not key:
            raise ModelConfigurationError(f"缺少模型凭据环境变量 {provider['api_key_env']}（角色 {role}）")
        return {**spec, "vendor": vendor(spec, provider), "api_base": provider["api_base"], "api_key": key}

    def preflight(self, roles=("strong", "fast", "coder")) -> None:
        missing = set(roles) - self.roles.keys()
        if missing:
            raise ValueError("缺少模型角色：" + ", ".join(sorted(missing)))
        if set(self.fallbacks) - self.roles.keys() or set(self.fallbacks.values()) - self.roles.keys():
            raise ValueError("备用模型必须引用已配置的角色")
        for role in self.roles:
            provider = self.providers.get(self.roles[role].get('provider'), {})
            if not provider.get('api_base') or not provider.get('api_key_env'):
                raise ValueError(f"模型角色 {role} 的 provider、api_base 或 api_key_env 未配置")
            self.deployment(role)
        self.preflight_warnings = []
        for role in self.roles:
            profile = self.profile(role)
            if not profile['checked']:
                warning = {
                    'role': role,
                    'model': self.roles[role]['model'],
                    'context_length': profile['context_length'],
                    'context_source': profile['context_source'],
                    'context_budget': context_budget(profile),
                    'budget_ratio': profile['context_budget_ratio'],
                }
                source = {'default': '缺省', 'config': '配置', 'probe': '体检'}.get(
                    profile['context_source'], profile['context_source']
                )
                warning['reason'] = (
                    f"角色 {role}（模型 {warning['model']}）未体检；按{source}上下文 "
                    f"{profile['context_length']} × {profile['context_budget_ratio']:g}，预算 {warning['context_budget']} token。"
                )
                self.preflight_warnings.append(warning)
                self._event('model_profile_unchecked', **warning)
                # Config-only callers consume structured warnings; keep JSON CLI output clean.
                if self.log_path is not None:
                    print(warning['reason'], file=sys.stderr, flush=True)

    def _key(self, provider: dict[str, Any]) -> str:
        name = provider["api_key_env"]
        if name in os.environ:
            return os.environ[name]
        return read_env_files(self.env_paths).get(name, "")

    def profile(self, role: str) -> dict[str, Any]:
        return self.profiles.get(self.roles[role])

    def _error(self, role: str, error: object) -> str:
        provider = self.providers[self.roles[role]["provider"]]
        return safe_error(error, {"api_key": self._key(provider)})

    def raise_if_account_error(self):
        # Retain the old entry point used by gateways and research cancellation checks.
        self.raise_if_configuration_error()

    def raise_if_configuration_error(self):
        if self._configuration_error is not None:
            raise self._configuration_error

    def _fail_account(self, role, error):
        if not account_failure(error):
            return
        self._fail_configuration(role, error)

    def _fail_configuration(self, role, error):
        if not configuration_failure(error):
            return
        with self._state_lock:
            if self._configuration_error is None:
                details = str(error)
                for provider in self.providers.values():
                    details = redact(details, self._key(provider))
                account = account_failure(error)
                message = (
                    (
                        f'模型账户余额不足、额度已用完或账户已停用（角色 {role}，模型 {self.roles[role]["model"]}，'
                        f'服务商返回：{details[:1500]}）。充值、恢复账户或更换模型后从检查点继续。'
                    )
                    if account
                    else (
                        f'模型配置错误（角色 {role}，模型 {self.roles[role]["model"]}）：{details[:2000]}；'
                        '请修正此角色的凭据、连接或模型参数后从检查点继续。'
                    )
                )
                if isinstance(error, ModelConfigurationError) and ('角色' in details or details.startswith('模型账户')):
                    message = details
                if account:
                    self._configuration_error = self._account_error = ModelAccountError(message)
                elif isinstance(error, ModelConfigurationError):
                    error.args = (message,)
                    self._configuration_error = error
                else:
                    self._configuration_error = ModelConfigurationError(message)
                self._configuration_error.status_code = http_status(error) or 400
                event = 'model_account_error' if account else 'model_configuration_error'
                self._event(
                    event,
                    role=role,
                    model=self.roles[role]['model'],
                    reason=message,
                    error=message,
                    error_type=type(self._configuration_error).__name__,
                )
            # The provider may echo credentials. Keep unsanitized exception chains out of worker tracebacks.
            raise self._configuration_error from None

    def _thinking_key(self, role):
        return (str(self.profiles.path.resolve()), self.profiles.api_base(self.roles[role]), self.roles[role]['model'])

    def always_thinking(self, role):
        with _THINKING_LOCK:
            return self._thinking_key(role) in _ALWAYS_THINKING or self.profile(role).get('thinking_policy') == 'always'

    def remember_always_thinking(self, role):
        self.remember_thinking_policy(role, 'always', source='rejection')

    def remember_thinking_policy(self, role, policy, *, source):
        with _THINKING_LOCK:
            if policy == 'always':
                _ALWAYS_THINKING.add(self._thinking_key(role))
            elif policy == 'switchable':
                _ALWAYS_THINKING.discard(self._thinking_key(role))
            self.profiles.update(self.roles[role], {'thinking_policy': policy, 'thinking_policy_source': source})

    def _compatible_completion(self, role, spec, messages, streaming, **params):
        profile = self.profile(role)
        spec = {**spec, 'max_output_tokens': self.output_capacity(role, profile)}
        if profile.get('output_token_parameter'):
            spec['output_token_parameter'] = profile['output_token_parameter']
        if profile.get('json_mode') is False:
            params.pop('response_format', None)
        if self.always_thinking(role):
            spec, params = without_disabled_thinking(spec), without_disabled_thinking(params)

        def remember(change):
            if 'thinking_policy' in change:
                self.remember_always_thinking(role)
                event = 'thinking_compatibility_retry'
            else:
                self.profiles.update(self.roles[role], change)
                event = 'model_compatibility_retry'
            details = {'requested_max_tokens': output_request(spec, params)[1]} if 'max_output_tokens' in change else {}
            self._event(event, role=role, model=spec['model'], **details, **change)

        return compatible_completion(spec, messages, streaming, observe=remember, adapt_thinking=True, **params)

    def context_budget(self, role: str) -> int:
        return context_budget(self.profile(role))

    def output_capacity(self, role, profile=None):
        profile = self.profile(role) if profile is None else profile
        limits = [max(1, profile['context_length'] - context_budget(profile))]
        for source in (self.roles[role], profile):
            if source.get('max_output_tokens'):
                limits.append(max(1, int(source['max_output_tokens'])))
        return min(limits)

    @contextmanager
    def decision_scope(self):
        """One deadline shared by choices, split fields, transport retries and format repairs."""
        if getattr(self._local, 'decision_active', False):
            yield
            return
        previous = getattr(self._local, 'recovery_deadline', float('inf'))
        self._local.decision_active = True
        self._local.recovery_deadline = min(previous, time.monotonic() + self.decision_recovery['total_seconds'])
        try:
            yield
        except TimeoutError as error:
            raise ModelUnavailable('决策恢复时间已用完，使用程序降级判断') from error
        finally:
            self._local.recovery_deadline = previous
            self._local.decision_active = False

    @contextmanager
    def interactive(self, deadline, seconds=60):
        """Interactive QA must return rather than enter the research outage-wait loop."""
        previous = {k: getattr(self._local, k, None) for k in ('recovery_deadline', 'interactive')}
        self._local.recovery_deadline = min(deadline, time.monotonic() + seconds)
        self._local.interactive = True
        try:
            yield
        finally:
            for key, value in previous.items():
                if value is None:
                    delattr(self._local, key)
                else:
                    setattr(self._local, key, value)

    @contextmanager
    def output_repair(self, role: str):
        """Retry invalid structured output without a provider's optional JSON-mode rewriting."""
        previous = getattr(self._local, 'prompt_json', False)
        self._local.prompt_json = True
        try:
            yield
            if self.roles[role].get('json_mode', True) and self.profile(role).get('json_mode') is not False:
                self.profiles.update(self.roles[role], {'json_mode': False})
                self._event('json_mode_changed', role=role, json_mode=False)
        finally:
            self._local.prompt_json = previous

    @property
    def waiting_seconds(self) -> float:
        with self._state_lock:
            return self._wait_seconds + (time.monotonic() - self._wait_started if self._waiting else 0)

    def cancel(self) -> None:
        self.stop_event.set()

    def _cancel_transport(self):
        """Poll the same stop/budget checks while awaiting headers, bytes or stream heartbeats."""
        self._sleep(0)

    def _sleep(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0, seconds)
        while True:
            self.raise_if_account_error()
            if getattr(self, "cancel_check", None):
                self.cancel_check()
            request_stop = getattr(self._local, "cancel_event", None)
            if self.stop_event.is_set() or (request_stop and request_stop.is_set()):
                raise ModelStopped("model call stopped")
            if time.monotonic() >= getattr(self._local, 'recovery_deadline', float('inf')):
                raise ModelUnavailable('当前步骤的自动重试时间已用完')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self.stop_event.wait(min(remaining, 0.25))

    def _record_inputs(self, directory, manifest, packed, tag):
        """Reference only a durable, same-run receipt identical to the redacted request."""
        from mars.project import digest

        messages = packed
        for provider in self.providers.values():
            messages = redact(messages, self._key(provider))
        inline = {'context_manifest': manifest, 'messages': messages}
        if not (manifest and directory and self.project_root):
            return inline, []
        path = (Path(self.project_root) / manifest).resolve()
        try:
            if path.parent != directory.resolve() / 'context' or path.suffix != '.json':
                return inline, []
            receipt = json.loads(path.read_text(encoding='utf-8'))
            sources = receipt['entries']
            if receipt['messages'] != messages or not isinstance(sources, list):
                return {'context_manifest': '', 'messages': messages}, []
        except (OSError, ValueError, KeyError, TypeError):
            return {'context_manifest': '', 'messages': messages}, []
        run = getattr(self, 'context_run', None)
        if run is not None and not getattr(getattr(run.kernel, 'context', None), 'artifact_policy', None):
            if not (tag.startswith('step1.') and sources):
                return inline, sources
            inputs = {'context_manifest': manifest}
        else:
            inputs = {'context_manifest': manifest, 'input_sha256': digest(messages)}
        return inputs, [
            {k: row[k] for k in ('id', 'kind', 'source', 'precision', 'tokens') if k in row} for row in sources
        ]

    def _log(self, record: dict[str, Any]) -> None:
        if self.log_path is None:
            return
        is_call = "role" in record and "model" in record and "event" not in record
        if is_call:
            record.setdefault("call_id", uuid.uuid4().hex)
            record.setdefault("task_id", self.task_id)
            record.setdefault("context_manifest", getattr(self._local, "context_manifest", ""))
            request = getattr(self._local, "context_request", {})
            record.update({k: request[k] for k in ("family", "iteration") if k in request})
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        for provider in self.providers.values():
            record = redact(record, self._key(provider))
        with self._log_lock, self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            if is_call and self.project_root is not None:
                from mars.store import Store

                Store(self.project_root).record_call(record, task_id=self.task_id, id=record["call_id"])

    def _event(self, event: str, **details: Any) -> None:
        self._log({"ts": time.time(), "event": event, **details})
        if self.event_callback:
            self.event_callback(event, details)

    def transport(self, role: str, *, timeout_seconds: float | None = None) -> bool:
        spec = self.roles[role]
        if isinstance(spec.get("stream"), bool):
            return spec["stream"]
        with self._transport_lock:
            profile = self.profile(role)
            if not profile.get("transport"):
                from mars.modelcheck import connection_options, probe_transports, select_transport

                spec = self.deployment(role)
                if timeout_seconds is not None:
                    spec["timeout"] = min(float(spec["timeout"]), max(timeout_seconds / 8, 0.001))
                try:
                    probes = probe_transports(spec, fail_configuration=True)
                except ModelConfigurationError as error:
                    self._fail_configuration(role, error)
                transport = select_transport(probes)
                failures = [
                    p.get("error", "failed") for checks in probes.values() for p in checks.values() if not p.get("ok")
                ]
                profile = self.profiles.update(
                    spec,
                    {
                        **connection_options(probes.get(transport, {})),
                        "transport": transport,
                        "available": transport is not None,
                        "probes": redact(probes, spec["api_key"]),
                        "error": " | ".join(failures) if transport is None else None,
                    },
                )
            if not profile.get("transport"):
                failures = [
                    f"{mode}.{kind}: {result.get('error', 'failed')}"
                    for mode, probes in profile.get("probes", {}).items()
                    for kind, result in probes.items()
                    if not result.get("ok")
                ]
                reason = " | ".join(failures) or "model has no usable transport"
                self._fail_account(role, RuntimeError(reason))
                self._fail_configuration(role, RuntimeError(reason))
                raise ModelUnavailable(reason)
            return profile["transport"] == "stream"

    def _adaptive(
        self, role: str, messages: list[dict[str, Any]], *, timeout_seconds: float | None = None, **params: Any
    ) -> tuple[dict[str, Any], float | None, float]:
        spec = self.deployment(role)
        started = time.monotonic()
        deadline = getattr(self._local, 'recovery_deadline', float('inf'))
        if deadline <= started:
            raise ModelUnavailable('当前步骤的自动重试时间已用完')
        spec['timeout'] = min(float(spec['timeout']), deadline - started)
        if getattr(self._local, 'interactive', False):
            spec['first_output_timeout'] = min(45, spec['timeout'])
            spec['idle_timeout'] = min(30, spec['timeout'])
        if math.isfinite(deadline):
            timeout_seconds = min(timeout_seconds if timeout_seconds is not None else float('inf'), deadline - started)
        profile = self.profile(role)
        budget = getattr(getattr(self, 'context_run', None), 'budget', None)
        if budget and getattr(budget, 'phase', '') == 'step1':
            status = budget.snapshot()
            spec['timeout'] = min(
                float(spec['timeout']),
                max(0.001, (status['limits']['step1_minutes'] - status['used']['step1_minutes']) * 60),
            )
        params['max_tokens'] = min(
            int(params.get('max_tokens') or params.get('max_completion_tokens') or spec.get('max_tokens', 4096)),
            self.output_capacity(role, profile),
        )
        if (
            not spec.get("json_mode", True)
            or profile.get('json_mode') is False
            or getattr(self._local, 'prompt_json', False)
        ):
            params.pop("response_format", None)
        streaming = self.transport(role, timeout_seconds=timeout_seconds)
        if timeout_seconds is not None:
            remaining = timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("model retry window exhausted during transport checks")
            spec["timeout"] = min(float(spec["timeout"]), remaining)
        try:
            return self._compatible_completion(
                role,
                spec,
                messages,
                streaming,
                on_delta=getattr(self._local, "activity_delta", None),
                cancel_check=self._cancel_transport,
                **params,
            )
        except Exception as error:
            self._fail_account(role, error)
            tried = getattr(self._local, "protocol_tried", set())
            if not protocol_failure(error) or role in tried:
                raise
            tried.add(role)
            self._local.protocol_tried = tried
            if timeout_seconds is not None:
                remaining = timeout_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    raise TimeoutError("model retry window exhausted before protocol retry") from error
                spec["timeout"] = min(float(spec["timeout"]), remaining)
            self._event('model_request', role=role, protocol_retry=True)
            data = self._compatible_completion(
                role,
                spec,
                messages,
                not streaming,
                on_delta=getattr(self._local, "activity_delta", None),
                cancel_check=self._cancel_transport,
                **params,
            )
            mode = "nonstream" if streaming else "stream"
            self.profiles.update(self.roles[role], {"transport": mode, "available": True})
            self.roles[role]["stream"] = "auto"
            self._event(
                "transport_changed", role=role, model=spec["model"], transport=mode, error=safe_error(error, spec)
            )
            return data

    def _retry(
        self, role: str, messages: list[dict[str, Any]], tag: str, *, window_minutes: float, **params: Any
    ) -> tuple[dict[str, Any], float | None, float]:
        self.deployment(role)
        deadline = time.monotonic() + 60 * window_minutes
        attempt = 0
        while True:
            if getattr(self, 'before_call', None):
                self.before_call()
            self._sleep(0)
            try:
                while not self._slots[role].acquire(timeout=0.25):
                    self._sleep(0)
                try:
                    self._sleep(0)
                    remaining = max(0.001, deadline - time.monotonic()) if window_minutes else None
                    request_started = time.monotonic()
                    self._event('model_request', role=role, tag=tag)
                    result = self._adaptive(role, messages, timeout_seconds=remaining, **params)
                    self._sleep(0)
                    if getattr(self, 'before_call', None):
                        self.before_call()  # Recheck the protected inputs before using the reply.
                    return result
                finally:
                    self._slots[role].release()
            except ModelConfigurationError as error:
                self._fail_configuration(role, error)
            except (ModelStopped, ModelUnavailable, ModelReplyError):
                raise
            except Exception as error:
                self._fail_configuration(role, error)
                remaining = deadline - time.monotonic()
                if getattr(self._local, 'decision_active', False):
                    raise
                if remaining <= 0:
                    raise
                self._event(
                    "model_retry",
                    role=role,
                    tag=tag,
                    attempt=attempt + 1,
                    request_seconds=round(time.monotonic() - request_started, 3),
                    delay_seconds=min(remaining, 60, self.backoff_seconds * 2 ** min(attempt, 8)),
                    error=self._error(role, error),
                )
                self._sleep(min(remaining, 60, self.backoff_seconds * 2 ** min(attempt, 8)))
                if time.monotonic() >= deadline:
                    raise
                attempt += 1

    def _waiting_state(self, entering: bool, role: str, tag: str, *, resumed: bool = True) -> None:
        with self._state_lock:
            self._waiting += 1 if entering else -1
            if entering and self._waiting == 1:
                self._wait_started = time.monotonic()
            elif not entering and self._waiting == 0:
                self._wait_seconds += time.monotonic() - self._wait_started
            else:
                return
            state = "waiting_model" if entering else "running" if resumed else "model_wait_cancelled"
            details = {
                "role": role,
                "tag": tag,
                "waiting_seconds": self.waiting_seconds,
                "waited_seconds": 0.0 if entering else time.monotonic() - self._wait_started,
            }
            self._event(state, **details)
            if self.state_callback and (entering or resumed):
                self.state_callback(state, details)

    def _wait_available(self, roles: list[str], tag: str) -> str:
        self._waiting_state(True, roles[0], tag)
        recovered, attempt = False, 0
        try:
            while True:
                remaining = getattr(self._local, 'recovery_deadline', float('inf')) - time.monotonic()
                if remaining <= 0:
                    raise ModelUnavailable('当前步骤的自动重试时间已用完')
                self._sleep(min(self.wait_probe_seconds, remaining))
                for role in roles:
                    try:
                        spec = self.deployment(role)
                        spec['timeout'] = min(float(spec['timeout']), 30, max(0.001, remaining))
                        spec['idle_timeout'] = min(float(spec.get('idle_timeout', 180)), 15)
                        configured = spec.get("stream")
                        preferred = (
                            configured
                            if isinstance(configured, bool)
                            else self.profile(role).get("transport") != "nonstream"
                        )
                        streaming = preferred if attempt % 2 == 0 else not preferred
                        self._event('model_request', role=role, tag=tag, probe=True)
                        self._compatible_completion(
                            role,
                            spec,
                            [{"role": "user", "content": "Reply with the single word pong."}],
                            streaming,
                            allow_incomplete=True,
                            cancel_check=self._cancel_transport,
                            max_tokens=128,
                        )
                        self._sleep(0)
                        self.profiles.update(
                            self.roles[role], {"transport": "stream" if streaming else "nonstream", "available": True}
                        )
                        if streaming != preferred:
                            self.roles[role]["stream"] = "auto"
                            self._event(
                                "transport_changed", role=role, transport="stream" if streaming else "nonstream"
                            )
                        recovered = True
                        return role
                    except ModelStopped:
                        raise
                    except Exception as error:
                        self._fail_configuration(role, error)
                        self._event("waiting_probe_failed", role=role, error=self._error(role, error))
                attempt += 1
        finally:
            self._waiting_state(
                False,
                roles[0],
                tag,
                resumed=recovered or (not self.stop_event.is_set() and self._configuration_error is None),
            )

    def _call_params(self, role: str, tag: str, params: dict, messages=()) -> dict:
        params = params.copy()
        if tag.startswith(("step1.", "onboarding.", "director.")):
            stage = tag.split(".")[1].split(":")[0]
            limit = {"propose": 6144, "analyze": 4096, "design": 4096, "evaluate": 6144}.get(stage, 2048)
            if tag.startswith('director.'):
                # A reply to the user: a contract draft or a table, plus the reasoning of models that always think,
                # does not fit the short stage default and came back cut off with nothing to show.
                limit = 6144
            if stage == 'revise':
                # The structured caller sizes revisions from the actual proposal and model capability.
                limit = self.revision_limit(role, messages)
            if self.profile(role)['tier'] == 'weak':
                if stage != 'revise':
                    limit = min(limit, 3072)
            if tag.endswith(':repair') and params.get('max_tokens'):
                # A structured repair sizes its own retry. Reapplying the first-turn cap can truncate it again.
                limit = self.output_capacity(role)
            params['max_tokens'] = min(int(params.get('max_tokens') or limit), max(1, limit))
            if self.roles[role].get('reasoning_effort'):
                params.setdefault('reasoning_effort', 'low')
            role_spec = self.roles[role]
            body = (
                thinking_params({**role_spec, 'vendor': vendor(role_spec, self.providers[role_spec['provider']])})
                .get('extra_body', {})
                .copy()
            )
            if not self.always_thinking(role) and 'thinking' in body:
                body['thinking'] = {"type": "disabled"}
            if not self.always_thinking(role) and 'enable_thinking' in body.get('chat_template_kwargs', {}):
                body['chat_template_kwargs'] = {**body['chat_template_kwargs'], 'enable_thinking': False}
            if not self.always_thinking(role) and 'enable_thinking' in body:
                body['enable_thinking'] = False
            if body:
                params.setdefault('extra_body', body)
        if self.always_thinking(role):
            params = without_disabled_thinking(params)
        return params

    def revision_limit(self, role, messages):
        from mars.context import tokens

        capacity = self.output_capacity(role)
        size = sum(tokens(str(message.get('content', ''))) for message in messages)
        size += sum(tokens(entry.full) for entry in getattr(self._local, 'context_request', {}).get('entries', ()))
        return min(capacity, max(int(self.roles[role].get('max_tokens', 4096)), 2048 + 2 * size))

    def chat(
        self,
        role: str,
        messages: list[dict[str, Any]],
        *,
        tag: str = "",
        cancel_event: threading.Event | None = None,
        **params: Any,
    ) -> dict[str, Any]:
        """Shared entry for research, standalone tasks and the coding-agent gateway (including native tools)."""
        if getattr(self, "before_call", None):
            self.before_call()
        chain = [role] + ([self.fallbacks[role]] if role in self.fallbacks and tag != 'context.summary' else [])
        self.raise_if_account_error()
        try:
            self.deployment(role)  # primary configuration/credentials fail before entering recovery
        except Exception as error:
            self._fail_configuration(role, error)
            raise
        self._local.cancel_event = cancel_event
        self._local.protocol_tried = set()
        started = time.monotonic()
        waiting_at_start = self.waiting_seconds
        while True:
            for current in chain:
                if time.monotonic() >= getattr(self._local, 'recovery_deadline', float('inf')):
                    raise ModelUnavailable('当前步骤的自动重试时间已用完')
                from mars.context import ContextBudgetExceeded, prepare_call

                try:
                    current_params = self._call_params(current, tag, params, messages)
                    packed, manifest = prepare_call(self, current, messages, tag, current_params, requested_role=role)
                except Exception as error:
                    # A local oversized paper list is recoverable by partitioning the batch.
                    # Do not poison the shared LLM for all of its subsequent subrequests.
                    split = (
                        isinstance(error, ContextBudgetExceeded)
                        and tag.split(':', 1)[0].split('.part', 1)[0] == 'step1.screen'
                        and getattr(getattr(self, 'context_run', None), 'context_draft', None)
                    )
                    if not split:
                        self._fail_configuration(current, error)
                    raise
                from mars.activity import Action, current as activity_directory, label as activity_label, next_step

                run = getattr(self, 'context_run', None)
                directory = activity_directory(self.project_root, run)
                inputs, sources = self._record_inputs(directory, manifest, packed, tag)
                self._local.context_manifest = inputs['context_manifest']
                activity = Action(
                    directory,
                    activity_label(tag),
                    inputs=inputs,
                    subject=getattr(self._local, 'context_request', {}).get('subject')
                    or getattr(self._local, 'context_request', {}).get('family'),
                    family=getattr(self._local, 'context_request', {}).get('family'),
                    iteration=getattr(self._local, 'context_request', {}).get('iteration'),
                    sources=sources,
                    next_step=next_step(tag),
                    purpose=getattr(getattr(self, 'context_run', None), 'contract', {}).get('objective')
                    or getattr(self._local, 'context_request', {}).get('query', ''),
                    secrets=[self._key(p) for p in self.providers.values()],
                    role=current,
                    model=self.roles[current]['model'],
                    tag=tag,
                    transport='stream'
                    if self.roles[current].get('stream') is True or self.profile(current).get('transport') == 'stream'
                    else 'nonstream',
                )
                self._local.activity_delta = activity.delta
                activity.answer_blocks = getattr(self._local, 'context_request', {}).get('answer_blocks', {})
                activity.record['facts_only'] = bool(getattr(self._local, 'context_request', {}).get('facts_only'))
                try:
                    data, first, _ = self._retry(
                        current,
                        packed,
                        tag,
                        window_minutes=self.retry_window_minutes
                        if current == role and not getattr(self._local, 'interactive', False)
                        else 0,
                        **current_params,
                    )
                except ModelStopped:
                    activity.finish(error="已停止", status='interrupted')
                    raise
                except ModelReplyError as error:
                    usage = self._summary_usage(tag, packed, error.response)
                    activity.finish(
                        (error.response.get('choices') or [{}])[0].get('message', {}).get('content'),
                        error=self._error(current, error),
                        **usage,
                    )
                    self._log(
                        {
                            'ts': time.time(),
                            'tag': tag,
                            'role': current,
                            'model': self.roles[current]['model'],
                            'ok': False,
                            'error': self._error(current, error),
                            'output': (error.response.get('choices') or [{}])[0].get('message', {}).get('content'),
                            **usage,
                        }
                    )
                    raise
                except Exception as error:
                    if configuration_failure(error):
                        usage = self._summary_usage(tag, packed)
                        activity.finish(status='interrupted', stop_reason='model_configuration_error', **usage)
                        # Keep per-call diagnostics inspectable without emitting the shared failure again.
                        activity.record['error'] = self._error(current, error)
                        if activity.path:
                            activity.persist()
                        if tag == 'context.summary':
                            self._log(
                                {
                                    'ts': time.time(),
                                    'tag': tag,
                                    'role': current,
                                    'model': self.roles[current]['model'],
                                    'ok': False,
                                    'error': self._error(current, error),
                                    **usage,
                                }
                            )
                        self._fail_configuration(current, error)
                    activity.finish(error=self._error(current, error))
                    fallback_cause = self._error(current, error)
                    self._log(
                        {
                            "ts": time.time(),
                            "tag": tag,
                            "role": current,
                            "ok": False,
                            "model": self.roles[current]["model"],
                            "error": self._error(current, error),
                            **self._summary_usage(tag, packed),
                        }
                    )
                    if getattr(self._local, 'decision_active', False) and current == chain[-1]:
                        raise
                    continue
                message = data["choices"][0]["message"]
                usage = self._summary_usage(tag, packed, data)
                activity.finish(
                    message.get('content') or (message if message.get('tool_calls') else ''),
                    **usage,
                )
                self._local.activity_delta = None
                status = "degraded_completed" if current != role else "completed"
                if current != role:
                    self._event(
                        "model_fallback",
                        role=role,
                        fallback=current,
                        completion_status="降级完成",
                        tag=tag,
                        details=locals().get("fallback_cause", "主模型未完成本次调用"),
                        reason="主模型未完成本次调用",
                        consequence="使用备用模型完成当前步骤",
                    )
                elapsed = time.monotonic() - started
                waited = self.waiting_seconds - waiting_at_start
                self._log(
                    {
                        "ts": time.time(),
                        "tag": tag,
                        "role": current,
                        "requested_role": role,
                        "model": self.roles[current]["model"],
                        "seconds": round(elapsed, 3),
                        "waiting_seconds": round(waited, 3),
                        "active_seconds": round(max(0, elapsed - waited), 3),
                        "first_token_s": first,
                        "ok": True,
                        "status": status,
                        "reasoning_chars": len(message.get("reasoning_content") or ""),
                        **usage,
                        **(
                            {'input_sha256': inputs['input_sha256']} if 'input_sha256' in inputs else {'prompt': packed}
                        ),
                        "output": message.get("content") or "",
                    }
                )
                return data
            if getattr(self._local, 'interactive', False):
                raise ModelUnavailable(locals().get('fallback_cause', '本次问答的模型等待时间已用完'))
            recovered = self._wait_available(chain, tag)
            chain = [recovered, *[current for current in chain if current != recovered]]

    @staticmethod
    def _summary_usage(tag, messages, data=None):
        usage = token_usage((data or {}).get('usage'))
        if tag == 'context.summary' and (usage['input_tokens'] is None or usage['output_tokens'] is None):
            from mars.context import call_tokens, dump

            usage['input_tokens'] = usage['input_tokens'] or sum(call_tokens(dump(m)) + 16 for m in messages)
            message = ((data or {}).get('choices') or [{}])[0].get('message') or {}
            usage['output_tokens'] = usage['output_tokens'] or (call_tokens(dump(message)) if message else 0)
            usage['usage_estimated'] = True
        return usage

    def text(
        self,
        role: str,
        messages: list[dict[str, str]],
        *,
        json_mode: bool = False,
        max_tokens: int | None = None,
        tag: str = "",
    ) -> str:
        data = self.chat(
            role,
            messages,
            tag=tag,
            max_tokens=max_tokens,
            response_format={"type": "json_object"} if json_mode and self.roles[role].get("json_mode", True) else None,
        )
        return strip_thinking(data["choices"][0]["message"].get("content") or "")

    def structured(
        self, role: str, messages: list[dict[str, str]], schema: type[Schema], *, tag: str = "", repairs: int = 2
    ) -> Schema:
        if tag.startswith('director.') and not getattr(self._local, 'interactive', False):
            from mars.director_agent import DIRECTOR_TIMEOUT

            with self.interactive(time.monotonic() + DIRECTOR_TIMEOUT, DIRECTOR_TIMEOUT):
                return self.structured(role, messages, schema, tag=tag, repairs=repairs)
        if tag.startswith('director.'):
            from mars.director_agent import structured

            return structured(self, role, messages, schema, tag=tag)
        if tag.startswith('step2.decide') and not getattr(self._local, 'decision_active', False):
            with self.decision_scope():
                return self.structured(role, messages, schema, tag=tag, repairs=repairs)
        if getattr(self._local, 'interactive', False):
            repairs = 0
        run = getattr(self, "context_run", None)
        if run is not None:
            from mars.recovery import limits

            repairs = int(limits(run)["format_repairs"])
        if getattr(self._local, 'decision_active', False):
            repairs = int(self.decision_recovery['format_repairs'])
        names = getattr(self._local, 'context_request', {}).get('diagnostic_names')
        if names is not None:
            from mars.diagnostics import enum_schema

            schema = enum_schema(schema, names)
        fields = list(schema.model_fields)
        if self.profile(role)["tier"] == "weak" and len(fields) > 6:
            result: dict[str, Any] = {}
            history = list(messages)
            middle = (len(fields) + 1) // 2
            for index, names in enumerate((fields[:middle], fields[middle:]), 1):
                part = create_model(
                    f"{schema.__name__}Part{index}",
                    __config__=schema.model_config,
                    **{
                        name: (schema.model_fields[name].rebuild_annotation(), copy.deepcopy(schema.model_fields[name]))
                        for name in names
                    },
                )
                part_messages = history
                menu = getattr(self._local, 'context_request', {}).get('diagnostic_message')
                if menu and tag.startswith('step1.') and not {'diagnostics', 'next_change'}.intersection(names):
                    part_messages = [message for message in history if message is not menu]
                answer = self._structured(role, part_messages, part, tag=f"{tag}.part{index}", repairs=repairs)
                result.update(answer.model_dump(by_alias=True))
                history.append(
                    {"role": "assistant", "content": json.dumps(answer.model_dump(by_alias=True), ensure_ascii=False)}
                )
            return schema.model_validate(result)
        return self._structured(role, messages, schema, tag=tag, repairs=repairs)

    def _structured(
        self, role: str, messages: list[dict[str, str]], schema: type[Schema], *, tag: str, repairs: int
    ) -> Schema:
        messages = [*messages, schema_message(schema)]
        initial = (
            {} if tag.startswith('step1.revise') else {'max_tokens': int(self.roles[role].get('max_tokens', 4096))}
        )
        output_limit = self._call_params(role, tag, initial, messages)['max_tokens']
        for attempt in range(repairs + 1):
            content = ''
            received = False
            try:
                with self.output_repair(role) if attempt else nullcontext():
                    content = self._structured_text(
                        role, messages, tag=tag if attempt == 0 else tag + ':repair', max_tokens=output_limit
                    )
                    from mars.proposal_audit import capture

                    capture(tag, content)
                    received = True
                    result = schema.model_validate(normalize_fields(schema, extract_json(content)))
                    if getattr(self, 'context_run', None):
                        from mars.gates import format_result

                        format_result(self.context_run, tag, True, '输出格式校验通过')
                    return result
            except ModelReplyError as error:
                content = (error.response.get('choices') or [{}])[0].get('message', {}).get('content', '')
                failure = error
            except (ValueError, ValidationError) as error:
                if not received:
                    raise
                failure = error
            from mars.proposal_audit import model_failure

            if getattr(self, 'context_run', None):
                from mars.gates import format_result

                format_result(self.context_run, tag, False, str(failure))
            model_failure(tag, failure, content)
            self._event(
                "format_retry" if attempt < repairs else "format_unavailable",
                role=role,
                tag=tag,
                attempt=attempt + 1,
                error=self._error(role, failure),
            )
            if attempt == repairs:
                names = getattr(self._local, 'context_request', {}).get('diagnostic_names')
                if names is not None and content:
                    from mars.diagnostics import invalid, record_removal, strip

                    try:
                        value = normalize_fields(schema, extract_json(content))
                        if isinstance(value, dict) and invalid(value, names):
                            clean = schema.model_validate(strip(value, names))
                            record_removal(self.context_run, value, names, tag)
                            return clean
                    except (ValueError, ValidationError):
                        pass
                raise StructuredOutputError(tag, failure, content) from failure
            if isinstance(failure, ModelReplyError) and failure.truncated:
                output_limit = min(max(8192, output_limit * 2), self.output_capacity(role))
            context = ""
            if hasattr(schema, "repair_context"):
                try:
                    context = schema.repair_context(extract_json(content))
                except ValueError:
                    context = schema.repair_context({})
            messages = [
                *messages,
                *([{"role": "assistant", "content": content}] if content else []),
                {
                    "role": "user",
                    "content": f"上面的输出不符合要求：{str(failure)[:1500]}\n{context}\n"
                    "思考请简洁（输出长度有上限，过长的思考会截断正文），只输出修正后的完整 JSON。",
                },
            ]
        raise AssertionError("unreachable")

    def _structured_text(self, role, messages, *, tag, max_tokens):
        if not getattr(self._local, 'decision_active', False):
            return self.text(role, messages, json_mode=True, tag=tag, max_tokens=max_tokens)
        from mars.recovery import transport_failure

        config = self.decision_recovery
        for attempt in range(int(config['retries']) + 1):
            try:
                self._sleep(0)
                return self.text(role, messages, json_mode=True, tag=tag, max_tokens=max_tokens)
            except Exception as error:
                remaining = self._local.recovery_deadline - time.monotonic()
                if not transport_failure(error) or attempt == config['retries'] or remaining <= 0:
                    raise
                delay = min(config['backoff_seconds'] * 2**attempt, 30, remaining)
                self._event(
                    'decision_retry',
                    role=role,
                    tag=tag,
                    attempt=attempt + 1,
                    delay_seconds=delay,
                    error=self._error(role, error),
                    failure_kind='transport',
                )
                self._sleep(delay)
        raise AssertionError('unreachable')
