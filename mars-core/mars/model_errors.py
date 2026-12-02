"""Shared deterministic configuration/account and transient transport classification."""

from __future__ import annotations

import json
import re


class ModelUnavailable(RuntimeError):
    pass


class ModelConfigurationError(ModelUnavailable):
    """A rejected request needs corrected credentials/model settings, rather than outage waiting."""


class ModelAccountError(ModelConfigurationError):
    """Billing, exhausted account quota or a disabled account requires user action."""


# Numeric codes are deliberately limited to confirmed account errors. Rate/concurrency codes are not included.
ACCOUNT_CODES = {'1113', 'arrearage', 'isv.out_of_service', 'insufficient_quota', 'billing_hard_limit_reached'}
ACCOUNT_TEXT = re.compile(
    r'insufficient[\s_-]*(?:quota|balance|credits?|funds|resources?)|billing|arrearage|'
    r'(?:account|账户|账号)[\s\S]{0,24}(?:disabled|suspended|deactivated|inactive|closed|blocked|locked|停用|禁用|冻结|暂停|封禁|注销)|'
    r'(?:balance|credits?)[\s\S]{0,20}(?:insufficient|exhausted|depleted|too low)|'
    r'(?:out of|not enough|no available)[\s_-]+(?:credits?|balance|resources?)|余额不足|欠费|资源包',
    re.I,
)
QUOTA_TEXT = re.compile(
    r'quota[\s_-]*(?:(?:has been|is)[\s_-]*)?(?:exceeded|exhausted|depleted)|'
    r'(?:exceeded|exhausted)[\s_-]*(?:your[\s_-]*)?(?:current[\s_-]*)?quota|'
    r'(?:额度|配额)[\s\S]{0,16}(?:用完|用尽|耗尽|不足|超限|超过|已满)',
    re.I,
)
RATE_TEXT = re.compile(
    r'rate[\s_-]*limit|too many requests|per (?:second|minute)|\b[tr]pm\b|频率|速率|并发|每秒|每分钟', re.I
)

# 1210 is a general parameter code: require thinking-specific text as well.
ALWAYS_THINKING_CODES = {'1210'}
ALWAYS_THINKING_TEXT = re.compile(
    r'始终思考|(?:不支持|不能|无法|不允许)(?:关闭|禁用)思考|'
    r'(?:thinking|reasoning)[\s\S]{0,32}(?:always[\s_-]*(?:on|enabled)|cannot be disabled|must be enabled)|'
    r'(?:cannot|can not|not support|unsupported|not allowed)[\s\S]{0,24}'
    r'(?:disabl\w*|turn\w* off)[\s\S]{0,24}(?:thinking|reasoning)',
    re.I,
)
TRANSIENT_HTTP = {408, 409, 425, 429}


def error_text(error=None, body=None) -> str:
    if body is None:
        body = getattr(error, 'body', None)
        if body is None:
            body = getattr(getattr(error, 'response', None), 'text', None)
    text = json.dumps(body, ensure_ascii=False, default=str) if isinstance(body, (dict, list)) else str(body or '')
    # Decode escaped JSON even when a transport prefixed its message with HTTP status.
    start = text.find('{')
    if start >= 0:
        try:
            text = text[:start] + json.dumps(json.loads(text[start:]), ensure_ascii=False)
        except ValueError:
            pass
    return text + ('\n' + str(error) if error is not None else '')


def http_status(error=None, status=None, body=None) -> int | None:
    response = getattr(error, 'response', None)
    status = status or getattr(error, 'status_code', None) or getattr(response, 'status_code', None)
    if str(status).isdigit() and 400 <= int(status) <= 599:
        return int(status)
    match = re.search(r'\bHTTP\s+(4\d\d|5\d\d)\b', error_text(error, body), re.I)
    if not match:
        match = re.search(r'''["']status(?:_code)?["']\s*:\s*(4\d\d|5\d\d)\b''', error_text(error, body))
    return int(match[1]) if match else None


