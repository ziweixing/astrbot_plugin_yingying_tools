import asyncio


def test_private_notes_and_normal_chat_through_core(boot):
    async def run():
        chat = await boot()
        try:
            saved = await chat.say("帮我记一下，周五交初稿。", {"operation": "save_note", "text": "周五交初稿"})
            assert saved["status"] == "saved"
            edited = await chat.say("刚才那条改成周四。", {"operation": "edit_note", "ref": "latest", "text": "周四交初稿"})
            assert edited["id"] == saved["id"]
            assert edited["status"] == "updated"
            listed = await chat.say("我记了什么？", {"operation": "list_notes"})
            assert [note["body"] for note in listed["notes"]] == ["周四交初稿"]
            foreign = await chat.say("帮我查一下笔记。", {"operation": "list_notes", "owner": "20001"}, actor="20002")
            assert foreign == {"notes": []}
            removed = await chat.say("把交初稿那条笔记删掉。", {"operation": "delete_note", "ref": "初稿"})
            assert removed["id"] == saved["id"]
            assert chat.tools.delegations.db.execute("SELECT count(*) FROM notes").fetchone()[0] == 0
            chat.meta.activated = False
            await chat.say("出来聊聊吧。")
        finally:
            await chat.close()

    asyncio.run(run())


def test_write_replay_is_idempotent(tmp_path):
    from astrbot_plugin_yingying_tools.service import Delegations

    service = Delegations(tmp_path / "notes.sqlite3", lambda: 1700000000000)
    try:
        request = dict(request_id="first", owner="a", origin="a", operation="save_note", args={"text": "周五交稿"})
        saved = service.command(**request)
        replay = service.command(**request)
        assert replay == {"id": saved["id"], "status": "saved", "replayed": True}
        assert service.db.execute("SELECT count(*) FROM notes").fetchone()[0] == 1
    finally:
        service.close()
