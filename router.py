# -*- coding: utf-8 -*-
"""纯逻辑分流器：不依赖 AstrBot，方便单测。

规则字段：
    platforms   平台实例 ID / 适配器名，逗号或空格分隔；留空 = 不限
    chat_type   any / private / group
    user_ids    发送者 ID，逗号或空格分隔；留空 = 不限
    group_ids   群 ID，逗号或空格分隔；留空 = 不限
    admin_only  是否只允许 AstrBot 管理员触发
    persona_id  目标人格 ID；留空 = 不改人格
    provider_id 目标提供商 ID；留空 = 不改提供商
    model       目标模型名；留空 = 使用提供商默认模型
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

CHAT_TYPE_ANY = "any"
CHAT_TYPE_PRIVATE = "private"
CHAT_TYPE_GROUP = "group"
_VALID_CHAT_TYPES = {CHAT_TYPE_ANY, CHAT_TYPE_PRIVATE, CHAT_TYPE_GROUP}

_SPLIT_RE = re.compile(r"[\s,，、;；|]+")

# 仓库只带通用规则引擎，具体人格 ID、用户 ID、群号、提供商 ID 都由使用者在
# AstrBot 插件配置里自行填写。
DEFAULT_RULES: list[dict[str, Any]] = []


@dataclass(frozen=True)
class RouteEvent:
    """一次消息事件里参与分流匹配的字段。"""

    platform_id: str = ""
    platform_name: str = ""
    chat_type: str = ""
    user_id: str = ""
    group_id: str = ""
    is_admin: bool = False


@dataclass(frozen=True)
class NormalizedRule:
    """归一化后的规则，集合方便匹配、源码方便打日志。"""

    name: str
    platforms: frozenset[str]
    chat_type: str
    user_ids: frozenset[str]
    group_ids: frozenset[str]
    admin_only: bool
    persona_id: str
    provider_id: str
    model: str


def split_values(value: Any) -> list[str]:
    """把配置里的 ID 字段拆成字符串列表，兼容字符串和列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set, frozenset)):
        result: list[str] = []
        for item in value:
            result.extend(split_values(item))
        return result
    text = str(value).strip()
    if not text:
        return []
    return [part for part in _SPLIT_RE.split(text) if part]


def normalize_chat_type(value: Any) -> str:
    raw = str(value or CHAT_TYPE_ANY).strip().lower()
    aliases = {
        "": CHAT_TYPE_ANY,
        "*": CHAT_TYPE_ANY,
        "all": CHAT_TYPE_ANY,
        "any": CHAT_TYPE_ANY,
        "任意": CHAT_TYPE_ANY,
        "friend": CHAT_TYPE_PRIVATE,
        "private": CHAT_TYPE_PRIVATE,
        "私聊": CHAT_TYPE_PRIVATE,
        "group": CHAT_TYPE_GROUP,
        "群聊": CHAT_TYPE_GROUP,
    }
    value = aliases.get(raw, raw)
    return value if value in _VALID_CHAT_TYPES else CHAT_TYPE_ANY


def normalize_rule(raw: Any) -> NormalizedRule | None:
    if not isinstance(raw, dict):
        return None
    platforms = frozenset(p.casefold() for p in split_values(raw.get("platforms")))
    user_ids = frozenset(split_values(raw.get("user_ids")))
    group_ids = frozenset(split_values(raw.get("group_ids")))
    name = str(raw.get("name") or "").strip()
    persona_id = str(raw.get("persona_id") or "").strip()
    provider_id = str(raw.get("provider_id") or "").strip()
    model = str(raw.get("model") or "").strip()
    admin_only = bool(raw.get("admin_only", False))
    chat_type = normalize_chat_type(raw.get("chat_type"))
    return NormalizedRule(
        name=name,
        platforms=platforms,
        chat_type=chat_type,
        user_ids=user_ids,
        group_ids=group_ids,
        admin_only=admin_only,
        persona_id=persona_id,
        provider_id=provider_id,
        model=model,
    )


def normalize_rules(raw_rules: Any) -> list[NormalizedRule]:
    if not isinstance(raw_rules, (list, tuple)):
        return []
    result: list[NormalizedRule] = []
    for raw in raw_rules:
        rule = normalize_rule(raw)
        if rule is not None:
            result.append(rule)
    return result


def rule_matches(rule: NormalizedRule, event: RouteEvent) -> bool:
    if rule.platforms:
        current = {
            str(event.platform_id or "").casefold(),
            str(event.platform_name or "").casefold(),
        }
        if not (rule.platforms & current):
            return False

    if rule.chat_type != CHAT_TYPE_ANY and rule.chat_type != event.chat_type:
        return False

    if rule.admin_only and not event.is_admin:
        return False

    if rule.user_ids and str(event.user_id or "") not in rule.user_ids:
        return False

    if rule.group_ids:
        if event.chat_type != CHAT_TYPE_GROUP or str(event.group_id or "") not in rule.group_ids:
            return False

    return True


def match_route(
    rules: list[NormalizedRule], event: RouteEvent
) -> NormalizedRule | None:
    for rule in rules:
        if rule_matches(rule, event):
            return rule
    return None