def always_thinking_rejection(error=None, *, status=None, body=None) -> bool:
    text = error_text(error, body)
    codes = set(re.findall(r'''["'](?:code|error_code)["']\s*:\s*["']?([\w.]+)''', text, re.I))
    return bool(
        (http_status(error, status, body) in (400, 422) or codes & ALWAYS_THINKING_CODES)
        and ALWAYS_THINKING_TEXT.search(text)
    )


def output_limit_rejection(error, requested):
    """Accept only bounds reported for the output parameter, never a context window or account quota."""
    if http_status(error) not in (400, 422):
        return None
    try:
        body = json.loads(getattr(error, 'body', ''))
    except (ValueError, TypeError):
        body = {}
    details = body.get('detail') if isinstance(body, dict) else None
    for item in details if isinstance(details, list) else ():
        if not isinstance(item, dict) or (item.get('loc') or [None])[-1] not in ('max_tokens', 'max_completion_tokens'):
            continue
        upper = (item.get('ctx') or {}).get('le')
        if type(upper) is int and 0 < upper < requested:
            return upper
    text = error_text(error).lower()
    parameter = r'\bmax_(?:completion_)?tokens\b'
    number = r'(\d+(?:,\d{3})*)'
    patterns = (
        parameter + r'[^\n{}\[\]]{0,90}[\[(]\s*\d+\s*[,，]\s*' + number + r'\s*\]',
        parameter + r'[^\n{}]{0,60}?(?:between|from|范围为|取值范围)\s*\d+\s*(?:and|to|[-~至])\s*' + number,
        parameter
        + r'''[\s'"：:]{0,8}(?:must be (?:less than or equal to|at most)|must not exceed|cannot exceed|maximum(?: is)?|不能超过|最大(?:值)?为|<=|≤)\s*'''
        + number,
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match and not re.search(r'context|prompt|input|上下文|输入', match[0], re.I):
            upper = int(match[1].replace(',', ''))
            return upper if 0 < upper < requested else None
    return None


def configuration_failure(error=None, *, status=None, body=None) -> bool:
    """Request rejection needs user action; special compatibility repairs run before this guard."""
    code = http_status(error, status, body)
    return (
        isinstance(error, ModelConfigurationError)
        or bool(re.search(r'\b(?:ContextBudgetExceeded|ModelConfigurationError)\b', error_text(error, body)))
        or account_failure(error, status=status, body=body)
        or code is not None
        and 400 <= code < 500
        and code not in TRANSIENT_HTTP
    )


def raise_configuration(error) -> None:
    """Optional stages and agent-result adapters must never swallow deterministic failures."""
    if not configuration_failure(error):
        return
    if isinstance(error, ModelConfigurationError):
        raise error
    cls = ModelAccountError if account_failure(error) else ModelConfigurationError
    raise cls(str(error)) from error


def account_failure(error=None, *, status=None, body=None) -> bool:
    """402 is definitive; all other statuses require account-specific text or a confirmed code."""
    if isinstance(error, ModelAccountError):
        return True
    if any(str(getattr(error, name, '')).lower() in ACCOUNT_CODES for name in ('code', 'error_code')):
        return True
    response = getattr(error, 'response', None)
    status = status or getattr(error, 'status_code', None) or getattr(response, 'status_code', None)
    status = status or getattr(error, 'code', None)
    if str(status) == '402':
        return True
    if body is None:
        body = getattr(error, 'body', None)
        if body is None and response is not None:
            body = getattr(response, 'text', None)
    text = json.dumps(body, ensure_ascii=False, default=str) if isinstance(body, (dict, list)) else str(body or '')
    if text.lstrip().startswith(('{', '[')):
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False)
        except ValueError:
            pass
    if error is not None:
        text += '\n' + str(error)
    codes = re.findall(r'''["'](?:code|error_code|type)["']\s*:\s*["']?([\w.]+)''', text, re.I)
    return bool(
        ACCOUNT_CODES.intersection(code.lower() for code in codes)
        or ACCOUNT_TEXT.search(text)
        or QUOTA_TEXT.search(text)
        and not RATE_TEXT.search(text)
        or re.search(r'\bHTTP\s+402\b', text, re.I)
    )
