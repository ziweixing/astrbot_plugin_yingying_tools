from contextlib import closing
from pathlib import Path
from shutil import copyfile

from astrbot_plugin_yingying_core.store import Repository


def test_core_070_upgrade_keeps_history_and_checksums(tmp_path):
    migrations = Path(__file__).resolve().parents[2] / "astrbot_plugin_yingying_core" / "migrations"
    previous = tmp_path / "history"
    previous.mkdir()
    for migration in migrations.glob("*.sql"):
        if int(migration.name[:3]) <= 70:
            copyfile(migration, previous / migration.name)
    database = tmp_path / "core.sqlite3"
    with closing(Repository(database)) as repo:
        repo.migrate(now_ms=1000, directory=previous)
        checksums = dict(repo.connection.execute("SELECT version,checksum FROM yy_schema_migrations"))
        assert len(checksums) == 70
        repo.connection.execute("INSERT INTO yy_conversations VALUES('synthetic/bot/private/owner',8)")
    with closing(Repository(database)) as repo:
        repo.migrate(now_ms=2000)
        repo.migrate(now_ms=3000)
        assert dict(repo.connection.execute("SELECT version,checksum FROM yy_schema_migrations WHERE version<=70")) == checksums
        assert repo.connection.execute("SELECT applied_at FROM yy_schema_migrations WHERE version=71").fetchone()[0] == 2000
        assert repo.connection.execute("SELECT revision FROM yy_conversations").fetchone()[0] == 8
        assert repo.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not repo.connection.execute("PRAGMA foreign_key_check").fetchall()
