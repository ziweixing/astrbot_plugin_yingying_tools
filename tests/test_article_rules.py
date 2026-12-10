import asyncio

import pytest
from aiocqhttp.exceptions import ApiNotAvailable
from astrbot.api.message_components import Json

from astrbot_plugin_yingying_tools import service
from astrbot_plugin_yingying_tools.articles import page_item


ARTICLE = "https://mp.weixin.qq.com/s?__biz=example&mid=100&idx=1&sn=signature"
OTHER = "https://mp.weixin.qq.com/s?__biz=other&mid=100&idx=1"
NEXT = "https://mp.weixin.qq.com/s?__biz=example&mid=101&idx=1"


@pytest.fixture
def metadata(monkeypatch):
    async def read(url):
        publisher = "别的号" if "__biz=other" in url else "青禾读书"
        return page_item(url, f'''<meta property="og:title" content="讲座：唐代诗歌">
            <meta property="og:description" content="介绍三首诗和讲座日期。">
            <script>var nickname = "{publisher}";</script>''')

    monkeypatch.setattr(service, "read_metadata", read)


async def subscribe(chat):
    result = await chat.say(
        "以后这个群里发青禾读书的公众号文章，就转到资料群。",
        {"operation": "create_rule", "rule": {
            "title": "资料群转发", "trigger": {"kind": "article", "source": "这里", "publisher": "青禾读书"},
            "actions": [{"kind": "send", "target": "资料群"}],
        }}, group="888001",
    )
    assert result["status"] == "active"
    return result


def test_received_link_dedup_pause_recall_and_restart(boot, metadata):
    async def run():
        chat = await boot()
        try:
            rule = await subscribe(chat)
            router = chat.runtime.release_profile
            assert not router.allows_proactive("napcat/1008611/group/888001")
            await chat.incoming(OTHER, group="888001")
            assert await chat.tick() is None
            card = Json(data={"meta": {"detail_1": {"qqdocurl": ARTICLE, "desc": "唐代诗歌"}}})
            event = await chat.incoming("", group="888001", parts=[card])
            assert not event.stopped
            sent = await chat.automatic_tick()
            assert sent["state"] == "submitted"
            call = chat.client.calls[-1]
            assert call["group_id"] == 888002
            assert call["message"][0]["data"]["text"] == f"讲座：唐代诗歌\n{ARTICLE}"
            immediate = await chat.say("刚才那条讲什么？", {"operation": "delivery_history"}, group="888002", actor="20002")
            record, = immediate["deliveries"]
            assert record["state"] == "submitted"
            assert record["material"]["summary"] == "介绍三首诗和讲座日期。"
            assert record["material"]["coverage"] == "标题和简介"
            assert record["segments"][0]["text"] == f"讲座：唐代诗歌\n{ARTICLE}"
            await chat.restart()
            await chat.incoming(ARTICLE.replace("signature", "different"), group="888001")
            assert await chat.tick() is None
            await chat.say("只转标题里有‘写作’的。", {"operation": "edit_rule", "ref": rule["id"], "rule": {
                "trigger": {"keyword": "写作"},
            }}, group="888001")
            await chat.incoming(NEXT, group="888001")
            assert await chat.tick() is None
            stopped = await chat.say("资料群那条先停一下。", {"operation": "pause_rule", "ref": "资料群"}, group="888001")
            assert stopped["status"] == "paused"
            await chat.incoming(NEXT, group="888001")
            assert await chat.tick() is None
            chat.now[0] += 86400000
            chat.meta.activated = False
            yesterday = await chat.say("昨天替我往资料群发了什么？", {
                "operation": "delivery_history", "period": "yesterday", "target": "资料群",
            })
            archived, = yesterday["deliveries"]
            assert record["material"] == archived["material"]
            assert record["segments"] == archived["segments"]
            assert record["target"] == "资料群"
        finally:
            await chat.close()

    asyncio.run(run())


def test_unknown_delivery_is_not_repeated(boot, metadata):
    async def run():
        chat = await boot()
        try:
            await subscribe(chat)
            await chat.incoming(ARTICLE, group="888001")
            chat.client.fail_on_call_index[len(chat.client.calls)] = TimeoutError("fixture result unknown")
            assert (await chat.tick())["state"] == "uncertain"
            await chat.restart()
            await chat.incoming(ARTICLE, group="888001")
            assert await chat.tick() is None
            data = await chat.say("刚才替我发的那条呢？", {"operation": "delivery_history"})
            record, = data["deliveries"]
            assert record["state"] == "uncertain"
            assert record["segments"][0]["state"] == "uncertain"
        finally:
            await chat.close()

    asyncio.run(run())


def test_unavailable_transport_retries_same_speech_and_withdrawal_clears_recall(boot, metadata):
    async def run():
        chat = await boot()
        try:
            await subscribe(chat)
            await chat.incoming(ARTICLE, group="888001")
            chat.client.fail_on_call_index[len(chat.client.calls)] = ApiNotAvailable()
            assert (await chat.tick())["state"] == "queued"
            await chat.restart()
            assert await chat.tick() is None
            chat.now[0] += 30000
            assert (await chat.tick())["state"] == "submitted"
            conn = chat.runtime.repository.connection
            delivery, = conn.execute("SELECT * FROM yy_delegation_delivery").fetchall()
            attempts = conn.execute(
                "SELECT state FROM yy_delivery_attempts WHERE speech_id=? ORDER BY attempt_no", (delivery["speech_id"],)
            ).fetchall()
            assert [row[0] for row in attempts] == ["failed", "submitted"]
            await chat.say("刚才替我发的那条呢？", {"operation": "delivery_history"}, answer="讲座：唐代诗歌")
            reply, = conn.execute("SELECT speech_id FROM yy_delegation_replies").fetchall()
            await chat.runtime.evidence.tombstone(
                command_id="withdraw-article", evidence_id=delivery["source_evidence_id"],
                scope="napcat/1008611/group/888001", expected_revision=delivery["source_revision"],
            )
            for speech_id in (delivery["speech_id"], reply["speech_id"]):
                assert conn.execute("SELECT text FROM yy_speech_segments WHERE speech_id=?", (speech_id,)).fetchone()[0] == ""
            assert conn.execute("SELECT material_json FROM yy_delegation_delivery").fetchone()[0] == "{}"
            replay = await chat.say("刚才替我发的那条呢？", {"operation": "delivery_history"})
            assert replay == {"deliveries": []}
        finally:
            await chat.close()

    asyncio.run(run())
