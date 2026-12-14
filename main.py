# -*- coding: utf-8 -*-
"""AstrBot 插件：按平台 / 私聊 / 群聊 / 用户分流人格与模型。

规则按顺序匹配，第一条命中的生效；未命中的会话保持 AstrBot 原有配置。
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .router import (
    CHAT_TYPE_GROUP,
    CHAT_TYPE_PRIVATE,
    DEFAULT_RULES,
    RouteEvent,
    match_route,
    normalize_rules,
)

PLUGIN_DIR = Path(__file__).resolve().parent
PERSONA_DIR = PLUGIN_DIR / "personas"

EXTRA_ROUTE_NAME = "_chat_router_route_name"
EXTRA_PERSONA_ID = "_chat_router_persona_id"
EXTRA_PERSONA_PROMPT = "_chat_router_persona_prompt"


def _safe_call(func: Any, *args: Any, default: Any = None) -> Any:
    if not callable(func):
        return default
    try:
        return func(*args)
    except Exception:
        return default


def _safe_persona_filename(persona_id: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(persona_id)).strip(" .")
    return cleaned or "persona"


@register(
    "astrbot_plugin_chat_router",
    "Asatsuki0227",
    "按私聊/群聊/平台/用户分流人格与模型",
    "1.0.0",
)
class ChatRouterPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.context = context
        self.config: Any = config if config is not None else {}
        self._legacy_persona_flag: bool | None = None
        self._load_config()

    def _load_config(self) -> None:
        cfg = self.config if self.config is not None else {}
        self.enabled = bool(_cfg_get(cfg, "enabled", True))
        self.log_routing = bool(_cfg_get(cfg, "log_routing", False))
        self.auto_create_persona = bool(_cfg_get(cfg, "auto_create_persona", True))

        raw_rules = _cfg_get(cfg, "routes", None)
        if raw_rules is None:
            raw_rules = DEFAULT_RULES
        self.routes = normalize_rules(raw_rules)

    async def initialize(self) -> None:
        logger.info(
            f"[chat_router] 已加载：{len(self.routes)} 条分流规则，"
            f"自动创建人格={'开' if self.auto_create_persona else '关'}"
        )
        if not self.enabled or not self.auto_create_persona:
            return
        seen: set[str] = set()
        for rule in self.routes:
            pid = rule.persona_id
            if not pid or pid in seen:
                continue
            seen.add(pid)
            await self._ensure_persona(pid)

    async def terminate(self) -> None:
        logger.info("[chat_router] 卸载")

    # ------------------------------------------------------------------
    # AstrBot 钩子
    # ------------------------------------------------------------------
    @filter.on_waiting_llm_request()
    async def route_on_waiting(self, event: AstrMessageEvent) -> None:
        """在构建 LLM 请求之前分流：设置 provider/model，并切换人格。"""
        if not self.enabled:
            return

        route = match_route(self.routes, self._build_route_event(event))
        if route is None:
            if self.log_routing:
                logger.info(
                    f"[chat_router] 未命中规则 umo={getattr(event, 'unified_msg_origin', '')}"
                )
            return

        event.set_extra(EXTRA_ROUTE_NAME, route.name or "未命名规则")
        applied: list[str] = []

        # 1. 提供商 / 模型分流：AstrBot 4.x 原生读取这两个 event extra
        if route.provider_id:
            if self._provider_available(route.provider_id):
                event.set_extra("selected_provider", route.provider_id)
                applied.append(f"provider={route.provider_id}")
                if route.model:
                    event.set_extra("selected_model", route.model)
                    applied.append(f"model={route.model}")
            else:
                logger.warning(
                    f"[chat_router] 规则「{route.name}」指定的提供商不存在："
                    f"{route.provider_id}，已跳过提供商分流"
                )
        elif route.model:
            event.set_extra("selected_model", route.model)
            applied.append(f"model={route.model}")

        # 2. 人格分流
        if route.persona_id:
            ok = await self._apply_persona(event, route.persona_id)
            if ok:
                applied.append(f"persona={route.persona_id}")

        if self.log_routing:
            logger.info(
                f"[chat_router] 命中「{route.name}」"
                f" umo={getattr(event, 'unified_msg_origin', '')} "
                f"{' '.join(applied) if applied else '(无实际变更)'}"
            )

    @filter.on_llm_request()
    async def verify_persona_applied(
        self, event: AstrMessageEvent, req: Any
    ) -> None:
        """兜底：极端情况下 AstrBot 没把目标人格写进 system prompt 时补上。"""
        prompt = event.get_extra(EXTRA_PERSONA_PROMPT)
        if not prompt:
            return
        current = getattr(req, "system_prompt", "") or ""
        if prompt.strip() in current:
            return

        # 新版 AstrBot 的会话配置在本轮开头已做快照，等待钩子里写入的覆盖
        # 可能要到下一轮才被原生链路读到。这里把本轮已经注入的旧人格提示词
        # 原地替换成目标人格，避免同时存在两个人格指令。
        old_prompt = await self._resolve_applied_persona_prompt(event, req)
        if old_prompt and old_prompt != prompt and old_prompt in current:
            req.system_prompt = current.replace(old_prompt, prompt, 1)
        else:
            header = "# Persona Instructions (Chat Router Override)"
            req.system_prompt = f"{current}\n\n{header}\n\n{prompt}\n"
        if self.log_routing:
            logger.info(
                f"[chat_router] 人格未由原生链路应用，已在 on_llm_request 兜底注入："
                f"{event.get_extra(EXTRA_PERSONA_ID)}"
            )

    async def _resolve_applied_persona_prompt(self, event: Any, req: Any) -> str | None:
        """尽量解析本轮原生链路实际使用的人格提示词，用于兜底替换。"""
        manager = self._persona_manager()
        resolver = getattr(manager, "resolve_selected_persona", None)
        if not callable(resolver):
            return None
        try:
            params = inspect.signature(resolver).parameters
            kwargs: dict[str, Any] = {
                "umo": getattr(event, "unified_msg_origin", ""),
                "platform_name": _safe_call(
                    getattr(event, "get_platform_name", None), default=""
                ),
            }
            if "conversation_persona_id" in params:
                conversation = getattr(req, "conversation", None)
                kwargs["conversation_persona_id"] = getattr(
                    conversation, "persona_id", None
                )
                provider_settings = None
                get_config = getattr(self.context, "get_config", None)
                if callable(get_config):
                    try:
                        provider_settings = get_config(
                            umo=getattr(event, "unified_msg_origin", "")
                        ).get("provider_settings", {})
                    except Exception:
                        provider_settings = None
                kwargs["provider_settings"] = provider_settings
            result = await resolver(**kwargs)
            persona = None
            if isinstance(result, tuple) and len(result) > 1:
                persona = result[1]
            if isinstance(persona, dict):
                return str(persona.get("prompt") or "") or None
            if persona is not None:
                return str(getattr(persona, "system_prompt", "") or "") or None
        except Exception:
            return None
        return None

    # ------------------------------------------------------------------
    # 事件解析
    # ------------------------------------------------------------------
    def _build_route_event(self, event: Any) -> RouteEvent:
        platform_id = str(_safe_call(getattr(event, "get_platform_id", None), default="") or "")
        platform_name = str(_safe_call(getattr(event, "get_platform_name", None), default="") or "")
        user_id = str(_safe_call(getattr(event, "get_sender_id", None), default="") or "")
        group_id = str(_safe_call(getattr(event, "get_group_id", None), default="") or "")

        msg_type_name = ""
        msg_type = _safe_call(getattr(event, "get_message_type", None), default=None)
        if msg_type is not None:
            msg_type_name = str(getattr(msg_type, "name", msg_type)).lower()

        is_private = bool(_safe_call(getattr(event, "is_private_chat", None), default=False))
        if group_id or "group" in msg_type_name:
            chat_type = CHAT_TYPE_GROUP
        elif is_private or "friend" in msg_type_name or "private" in msg_type_name:
            chat_type = CHAT_TYPE_PRIVATE
        else:
            chat_type = msg_type_name or "other"

        is_admin = bool(_safe_call(getattr(event, "is_admin", None), default=False))
        if not is_admin:
            is_admin = str(getattr(event, "role", "") or "").lower() == "admin"

        return RouteEvent(
            platform_id=platform_id,
            platform_name=platform_name,
            chat_type=chat_type,
            user_id=user_id,
            group_id=group_id,
            is_admin=is_admin,
        )

    def _provider_available(self, provider_id: str) -> bool:
        getter = getattr(self.context, "get_provider_by_id", None)
        if callable(getter):
            try:
                if getter(provider_id) is not None:
                    return True
            except Exception:
                pass
        manager = getattr(self.context, "provider_manager", None)
        inst_map = getattr(manager, "inst_map", None)
        if isinstance(inst_map, dict):
            return provider_id in inst_map
        return False

    # ------------------------------------------------------------------
    # 人格管理
    # ------------------------------------------------------------------
    def _persona_manager(self) -> Any:
        return getattr(self.context, "persona_manager", None)

    def _conversation_manager(self) -> Any:
        manager = getattr(self.context, "conversations", None)
        if manager is None:
            manager = getattr(self.context, "conversation_manager", None)
        return manager

    async def _resolve_persona_prompt(self, persona_id: str) -> str | None:
        manager = self._persona_manager()
        if manager is None:
            return None

        getter_v3 = getattr(manager, "get_persona_v3_by_id", None)
        if callable(getter_v3):
            try:
                v3 = getter_v3(persona_id)
                if v3:
                    return str(v3.get("prompt") or "")
            except Exception:
                pass

        getter = getattr(manager, "get_persona", None)
        if callable(getter):
            try:
                persona = await getter(persona_id)
                prompt = getattr(persona, "system_prompt", None)
                if prompt is not None:
                    return str(prompt)
            except Exception:
                pass

        for persona in getattr(manager, "personas", None) or []:
            if getattr(persona, "persona_id", None) == persona_id:
                return str(getattr(persona, "system_prompt", "") or "")
        return None

    def _load_persona_file(self, persona_id: str) -> str | None:
        candidates = []
        if persona_id and not any(ch in persona_id for ch in ("/", "\\", "..")):
            candidates.append(persona_id)
        safe = _safe_persona_filename(persona_id)
        if safe not in candidates:
            candidates.append(safe)

        for name in candidates:
            for suffix in (".md", ".txt"):
                path = (PERSONA_DIR / f"{name}{suffix}").resolve()
                try:
                    path.relative_to(PERSONA_DIR.resolve())
                except ValueError:
                    continue
                if not path.is_file():
                    continue
                try:
                    text = path.read_text(encoding="utf-8-sig").strip()
                except Exception as exc:
                    logger.warning(f"[chat_router] 读取人格文件失败 {path}: {exc}")
                    continue
                if text:
                    return text
        return None

    async def _ensure_persona(self, persona_id: str) -> str | None:
        """返回该人格的提示词；人格不存在时按需从 personas/<id>.md 创建。"""
        prompt = await self._resolve_persona_prompt(persona_id)
        if prompt is not None:
            return prompt

        if not self.auto_create_persona:
            logger.warning(
                f"[chat_router] 人格「{persona_id}」不存在，且 auto_create_persona=false"
            )
            return None

        file_prompt = self._load_persona_file(persona_id)
        if not file_prompt:
            logger.warning(
                f"[chat_router] 人格「{persona_id}」不存在，"
                f"也未找到 personas/{_safe_persona_filename(persona_id)}.md"
            )
            return None

        manager = self._persona_manager()
        if manager is None:
            logger.warning("[chat_router] 无法获取 persona_manager，不能创建人格")
            return None
        creator = getattr(manager, "create_persona", None)
        if not callable(creator):
            logger.warning("[chat_router] 当前 AstrBot 的 persona_manager 不支持 create_persona")
            return None

        try:
            await creator(persona_id=persona_id, system_prompt=file_prompt)
            logger.info(f"[chat_router] 已从 personas/{persona_id}.md 自动创建人格「{persona_id}」")
        except Exception as exc:
            # 并发创建时可能已被另一个请求创建成功
            again = await self._resolve_persona_prompt(persona_id)
            if again is not None:
                return again
            logger.warning(f"[chat_router] 自动创建人格「{persona_id}」失败：{exc}")
            return None
        return file_prompt

    async def _apply_persona(self, event: Any, persona_id: str) -> bool:
        prompt = await self._ensure_persona(persona_id)
        if prompt is None:
            return False

        event.set_extra(EXTRA_PERSONA_ID, persona_id)
        event.set_extra(EXTRA_PERSONA_PROMPT, prompt)

        umo = str(getattr(event, "unified_msg_origin", "") or "")
        if not umo:
            return False
        manager = self._conversation_manager()
        if manager is None:
            logger.warning("[chat_router] 无法获取 conversation_manager，跳过人格切换")
            return False

        try:
            cid = await manager.get_curr_conversation_id(umo)
            if not cid:
                cid = await self._new_conversation(manager, event, umo, persona_id)
            await manager.update_conversation(
                unified_msg_origin=umo,
                conversation_id=cid,
                persona_id=persona_id,
            )
        except Exception as exc:
            logger.warning(
                f"[chat_router] 写入对话人格失败（将由 on_llm_request 兜底）：{exc}"
            )

        # AstrBot 4.25 ~ 4.28：session_service_config.persona_id 优先级高于对话人格，
        # 4.30+ 改为 session overrides，update_conversation 已处理，不再写这个旧键。
        if self._is_legacy_persona_resolution():
            await self._apply_legacy_session_persona(umo, persona_id)
        return True

    async def _new_conversation(
        self, manager: Any, event: Any, umo: str, persona_id: str
    ) -> str:
        platform_id = str(_safe_call(getattr(event, "get_platform_id", None), default="") or "")
        try:
            return await manager.new_conversation(
                umo, platform_id=platform_id, persona_id=persona_id
            )
        except TypeError:
            return await manager.new_conversation(umo, platform_id)

    def _is_legacy_persona_resolution(self) -> bool:
        if self._legacy_persona_flag is not None:
            return self._legacy_persona_flag
        legacy = False
        manager = self._persona_manager()
        resolver = getattr(manager, "resolve_selected_persona", None)
        if callable(resolver):
            try:
                params = inspect.signature(resolver).parameters
                legacy = "conversation_persona_id" in params
            except Exception:
                legacy = False
        self._legacy_persona_flag = legacy
        return legacy

    async def _apply_legacy_session_persona(self, umo: str, persona_id: str) -> None:
        try:
            from astrbot.api import sp
        except Exception:
            return
        getter = getattr(sp, "get_async", None)
        putter = getattr(sp, "put_async", None)
        if not callable(getter) or not callable(putter):
            return
        try:
            current = await getter(
                scope="umo",
                scope_id=umo,
                key="session_service_config",
                default={},
            )
            config = dict(current) if isinstance(current, dict) else {}
            if config.get("persona_id") == persona_id:
                return
            config["persona_id"] = persona_id
            await putter(
                scope="umo",
                scope_id=umo,
                key="session_service_config",
                value=config,
            )
        except Exception as exc:
            logger.warning(f"[chat_router] 写入会话人格覆盖失败：{exc}")


def _cfg_get(config: Any, key: str, default: Any) -> Any:
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            value = getter(key, default)
            return default if value is None else value
        except Exception:
            return default
    return default
