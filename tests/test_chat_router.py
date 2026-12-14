# -*- coding: utf-8 -*-
"""AstrBot 分流插件测试（用 stub 模拟 AstrBot，不需要真实框架）。"""

from __future__ import annotations

import asyncio
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_chat_router import router  # noqa: E402

TEST_USER_ID = "10001"
TEST_GROUP_ID = "20002"
TEST_PERSONA_ID = "private-persona"
TEST_PERSONA_PROMPT = "TEST_PRIVATE_PERSONA_PROMPT"
TEST_ROUTE = {
    "name": "private-route",
    "platforms": "",
    "chat_type": "private",
    "user_ids": TEST_USER_ID,
    "group_ids": "",
    "admin_only": False,
    "persona_id": TEST_PERSONA_ID,
    "provider_id": "",
    "model": "",
}


class _FakeLogger:
    def __init__(self):
        self.records = []

    def _record(self, level, msg):
        self.records.append((level, str(msg)))

    def info(self, msg, *args, **kwargs):
        self._record("info", msg)

    def warning(self, msg, *args, **kwargs):
        self._record("warning", msg)

    def error(self, msg, *args, **kwargs):
        self._record("error", msg)


FAKE_LOGGER = _FakeLogger()


class _FakeSP:
    def __init__(self):
        self.data = {}

    async def get_async(self, scope, scope_id, key, default=None):
        return self.data.get((scope, scope_id, key), default)

    async def put_async(self, scope, scope_id, key, value):
        self.data[(scope, scope_id, key)] = value


FAKE_SP = _FakeSP()


def _install_astrbot_stubs():
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.AstrBotConfig = dict
    api.logger = FAKE_LOGGER
    api.sp = FAKE_SP

    event_mod = types.ModuleType("astrbot.api.event")

    class _Filter:
        @staticmethod
        def on_waiting_llm_request():
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def on_llm_request():
            def deco(fn):
                return fn

            return deco

    class AstrMessageEvent:
        pass

    event_mod.filter = _Filter
    event_mod.AstrMessageEvent = AstrMessageEvent

    star_mod = types.ModuleType("astrbot.api.star")

    class Star:
        def __init__(self, context=None):
            self.context = context

    class Context:
        pass

    def register(*args, **kwargs):
        def deco(cls):
            cls._register_args = args
            cls._register_kwargs = kwargs
            return cls

        return deco

    star_mod.Star = Star
    star_mod.Context = Context
    star_mod.register = register

    astrbot.api = api
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.api.event"] = event_mod
    sys.modules["astrbot.api.star"] = star_mod


class _FakePersona:
    def __init__(self, persona_id, system_prompt):
        self.persona_id = persona_id
        self.system_prompt = system_prompt


class _FakePersonaManager:
    def __init__(self):
        self.personas = []

    def get_persona_v3_by_id(self, persona_id):
        for persona in self.personas:
            if persona.persona_id == persona_id:
                return {"name": persona.persona_id, "prompt": persona.system_prompt}
        return None

    async def get_persona(self, persona_id):
        for persona in self.personas:
            if persona.persona_id == persona_id:
                return persona
        raise ValueError(f"Persona not found: {persona_id}")

    async def create_persona(self, persona_id, system_prompt, **kwargs):
        if self.get_persona_v3_by_id(persona_id) is not None:
            raise ValueError(f"Persona already exists: {persona_id}")
        self.personas.append(_FakePersona(persona_id, system_prompt))

    async def resolve_selected_persona(
        self, *, umo, conversation_persona_id, platform_name, provider_settings=None
    ):
        # 模拟 AstrBot 4.28 的签名，让插件走 legacy session override 分支
        session_cfg = await FAKE_SP.get_async("umo", str(umo), "session_service_config", {})
        persona_id = (session_cfg or {}).get("persona_id") or conversation_persona_id
        return persona_id, self.get_persona_v3_by_id(persona_id), None, False


class _FakeNewPersonaManager(_FakePersonaManager):
    """模拟 AstrBot 4.30+ 的 resolve_selected_persona 签名。"""

    async def resolve_selected_persona(self, *, umo, platform_name):
        return "old-persona", {"prompt": "OLD_PERSONA_PROMPT"}, False


class _FakeConversationManager:
    def __init__(self):
        self.current = {}
        self.conversations = {}
        self.updates = []
        self.created = []

    async def get_curr_conversation_id(self, umo):
        return self.current.get(umo)

    async def new_conversation(self, umo, platform_id=None, **kwargs):
        cid = f"cid-{len(self.created) + 1}"
        self.created.append((umo, platform_id, kwargs))
        self.current[umo] = cid
        self.conversations[cid] = {"persona_id": kwargs.get("persona_id")}
        return cid

    async def get_conversation(self, umo, cid):
        return self.conversations.get(cid)

    async def update_conversation(self, unified_msg_origin, conversation_id=None, **kwargs):
        self.updates.append((unified_msg_origin, conversation_id, kwargs))
        if conversation_id in self.conversations:
            self.conversations[conversation_id].update(kwargs)


