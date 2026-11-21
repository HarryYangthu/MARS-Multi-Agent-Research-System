"""Shared account-failure classification for model transports and optional search services."""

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
