"""AstrBot ingress and model replay shared by the tool plugin acceptance tests."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from astrbot_plugin_yingying_core.delegation import PLUGIN, TOOL_NAME, source_current, submit
from astrbot_plugin_yingying_core.tests.conftest import offline_boundary  # noqa: F401
from astrbot_plugin_yingying_tools.main import StarTools, YingyingTools


class Chat:
    serial = 0

    async def say(self, text, call=None, *, actor="20001", group=None, answer="处理好了。"):
        wanted = call is not None
        args = call

        def provider(payload):
            tools = {tool["function"]["name"] for tool in payload.get("tools", ())}
            result_messages = [msg for msg in payload["messages"] if msg["role"] == "tool"]
            if wanted and not result_messages:
                assert TOOL_NAME in tools
                return {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "delegation_call", "type": "function",
                    "function": {"name": TOOL_NAME, "arguments": json.dumps(args, ensure_ascii=False)},
                }]}
            if not wanted:
                assert TOOL_NAME not in tools
            return {"role": "assistant", "content": answer}

        requests = self.scripted_http(self.monkeypatch, provider)
        await self.incoming(text, actor=actor, group=group, directed=True)
        await self.drain(self.runtime)
        receipt = await self.runtime.send_next()
        assert receipt is not None and receipt["state"] == "submitted"
        assert requests
        if wanted:
            return next(json.loads(msg["content"]) for msg in requests[-1]["messages"] if msg["role"] == "tool")
        return None

    async def incoming(self, text, *, actor="20001", group=None, directed=False, identity=None, parts=None):
        self.serial += 1
        event = self.numeric_event(
            self.client, identity or f"incoming_{self.serial}", [], actor=actor,
            group_id=group or "888001", text=text, private=group is None, directed=directed, parts=parts,
        )
        await self.plugin.ingress_event(event)
        return event

    async def tick(self):
        tools = self.tools.delegations
        while await tools.tick_sources(lambda *args: source_current(self.runtime, *args)):
            pass
        tools.tick(
            lambda **args: submit(self.runtime, tools, **args),
            lambda *args: source_current(self.runtime, *args),
        )
        return await self.runtime.send_next()

    async def automatic_tick(self):
        async def wait_for_submission():
            while True:
                row = self.runtime.repository.connection.execute(
                    "SELECT s.state FROM yy_speeches s JOIN yy_delegation_delivery d ON d.speech_id=s.id "
                    "WHERE s.state='submitted' LIMIT 1"
                ).fetchone()
                if row:
                    return dict(row)
                await asyncio.sleep(0.005)

        workers = [asyncio.create_task(self.runtime._background_pump()), asyncio.create_task(self.runtime._interactive_pump())]
        try:
            return await asyncio.wait_for(wait_for_submission(), timeout=3)
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def restart(self):
        await self.plugin.terminate()
        await self.tools.terminate()
        await self.tools.initialize()
        self.tools.delegations.clock = lambda: self.now[0]
        self.runtime, self.plugin = await self.reopen()
        self.runtime.gateway.clock = self.runtime.clock

    async def close(self):
        await self.plugin.terminate()
        await self.tools.terminate()


@pytest.fixture
def boot(monkeypatch, tmp_path):
    core_tests = Path(__file__).resolve().parents[2] / "astrbot_plugin_yingying_core" / "tests"
    monkeypatch.syspath_prepend(str(core_tests))
    from test_06d_group_continuation_and_image_pragmatics import _numeric_onebot_event, _setup_numeric_napcat
    from test_f2_memory_tool import scripted_http
    from test_m3x_qq_native import drain

    async def start():
        chat = Chat()
        chat.monkeypatch = monkeypatch
        chat.numeric_event = _numeric_onebot_event
        chat.scripted_http = scripted_http
        chat.drain = drain
        chat.runtime, chat.plugin, chat.client, chat.now, chat.reopen = await _setup_numeric_napcat(
            tmp_path, monkeypatch, m4_groups=(), unlimited=True, memory=False,
            profile_extra={"max_send_attempts": 100, "max_http_attempts": 100},
        )
        chat.runtime.gateway.clock = chat.runtime.clock
        context = chat.plugin.binding.context
        monkeypatch.setattr(StarTools, "get_data_dir", lambda _: tmp_path)
        chat.tools = YingyingTools(context)
        await chat.tools.initialize()
        chat.tools.delegations.clock = lambda: chat.now[0]
        chat.meta = SimpleNamespace(star_cls=chat.tools, activated=True)
        context.get_registered_star = lambda name: chat.meta if name == PLUGIN else None

        async def groups(*, self_id):
            assert self_id == 1008611
            return [{"group_id": 888001, "group_name": "读书群"}, {"group_id": 888002, "group_name": "资料群"}]

        async def member(*, self_id, group_id, user_id):
            assert self_id == 1008611
            assert group_id in {888001, 888002}
            return {"user_id": user_id}

        chat.client.get_group_list = groups
        chat.client.get_group_member_info = member
        return chat

    return start
