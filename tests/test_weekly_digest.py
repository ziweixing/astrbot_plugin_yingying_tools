import asyncio
from datetime import datetime

from astrbot_plugin_yingying_core.memory.time_intent import SHANGHAI_TZ
from astrbot_plugin_yingying_tools import service


def moment(day, hour=0):
    return int(datetime(2026, 12, day, hour, tzinfo=SHANGHAI_TZ).timestamp() * 1000)


def test_weekly_create_edit_pause_resume_and_recall(boot):
    async def run():
        chat = await boot()
        chat.now[0] = moment(10, 10)
        try:
            await chat.say("帮我记到收藏里，跨年活动的报名链接。", {
                "operation": "save_note", "text": "跨年活动的报名链接", "bucket": "收藏",
            })
            rule = await chat.say("每周五下午五点，把我这周收藏的东西整理发给我。", {
                "operation": "create_rule", "rule": {"title": "本周收藏", "trigger": {"kind": "weekly", "weekday": 5, "at": "17:00"},
                    "actions": [{"kind": "summarize", "bucket": "收藏"}, {"kind": "send", "target": "我"}]},
            })
            assert rule["next_at"] == moment(11, 17)
            changed = await chat.say("改到周日晚上八点。", {"operation": "edit_rule", "ref": rule["id"], "rule": {
                "trigger": {"weekday": 7, "at": "20:00"},
            }})
            assert changed["next_at"] == moment(13, 20)
            await chat.say("每周收藏汇总先暂停。", {"operation": "pause_rule", "ref": rule["id"]})
            chat.now[0] = moment(13, 19)
            assert await chat.tick() is None
            await chat.say("恢复本周收藏。", {"operation": "resume_rule", "ref": rule["id"]})
            chat.now[0] = moment(13, 20)
            assert (await chat.tick())["state"] == "submitted"
            sent = chat.client.calls[-1]
            assert sent["user_id"] == 20001
            text = sent["message"][0]["data"]["text"]
            assert text == "本周收藏整理（2026-12-13）\n· 跨年活动的报名链接"
            recent = await chat.say("刚才发的那条周报讲什么？", {"operation": "delivery_history"})
            assert recent["deliveries"][0]["segments"][0]["text"] == text
            await chat.restart()
            chat.now[0] = moment(14, 12)
            yesterday = await chat.say("昨天替我发了什么？", {"operation": "delivery_history", "period": "yesterday"})
            assert yesterday == recent
            chat.now[0] = moment(20, 20)
            assert await chat.tick() is None
        finally:
            await chat.close()

    asyncio.run(run())


def test_collected_article_becomes_part_of_weekly_digest(boot, monkeypatch):
    url = "https://mp.weixin.qq.com/s/example400"

    async def metadata(link):
        assert link == url
        return {"title": "讲座资料", "publisher": "青禾读书", "coverage": "标题"}

    monkeypatch.setattr(service, "read_metadata", metadata)

    async def run():
        chat = await boot()
        chat.now[0] = moment(10, 10)
        try:
            assert (await chat.say("本群收到青禾读书的公众号文章都加到收藏。", {
                "operation": "create_rule", "rule": {"title": "讲座收藏",
                    "trigger": {"kind": "article", "source": "这里", "publisher": "青禾读书"},
                    "actions": [{"kind": "save"}]},
            }, group="888001"))["status"] == "active"
            await chat.say("每周五下午五点，把这周收藏整理发我。", {"operation": "create_rule", "rule": {
                "title": "本周收藏", "trigger": {"kind": "weekly", "weekday": 5, "at": "17:00"},
                "actions": [{"kind": "summarize"}, {"kind": "send", "target": "我"}],
            }})
            await chat.incoming(url, group="888001")
            assert await chat.tick() is None
            notes = await chat.say("我这周收藏了什么？", {"operation": "list_notes", "bucket": "收藏", "period": "week"})
            assert len(notes["notes"]) == 1
            chat.now[0] = moment(11, 17)
            assert (await chat.tick())["state"] == "submitted"
            assert chat.client.calls[-1]["message"][0]["data"]["text"].endswith(f"· 讲座资料 {url}")
        finally:
            await chat.close()

    asyncio.run(run())