class _FakeContext:
    def __init__(self):
        self.persona_manager = _FakePersonaManager()
        self.conversation_manager = _FakeConversationManager()
        self.providers = {"p-private": object()}
        self._sp = FAKE_SP

    def get_provider_by_id(self, provider_id):
        return self.providers.get(provider_id)


class _FakeMessageType:
    def __init__(self, name):
        self.name = name


class _FakeEvent:
    def __init__(
        self,
        *,
        umo=f"test-platform:FriendMessage:{TEST_USER_ID}",
        platform_id="test-platform",
        platform_name="aiocqhttp",
        user_id=TEST_USER_ID,
        group_id="",
        private=True,
        admin=True,
    ):
        self.unified_msg_origin = umo
        self._platform_id = platform_id
        self._platform_name = platform_name
        self._user_id = user_id
        self._group_id = group_id
        self._private = private
        self._admin = admin
        self.role = "admin" if admin else "member"
        self.msg_type = _FakeMessageType("FRIEND_MESSAGE" if private else "GROUP_MESSAGE")
        self._extras = {}

    def get_platform_id(self):
        return self._platform_id

    def get_platform_name(self):
        return self._platform_name

    def get_sender_id(self):
        return self._user_id

    def get_group_id(self):
        return self._group_id

    def get_message_type(self):
        return self.msg_type

    def is_private_chat(self):
        return self._private

    def is_admin(self):
        return self._admin

    def set_extra(self, key, value):
        self._extras[key] = value

    def get_extra(self, key=None, default=None):
        if key is None:
            return self._extras
        return self._extras.get(key, default)


class RouterLogicTests(unittest.TestCase):
    def test_default_rules_empty(self):
        rules = router.normalize_rules(router.DEFAULT_RULES)
        self.assertEqual(rules, [])
        event = router.RouteEvent(
            platform_id="test-platform",
            platform_name="aiocqhttp",
            chat_type="private",
            user_id=TEST_USER_ID,
            is_admin=True,
        )
        self.assertIsNone(router.match_route(rules, event))

    def test_platform_and_order(self):
        rules = router.normalize_rules(
            [
                {
                    "name": "group-first",
                    "platforms": "test-platform, other-platform",
                    "chat_type": "group",
                    "group_ids": "123,456",
                    "persona_id": "group-p",
                },
                {
                    "name": "fallback",
                    "platforms": "aiocqhttp",
                    "chat_type": "any",
                    "persona_id": "any-p",
                },
            ]
        )
        event = router.RouteEvent(
            platform_id="other-platform",
            platform_name="aiocqhttp",
            chat_type="group",
            user_id="1",
            group_id="456",
        )
        self.assertEqual(router.match_route(rules, event).name, "group-first")

        event2 = router.RouteEvent(
            platform_id="unknown",
            platform_name="aiocqhttp",
            chat_type="private",
            user_id="1",
        )
        self.assertEqual(router.match_route(rules, event2).name, "fallback")

    def test_group_ids_never_match_private(self):
        rules = router.normalize_rules(
            [{"name": "g", "chat_type": "any", "group_ids": "123", "persona_id": "x"}]
        )
        event = router.RouteEvent(chat_type="private", group_id="123")
        self.assertIsNone(router.match_route(rules, event))

    def test_admin_only(self):
        rules = router.normalize_rules(
            [{"name": "a", "chat_type": "private", "admin_only": True, "persona_id": "x"}]
        )
        self.assertIsNone(
            router.match_route(rules, router.RouteEvent(chat_type="private", is_admin=False))
        )
        self.assertIsNotNone(
            router.match_route(rules, router.RouteEvent(chat_type="private", is_admin=True))
        )

    def test_split_values(self):
        self.assertEqual(router.split_values("1, 2，3 4；5"), ["1", "2", "3", "4", "5"])
        self.assertEqual(router.split_values(["1,2", 3, "", None]), ["1", "2", "3"])

    def test_schema_and_repo_metadata(self):
        schema = json.loads((PLUGIN_DIR / "_conf_schema.json").read_text(encoding="utf-8"))
        self.assertIn("routes", schema)
        self.assertEqual(schema["routes"]["type"], "template_list")
        self.assertEqual(schema["routes"]["default"], [])
        self.assertTrue(schema["enabled"]["default"])

        persona_files = [
            p for p in (PLUGIN_DIR / "personas").glob("*") if p.suffix in (".md", ".txt")
        ]
        self.assertEqual([p.name for p in persona_files], ["README.md"])

        metadata = (PLUGIN_DIR / "metadata.yaml").read_text(encoding="utf-8")
        self.assertIn("name: astrbot_plugin_chat_router", metadata)
        self.assertIn("author: Asatsuki0227", metadata)


class PluginHookTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        _install_astrbot_stubs()
        import importlib

        cls.main = importlib.import_module("astrbot_plugin_chat_router.main")

    def tearDown(self):
        FAKE_SP.data.clear()
        FAKE_LOGGER.records.clear()

    async def _make_plugin(self, routes=None, **overrides):
        config = {
            "enabled": True,
            "routes": routes if routes is not None else [TEST_ROUTE],
            "auto_create_persona": True,
            "log_routing": False,
        }
        config.update(overrides)
        plugin = self.main.ChatRouterPlugin(_FakeContext(), config)
        plugin._load_persona_file = lambda persona_id: TEST_PERSONA_PROMPT
        return plugin

    async def test_private_route_creates_persona_and_routes(self):
        plugin = await self._make_plugin()
        await plugin.initialize()
        self.assertIsNotNone(
            plugin.context.persona_manager.get_persona_v3_by_id(TEST_PERSONA_ID)
        )

        event = _FakeEvent()
        await plugin.route_on_waiting(event)
        self.assertEqual(event.get_extra(self.main.EXTRA_PERSONA_ID), TEST_PERSONA_ID)
        self.assertIn(TEST_PERSONA_PROMPT, event.get_extra(self.main.EXTRA_PERSONA_PROMPT))
        conv = plugin.context.conversation_manager
        self.assertEqual(len(conv.updates), 1)
        self.assertEqual(conv.updates[0][2]["persona_id"], TEST_PERSONA_ID)
        session_cfg = FAKE_SP.data[("umo", event.unified_msg_origin, "session_service_config")]
        self.assertEqual(session_cfg["persona_id"], TEST_PERSONA_ID)

    async def test_group_and_other_private_untouched(self):
        plugin = await self._make_plugin()
        await plugin.initialize()
        for event in (
            _FakeEvent(
                umo=f"test-platform:GroupMessage:{TEST_GROUP_ID}",
                user_id=TEST_USER_ID,
                group_id=TEST_GROUP_ID,
                private=False,
            ),
            _FakeEvent(
                umo="test-platform:FriendMessage:999999",
                user_id="999999",
                admin=False,
            ),
        ):
            await plugin.route_on_waiting(event)
            self.assertIsNone(event.get_extra(self.main.EXTRA_PERSONA_ID))
        self.assertEqual(plugin.context.conversation_manager.updates, [])

    async def test_provider_and_model_override(self):
        plugin = await self._make_plugin(
            routes=[
                {
                    "name": "private-model-route",
                    "chat_type": "private",
                    "user_ids": TEST_USER_ID,
                    "persona_id": "",
                    "provider_id": "p-private",
                    "model": "deepseek-v4.1-flash",
                }
            ]
        )
        event = _FakeEvent()
        await plugin.route_on_waiting(event)
        self.assertEqual(event.get_extra("selected_provider"), "p-private")
        self.assertEqual(event.get_extra("selected_model"), "deepseek-v4.1-flash")
        self.assertIsNone(event.get_extra(self.main.EXTRA_PERSONA_ID))

    async def test_unknown_provider_is_skipped(self):
        plugin = await self._make_plugin(
            routes=[
                {
                    "name": "坏 provider",
                    "chat_type": "private",
                    "user_ids": TEST_USER_ID,
                    "provider_id": "not-exist",
                }
            ]
        )
        event = _FakeEvent()
        await plugin.route_on_waiting(event)
        self.assertIsNone(event.get_extra("selected_provider"))
        self.assertTrue(any("提供商不存在" in msg for _, msg in FAKE_LOGGER.records))

    async def test_on_llm_request_fallback_injects_prompt_once(self):
        plugin = await self._make_plugin()
        await plugin.initialize()
        event = _FakeEvent()
        await plugin.route_on_waiting(event)
        prompt = event.get_extra(self.main.EXTRA_PERSONA_PROMPT)

        class _Req:
            system_prompt = "base"

        req = _Req()
        await plugin.verify_persona_applied(event, req)
        self.assertIn(prompt.strip(), req.system_prompt)

        first = req.system_prompt
        await plugin.verify_persona_applied(event, req)
        self.assertEqual(req.system_prompt, first)

    async def test_disabled_does_nothing(self):
        plugin = await self._make_plugin(enabled=False)
        event = _FakeEvent()
        await plugin.route_on_waiting(event)
        self.assertIsNone(event.get_extra(self.main.EXTRA_PERSONA_ID))

    async def test_on_llm_request_replaces_old_persona_for_new_api(self):
        plugin = await self._make_plugin()
        plugin.context.persona_manager = _FakeNewPersonaManager()
        await plugin.initialize()
        event = _FakeEvent()
        await plugin.route_on_waiting(event)
        target_prompt = event.get_extra(self.main.EXTRA_PERSONA_PROMPT)

        class _Req:
            system_prompt = "base\n# Persona Instructions\n\nOLD_PERSONA_PROMPT\n"

        req = _Req()
        await plugin.verify_persona_applied(event, req)
        self.assertNotIn("OLD_PERSONA_PROMPT", req.system_prompt)
        self.assertIn(target_prompt.strip(), req.system_prompt)


if __name__ == "__main__":
    unittest.main()
