import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from kb.config import Settings
from kb.models import Base, Source
from scripts.backup import create_backup, restore_database, restore_isolated, verify_backup, verify_source_tree


@pytest.mark.skipif(os.environ.get("KB_TEST_POSTGRES") != "1", reason="Local PostgreSQL opt-in")
def test_cold_backup_verifies_files_and_restores_isolated_schema(tmp_path):
    schema = "kbbackup_" + uuid4().hex
    database_url = Settings().database_url
    engine = create_engine(database_url, execution_options={"schema_translate_map": {None: schema}})
    nas = tmp_path / "nas"
    runtime = tmp_path / "runtime"
    config = tmp_path / "private" / ".env"
    (nas / "raw").mkdir(parents=True)
    (nas / "raw" / "note.txt").write_text("临时恢复验证", encoding="utf-8")
    (nas / "wiki" / "docs").mkdir(parents=True)
    (nas / "wiki" / "docs" / "docs").symlink_to("/Volumes/previous-share/knowledgeBase/wiki/docs")
    (runtime / "vectors").mkdir(parents=True)
    (runtime / "vectors" / "point.bin").write_bytes(b"vectors")
    (runtime / "master.key").write_bytes(b"test-key")
    config.parent.mkdir()
    config.write_text("KB_ACCESS_TOKEN=test-only\n", encoding="utf-8")
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        with factory.begin() as session:
            session.add(Source(title="隔离备份数据"))
        backup = tmp_path / "cold-backup"
        created = create_backup(backup, database_url, nas, runtime, config,
                                require_stopped=False, require_smb=False, schema=schema)
        assert created["files"] >= 4
        assert created["links"] == 1
        assert verify_backup(backup)["files"] == created["files"]
        manifest = json.loads((backup / "manifest.json").read_text())
        assert manifest["links"]["nas/wiki/docs/docs"] == "/Volumes/previous-share/knowledgeBase/wiki/docs"
        verify_source_tree(nas, manifest["files"], "nas", manifest["links"])
        with pytest.raises(ValueError, match="不能是当前业务数据库"):
            restore_isolated(backup, database_url, tmp_path / "forbidden-restore", database_url)
        assert not (tmp_path / "forbidden-restore").exists()
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        restore_database(database_url, backup / "database.dump")
        with factory() as session:
            assert session.scalar(select(Source)).title == "隔离备份数据"
        assert (backup / "nas/raw/note.txt").read_text(encoding="utf-8") == "临时恢复验证"
        (backup / "nas/raw/note.txt").write_text("tampered", encoding="utf-8")
        with pytest.raises(ValueError, match="校验失败"):
            verify_backup(backup)
    finally:
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        engine.dispose()


def test_backup_refuses_live_backend_and_does_not_create_output(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.backup.backend_running", lambda: True)
    output = tmp_path / "must-not-exist"
    with pytest.raises(RuntimeError, match="停止后端"):
        create_backup(output, "postgresql://unused", tmp_path / "nas",
                      tmp_path / "runtime", tmp_path / ".env")
    assert not output.exists()
