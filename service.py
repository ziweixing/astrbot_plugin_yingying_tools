"""Persistent notes, rule evaluation and handoff of outgoing messages."""

import json
import sqlite3
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .articles import candidates, read_metadata
from .rules import ArticleTrigger, Rule, Send, ToolError, article_matches, next_weekly, week_start


_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, bucket TEXT NOT NULL,
    body TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS notes_owner_time ON notes(owner, created_at);
CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, origin TEXT NOT NULL,
    revision INTEGER NOT NULL, state TEXT NOT NULL, spec TEXT NOT NULL,
    source TEXT, next_at INTEGER, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS rules_source ON rules(source, state);
CREATE INDEX IF NOT EXISTS rules_due ON rules(state, next_at);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, rule_id TEXT NOT NULL REFERENCES rules(id),
    occurrence TEXT NOT NULL, revision INTEGER NOT NULL, material TEXT NOT NULL,
    state TEXT NOT NULL, speech_id TEXT, UNIQUE(rule_id, occurrence)
);
CREATE INDEX IF NOT EXISTS runs_pending ON runs(state);
CREATE TABLE IF NOT EXISTS articles (
    source TEXT NOT NULL, id TEXT NOT NULL, evidence_id TEXT NOT NULL,
    material TEXT NOT NULL, received_at INTEGER NOT NULL,
    PRIMARY KEY(source,id,evidence_id)
);
CREATE INDEX IF NOT EXISTS articles_pending ON articles(received_at);
CREATE TABLE IF NOT EXISTS commands (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, result_id TEXT, status TEXT NOT NULL
);
"""


def _compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _text(value, limit, label):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ToolError(f"请补充有效的{label}。")
    return value.strip()


class Delegations:
    def __init__(self, database: Path, clock, zone=None):
        self.clock = clock
        if zone is None:
            try:
                zone = ZoneInfo("Asia/Shanghai")
            except ZoneInfoNotFoundError:
                zone = timezone(timedelta(hours=8))
        self.zone = zone
        self.db = sqlite3.connect(database)
        try:
            self.db.executescript(_SCHEMA)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _resolve(self, table, owner, reference):
        name = _text(reference, 160, "编号或名称")
        if table == "notes":
            condition = "id=? OR substr(id,1,?)=? OR instr(body,?)>0"
        else:
            condition = (
                "id=? OR substr(id,1,?)=? OR EXISTS ("
                "SELECT 1 FROM json_each(json_array(json_extract(spec,'$.title'), "
                "json_extract(spec,'$.actions[0].label'), json_extract(spec,'$.actions[1].label'))) "
                "WHERE instr(value,?)>0)"
            )
        base = f"SELECT * FROM {table} WHERE owner=?"
        if table == "rules":
            base += " AND state!='cancelled'"
        if name == "latest":
            rows = self.db.execute(base + " ORDER BY created_at DESC,rowid DESC LIMIT 1", (owner,)).fetchall()
        else:
            rows = self.db.execute(
                base + f" AND ({condition}) LIMIT 2", (owner, name, len(name), name, name)
            ).fetchall()
        if len(rows) > 1:
            raise ToolError("有两条以上记录符合，请用编号或更具体的名称。")
        if not rows:
            raise ToolError("没有找到这条记录。")
        return rows[0]

    article_candidates = staticmethod(candidates)

    @staticmethod
    def validate_rule(value):
        return Rule.parse(value)

    def resolve_rule(self, owner, reference):
        return json.loads(self._resolve("rules", owner, reference)["spec"])

    def previous(self, request_id, owner):
        row = self.db.execute(
            "SELECT result_id AS id,status FROM commands WHERE id=? AND owner=?", (request_id, owner)
        ).fetchone()
        return None if row is None else dict(row) | {"replayed": True}

    def _note_list(self, owner, query, bucket, *, start=None, end=None, limit=12):
        return [dict(row) for row in self.db.execute(
            "SELECT id,bucket,body,created_at FROM notes WHERE owner=? "
            "AND (?='' OR instr(body,?)>0) AND (?='' OR bucket=?) "
            "AND created_at>=? AND created_at<? ORDER BY created_at DESC,rowid DESC LIMIT ?",
            (owner, query, query, bucket, bucket, start or 0, end or 2**63 - 1, limit),
        )]

    def command(self, *, request_id, owner, origin, operation, args, rule=None):
        """Apply a trusted, resolved request from the active core once."""
        if operation == "list_notes":
            period = args.get("period")
            now = datetime.fromtimestamp(self.clock() / 1000, self.zone)
            day = now.date()
            if period == "week":
                day -= timedelta(days=day.weekday())
            elif period == "yesterday":
                day -= timedelta(days=1)
            start = None
            end = None
            if period in ("today", "week", "yesterday"):
                start = int(datetime.combine(day, time(), self.zone).timestamp() * 1000)
            if period == "yesterday":
                end = int(datetime.combine(now.date(), time(), self.zone).timestamp() * 1000)
            query = _text(args["query"], 160, "笔记关键词") if args.get("query") else ""
            bucket = _text(args["bucket"], 160, "笔记分类") if args.get("bucket") else ""
            return {"notes": self._note_list(owner, query, bucket, start=start, end=end)}
        if operation == "list_rules":
            rows = self.db.execute(
                "SELECT id,state,revision,spec,next_at FROM rules WHERE owner=? AND state!='cancelled' "
                "ORDER BY created_at DESC,rowid DESC LIMIT 20", (owner,)
            )
            rules = [dict(row) | {"spec": json.loads(row["spec"])} for row in rows]
            return {"rules": rules}
        with self.db:
            old = self.previous(request_id, owner)
            if old:
                return old
            result = self._mutate(owner, origin, operation, args, rule)
            self.db.execute("INSERT INTO commands VALUES (?,?,?,?)", (request_id, owner, result["id"], result["status"]))
            return result

    def _mutate(self, owner, origin, operation, args, rule):
        now = self.clock()
        if operation == "save_note":
            note_id = uuid4().hex[:12]
            body = _text(args.get("text"), 2000, "笔记内容")
            bucket = _text(args.get("bucket") or "笔记", 160, "分类")
            self.db.execute("INSERT INTO notes VALUES (?,?,?,?,?)", (note_id, owner, bucket, body, now))
            return {"id": note_id, "status": "saved", "text": body, "bucket": bucket}
        if operation in {"edit_note", "delete_note"}:
            row = self._resolve("notes", owner, args.get("ref"))
            if operation == "delete_note":
                self.db.execute("DELETE FROM notes WHERE id=?", (row["id"],))
                return {"id": row["id"], "status": "deleted", "text": row["body"]}
            body = _text(args.get("text"), 2000, "笔记内容")
            self.db.execute("UPDATE notes SET body=? WHERE id=?", (body, row["id"]))
            return {"id": row["id"], "status": "updated", "text": body}
        if operation in {"create_rule", "edit_rule"}:
            if not isinstance(rule, Rule):
                raise ToolError("还需要明确委托的触发条件和动作。")
            source = rule.trigger.source if isinstance(rule.trigger, ArticleTrigger) else None
            next_at = None if source else next_weekly(rule.trigger, now, self.zone)
            if operation == "create_rule":
                rule_id = uuid4().hex[:12]
                state = "active"
                self.db.execute(
                    "INSERT INTO rules VALUES (?,?,?,1,?,?,?,?,?)",
                    (rule_id, owner, origin, state, rule.model_dump_json(), source, next_at, now),
                )
            else:
                row = self._resolve("rules", owner, args.get("ref"))
                rule_id, state = row["id"], row["state"]
                self.db.execute(
                    "UPDATE rules SET spec=?,source=?,next_at=?,revision=revision+1 WHERE id=?",
                    (rule.model_dump_json(), source, next_at if state == "active" else None, rule_id),
                )
            return {"id": rule_id, "status": state, "title": rule.title, "next_at": next_at if state == "active" else None}
        if operation in {"pause_rule", "resume_rule", "cancel_rule"}:
            row = self._resolve("rules", owner, args.get("ref"))
            state = {"pause_rule": "paused", "resume_rule": "active", "cancel_rule": "cancelled"}[operation]
            rule = Rule.parse(json.loads(row["spec"]))
            next_at = None
            if state == "active" and not isinstance(rule.trigger, ArticleTrigger):
                next_at = next_weekly(rule.trigger, now, self.zone)
            if state != row["state"]:
                self.db.execute(
                    "UPDATE rules SET state=?,next_at=?,revision=revision+1 WHERE id=?",
                    (state, next_at, row["id"]),
                )
            return {"id": row["id"], "status": state, "title": rule.title}
        raise ToolError("这项委托暂不支持。")

    def observes(self, source):
        return self.db.execute(
            "SELECT 1 FROM rules WHERE source=? AND state='active' LIMIT 1", (source,)
        ).fetchone() is not None

    def _new_run(self, row, occurrence, material):
        self.db.execute(
            "INSERT OR IGNORE INTO runs VALUES (?,?,?,?,?,'pending',NULL)",
            (uuid4().hex, row["id"], occurrence, row["revision"], _compact(material)),
        )

    def observe(self, scope, evidence_id, evidence_revision, items):
        with self.db:
            active = dict(self.db.execute("SELECT id,revision FROM rules WHERE source=? AND state='active'", (scope,)))
            if not active:
                return
            for item in items:
                material = item | {"evidence_id": evidence_id, "evidence_revision": evidence_revision, "rules": active}
                self.db.execute(
                    "INSERT OR IGNORE INTO articles(source,id,evidence_id,material,received_at) VALUES(?,?,?,?,?)",
                    (scope, item["id"], evidence_id, _compact(material), self.clock()),
                )

    async def tick_sources(self, source_is_current):
        row = self.db.execute(
            "SELECT * FROM articles ORDER BY received_at,rowid LIMIT 1"
        ).fetchone()
        if row is None:
            return False
        item = json.loads(row["material"])
        revisions = item.pop("rules")
        live = source_is_current(row["source"], row["evidence_id"], item["evidence_revision"])
        if live and self.observes(row["source"]):
            enriched = await read_metadata(item["url"])
            if enriched:
                item.update(enriched)
            live = source_is_current(row["source"], row["evidence_id"], item["evidence_revision"])
        with self.db:
            if live:
                rows = self.db.execute(
                    "SELECT * FROM rules WHERE source=? AND state='active'", (row["source"],),
                ).fetchall()
                for matching in rows:
                    if revisions.get(matching["id"]) != matching["revision"]:
                        continue
                    rule = Rule.parse(json.loads(matching["spec"]))
                    if article_matches(rule.trigger, item):
                        target = next((step.target for step in rule.actions if isinstance(step, Send)), None)
                        self._new_run(matching, _compact([item["id"], target]), item)
            self.db.execute(
                "DELETE FROM articles WHERE source=? AND id=? AND evidence_id=?",
                (row["source"], row["id"], row["evidence_id"]),
            )
        return True

    def _schedule_due(self):
        now = self.clock()
        with self.db:
            for row in self.db.execute(
                "SELECT * FROM rules WHERE state='active' AND next_at<=? ORDER BY next_at LIMIT 20",
                (now,),
            ).fetchall():
                rule = Rule.parse(json.loads(row["spec"]))
                due = row["next_at"]
                self._new_run(row, f"weekly:{due}", {"due": due})
                self.db.execute(
                    "UPDATE rules SET next_at=? WHERE id=?",
                    (next_weekly(rule.trigger, now, self.zone), row["id"]),
                )

    def current(self, run_id):
        return self.db.execute(
            "SELECT 1 FROM runs n JOIN rules r ON r.id=n.rule_id WHERE n.id=? "
            "AND r.revision=n.revision AND r.state='active'", (run_id,)
        ).fetchone() is not None

    def request_matches(self, run_id, rule_id, revision, owner, origin, target, source):
        row = self.db.execute(
            "SELECT r.* FROM runs n JOIN rules r ON r.id=n.rule_id WHERE n.id=? AND r.id=? "
            "AND r.revision=n.revision AND r.revision=? AND r.state='active'", (run_id, rule_id, revision)
        ).fetchone()
        if row is None or (row["owner"], row["origin"], row["source"]) != (owner, origin, source):
            return False
        rule = Rule.parse(json.loads(row["spec"]))
        return any(isinstance(action, Send) and action.target == target for action in rule.actions)

    def _render_run(self, row, rule, material):
        if isinstance(rule.trigger, ArticleTrigger):
            title = material["title"] or "公众号文章"
            text = f"{title}\n{material['url']}"
            publisher = material["publisher"] or rule.trigger.publisher
            reason = f"命中「{rule.title}」中设置的来源 {publisher}"
            if rule.trigger.keyword:
                reason += f"，标题含「{rule.trigger.keyword}」"
            if rule.actions[0].kind == "save":
                self.db.execute(
                    "INSERT OR IGNORE INTO notes VALUES (?,?,?,?,?)",
                    (row["id"][:12], row["owner"], rule.actions[0].bucket, text, self.clock()),
                )
            return text, material | {"title": title, "publisher": publisher, "reason": reason}
        due = material["due"]
        bucket = rule.actions[0].bucket
        notes = self._note_list(row["owner"], "", bucket, start=week_start(due, self.zone), end=due + 1, limit=21)
        if not notes:
            return "", material
        day = datetime.fromtimestamp(due / 1000, self.zone).strftime("%Y-%m-%d")
        heading = f"本周{bucket}整理（{day}）"
        items = []
        for note in reversed(notes[:20]):
            line = " ".join(note["body"].splitlines())
            items.append("· " + (line if len(line) <= 350 else line[:349] + "…"))
        coverage = "本周记录"
        if len(notes) > 20:
            coverage = "本周最近 20 条记录"
            items.append("本次列出最近 20 条，其余可以在私聊中查询。")
        return "\n".join([heading, *items]), {
            "title": heading, "reason": f"按「{rule.title}」的时间汇总", "coverage": coverage,
        }

    def tick(self, submit, source_is_current):
        """Advance due rules and hand off matching runs to the persistent core outbox."""
        self._schedule_due()
        rows = self.db.execute(
            "SELECT n.id,n.material,n.revision,n.rule_id,r.owner,r.origin,r.spec,r.source "
            "FROM runs n JOIN rules r ON r.id=n.rule_id WHERE n.state='pending' "
            "AND r.state='active' AND r.revision=n.revision ORDER BY n.rowid"
        ).fetchall()
        for row in rows:
            rule = Rule.parse(json.loads(row["spec"]))
            send = next((action for action in rule.actions if isinstance(action, Send)), None)
            material = json.loads(row["material"])
            with self.db:
                if row["source"] and not source_is_current(row["source"], material["evidence_id"], material["evidence_revision"]):
                    self.db.execute("UPDATE runs SET state='cancelled',material='{}' WHERE id=?", (row["id"],))
                    continue
                text, material = self._render_run(row, rule, material)
                speech_id = None
                if send and text:
                    speech_id = submit(
                        run_id=row["id"], rule_id=row["rule_id"], rule_revision=row["revision"],
                        owner=row["owner"], origin=row["origin"], target=send.target, target_label=send.label,
                        source=row["source"], text=text, material=material,
                    )
                if send and text:
                    state = "queued" if speech_id else "cancelled"
                else:
                    state = "completed" if text else "skipped"
                self.db.execute("UPDATE runs SET state=?,speech_id=?,material='{}' WHERE id=?", (state, speech_id, row["id"]))
        with self.db:
            self.db.execute(
                "UPDATE runs SET state='cancelled',material='{}' WHERE state='pending' AND EXISTS "
                "(SELECT 1 FROM rules r WHERE r.id=rule_id AND (r.revision!=runs.revision OR r.state!='active'))"
            )
