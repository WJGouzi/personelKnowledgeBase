import hashlib
from unittest.mock import Mock

import httpx
from test_workflows import model_setup, upload

from kb.models import Setting


def root(client):
    return client.kb_app.state.storage.root


def initialize(client):
    response = client.post("/api/nas/initialize")
    assert response.status_code == 200, response.text


def scan(client):
    response = client.post("/api/nas/scan")
    assert response.status_code == 200, response.text
    return response.json()["entries"]


def test_layout_preserves_existing_files_and_baselines_history(client):
    path = root(client) / "raw/books"
    path.mkdir(parents=True)
    original = path / "old.txt"
    original.write_text("历史资料", encoding="utf-8")
    (root(client) / "wiki").mkdir()
    existing = root(client) / "wiki/index.md"
    existing.write_text("人工知识入口", encoding="utf-8")
    initialize(client)
    initialize(client)
    manager = client.kb_app.state.nas_manager
    manager.scan(automatic=True)
    assert client.get("/api/sources").json() == []
    assert scan(client)[0]["historical"]
    assert original.read_text(encoding="utf-8") == "历史资料"
    assert existing.read_text(encoding="utf-8") == "人工知识入口"
    assert (root(client) / "raw/files").is_dir()
    assert (root(client) / "wiki/concepts").is_dir()


def test_scan_is_read_only_and_requires_explicit_historical_confirmation(client):
    (root(client) / "raw").mkdir()
    path = root(client) / "raw/old.md"
    path.write_text("设备滤网维护：定期检查。", encoding="utf-8")
    initialize(client)
    entry = scan(client)[0]
    result = client.post("/api/nas/confirm", json={"entries": [entry]})
    assert result.status_code == 200, result.text
    assert client.kb_app.state.workflow.run_one()
    assert len(client.get("/api/sources").json()) == 1
    assert scan(client)[0]["status"] == "imported"
    assert client.post("/api/nas/confirm", json={"entries": [entry]}).status_code == 400
    assert len(client.get("/api/sources").json()) == 1


def test_new_raw_file_auto_imports_after_two_matching_observations(client):
    initialize(client)
    path = root(client) / "raw/files/new.txt"
    path.write_text("设备滤网：需要检查。", encoding="utf-8")
    manager = client.kb_app.state.nas_manager
    manager.scan(automatic=True)
    assert client.get("/api/sources").json() == []
    manager.scan(automatic=True)
    assert len(client.get("/api/sources").json()) == 1
    client.kb_app.state.workflow.run_one()
    manager.scan(automatic=True)
    assert len(client.get("/api/sources").json()[0]["versions"]) == 1


def test_modified_raw_file_creates_version_without_replacing_old_snapshot(client):
    initialize(client)
    path = root(client) / "raw/files/test.txt"
    path.write_text("旧版滤网维护。", encoding="utf-8")
    manager = client.kb_app.state.nas_manager
    manager.scan(automatic=True)
    manager.scan(automatic=True)
    client.kb_app.state.workflow.run_one()
    source = client.get("/api/sources").json()[0]
    old_file = client.get(f"/api/versions/{source['current_version_id']}/file").content
    path.write_text("新版滤网维护。", encoding="utf-8")
    manager.scan(automatic=True)
    manager.scan(automatic=True)
    assert (
        client.get("/api/sources").json()[0]["current_version_id"] == source["current_version_id"]
    )
    client.kb_app.state.workflow.run_one()
    assert len(client.get("/api/sources").json()[0]["versions"]) == 2
    assert client.get(f"/api/versions/{source['current_version_id']}/file").content == old_file


def test_file_changes_after_scan_are_not_silently_imported(client):
    initialize(client)
    path = root(client) / "raw/new.txt"
    path.write_text("扫描时的文件", encoding="utf-8")
    entry = scan(client)[0]
    path.write_text("扫描后的其他内容", encoding="utf-8")
    response = client.post("/api/nas/confirm", json={"entries": [entry]})
    assert response.status_code == 400
    assert client.get("/api/sources").json() == []


def test_generated_hidden_unsupported_and_symlink_inputs_excluded(client, tmp_path):
    initialize(client)
    (root(client) / "wiki/topics/generated.md").write_text("不应导入", encoding="utf-8")
    (root(client) / "raw/.hidden.md").write_text("不应导入", encoding="utf-8")
    (root(client) / "raw/unsupported.bin").write_bytes(b"binary")
    outside = tmp_path / "outside.md"
    outside.write_text("不应导入", encoding="utf-8")
    (root(client) / "raw/link.md").symlink_to(outside)
    (root(client) / "raw/folder-link").symlink_to(root(client) / "wiki", target_is_directory=True)
    entries = scan(client)
    assert [item["path"] for item in entries] == ["raw/unsupported.bin"]
    assert entries[0]["status"] == "blocked"


def test_missing_file_and_disconnect_never_deactivate_source(client, monkeypatch):
    initialize(client)
    path = root(client) / "raw/file.txt"
    path.write_text("滤网维护", encoding="utf-8")
    entry = scan(client)[0]
    client.post("/api/nas/confirm", json={"entries": [entry]})
    client.kb_app.state.workflow.run_one()
    path.unlink()
    assert scan(client)[0]["status"] == "missing"
    assert client.get("/api/sources").json()[0]["active"]
    before = client.kb_app.state.nas_manager.state()
    monkeypatch.setattr(
        client.kb_app.state.storage,
        "check",
        lambda: (_ for _ in ()).throw(RuntimeError("NAS 未挂载")),
    )
    assert client.post("/api/nas/scan").status_code == 503
    assert client.kb_app.state.nas_manager.state() == before
    assert client.get("/api/sources").json()[0]["active"]


def test_ignored_version_and_paused_automation_do_not_import(client):
    initialize(client)
    path = root(client) / "raw/file.txt"
    path.write_text("滤网维护", encoding="utf-8")
    entry = scan(client)[0]
    assert (
        client.post("/api/nas/confirm", json={"entries": [entry], "ignore": True}).status_code
        == 200
    )
    manager = client.kb_app.state.nas_manager
    manager.scan(automatic=True)
    assert client.get("/api/sources").json() == []
    client.patch("/api/nas/automatic", json={"enabled": False})
    path.write_text("新的滤网维护内容", encoding="utf-8")
    manager.scan(automatic=True)
    manager.scan(automatic=True)
    assert client.get("/api/sources").json() == []


def test_deactivated_source_not_automatically_reactivated_by_raw_change(client):
    initialize(client)
    path = root(client) / "raw/file.txt"
    path.write_text("滤网维护", encoding="utf-8")
    entry = scan(client)[0]
    client.post("/api/nas/confirm", json={"entries": [entry]})
    client.kb_app.state.workflow.run_one()
    source = client.get("/api/sources").json()[0]
    client.patch(f"/api/sources/{source['id']}/state", json={"active": False, "reason": "过期"})
    path.write_text("新的滤网维护", encoding="utf-8")
    manager = client.kb_app.state.nas_manager
    manager.scan(automatic=True)
    manager.scan(automatic=True)
    source = client.get("/api/sources").json()[0]
    assert not source["active"]
    assert len(source["versions"]) == 1


def test_upload_stores_visible_raw_original_without_duplicate_discovery(client):
    initialize(client)
    source = upload(client, "手册.txt", "滤网维护")
    paths = list((root(client) / "raw/files").rglob("手册.txt"))
    assert len(paths) == 1
    assert hashlib.sha256(paths[0].read_bytes()).hexdigest() == source["sha256"]
    manager = client.kb_app.state.nas_manager
    manager.scan(automatic=True)
    manager.scan(automatic=True)
    assert manager.state()["entries"] == {}
    assert len(client.get("/api/sources").json()) == 1
    assert (root(client) / f"wiki/sources/{source['source_id']}.md").exists()


def test_uploaded_raw_original_can_receive_new_version_from_external_edit(client):
    initialize(client)
    source = upload(client, "手册.txt", "原始滤网维护")
    path = next((root(client) / "raw/files").rglob("手册.txt"))
    path.write_text("外部修改后的滤网维护", encoding="utf-8")
    manager = client.kb_app.state.nas_manager
    manager.scan(automatic=True)
    manager.scan(automatic=True)
    client.kb_app.state.workflow.run_one()
    sources = client.get("/api/sources").json()
    assert len(sources) == 1
    assert sources[0]["id"] == source["source_id"]
    assert len(sources[0]["versions"]) == 2


def test_manual_import_cannot_ingest_generated_wiki(client):
    initialize(client)
    assert (
        client.post(
            "/api/sources/register",
            json={"path": "wiki/index.md"},
        ).status_code
        == 400
    )


def test_manual_raw_registration_is_reconciled_without_duplicate_scan_import(client):
    initialize(client)
    path = root(client) / "raw/manual.txt"
    path.write_text("手动登记资料", encoding="utf-8")
    response = client.post("/api/sources/register", json={"path": "raw/manual.txt"})
    assert response.status_code == 201
    client.kb_app.state.workflow.run_one()
    manager = client.kb_app.state.nas_manager
    manager.scan(automatic=True)
    manager.scan(automatic=True)
    assert len(client.get("/api/sources").json()) == 1
    assert len(client.get("/api/sources").json()[0]["versions"]) == 1


def test_reserved_layout_symlink_is_not_followed(client):
    (root(client) / "wiki").symlink_to(root(client), target_is_directory=True)
    assert client.post("/api/nas/initialize").status_code == 400
    assert not (root(client) / "sources").exists()


def test_initialization_adopts_legacy_upload_without_moving_archive(client):
    source = upload(client, "legacy.txt", "旧系统已登记的资料")
    raw = next((root(client) / "raw/files").rglob("legacy.txt"))
    raw.unlink()
    with client.kb_app.state.factory.begin() as session:
        session.delete(session.get(Setting, "nas_managed_paths"))
    before = client.get(f"/api/versions/{source['version_id']}/file").content
    initialize(client)
    assert raw.read_bytes() == before
    assert client.get(f"/api/versions/{source['version_id']}/file").content == before
    client.kb_app.state.nas_manager.scan(automatic=True)
    assert len(client.get("/api/sources").json()) == 1


def test_nas_wiki_disk_edits_are_preserved_with_update_proposals(client):
    source = upload(client, "手册.txt", "滤网维护")
    path = root(client) / f"wiki/sources/{source['source_id']}.md"
    path.write_text("NAS 中的人工修改", encoding="utf-8")
    client.patch(
        f"/api/sources/{source['source_id']}/state",
        json={"active": False, "reason": "过期"},
    )
    assert path.read_text(encoding="utf-8") == "NAS 中的人工修改"
    proposals = list((root(client) / "wiki/reviews").glob("file-*.md"))
    assert proposals
    assert "已下线" in proposals[0].read_text(encoding="utf-8")


def test_disk_edit_during_wiki_file_generation_is_not_overwritten(client, monkeypatch):
    source = upload(client, "手册.txt", "滤网维护")
    path = root(client) / f"wiki/sources/{source['source_id']}.md"
    storage = client.kb_app.state.storage
    original_check = storage.check
    changed = False

    def check():
        nonlocal changed
        result = original_check()
        if not changed and list(path.parent.glob(".*.partial")):
            path.write_text("生成期间的人工修改", encoding="utf-8")
            changed = True
        return result

    monkeypatch.setattr(storage, "check", check)
    client.patch(
        f"/api/sources/{source['source_id']}/state",
        json={"active": False, "reason": "过期"},
    )
    assert changed
    assert path.read_text(encoding="utf-8") == "生成期间的人工修改"


def test_automatic_source_summary_and_multi_source_theme_preserve_manual_page(client):
    initialize(client)
    model_setup(client, "wiki")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={"choices": [{"message": {"content": "# 滤网维护\n定期检查滤网。[1]"}}]},
        )
    )
    first = upload(client, "手册.txt", "设备滤网维护：普通环境定期检查滤网，按情况更换。")
    assert client.kb_app.state.workflow.run_one()  # automatically created topic
    wiki = client.get("/api/wiki").json()[0]
    assert wiki["title"] == "滤网维护"
    assert (root(client) / f"wiki/topics/{wiki['id']}.md").exists()
    assert "../../.knowledgebase/" in (root(client) / f"wiki/topics/{wiki['id']}.md").read_text(
        encoding="utf-8"
    )
    client.patch(
        f"/api/wiki/{wiki['id']}",
        json={
            "content": "人工维护知识：定期检查滤网。[1]",
            "revision": wiki["revision"],
            "publish": True,
        },
    )
    result = client.post("/api/search", json={"query": "滤网", "mode": "keyword"}).json()
    assert result["wiki"][0]["id"] == wiki["id"]
    second = upload(client, "补充.txt", "设备滤网维护：高粉尘环境增加滤网检查频率，按情况清洁。")
    assert client.kb_app.state.workflow.run_one()
    updated = client.get("/api/wiki").json()[0]
    assert updated["content"] == "人工维护知识：定期检查滤网。[1]"
    suggestion = next(item for item in updated["history"] if item["kind"] == "suggestion")
    assert {item["source_id"] for item in suggestion["evidence"]} == {
        first["source_id"],
        second["source_id"],
    }
    assert "模型生成" in (root(client) / f"wiki/sources/{second['source_id']}.md").read_text(
        encoding="utf-8"
    )
    assert list((root(client) / "wiki/reviews").glob(f"{wiki['id']}-*.md"))
    result = client.post("/api/search", json={"query": "滤网", "mode": "keyword"}).json()
    assert result["wiki"] == []  # stale topic cannot guide current answers


def test_probe_leaves_no_fixture_and_confirmation_body_validated(client):
    initialize(client)
    assert client.post("/api/nas/check").json()["writable"]
    assert not list(root(client).glob(".kb-probe-*"))
    assert client.post("/api/nas/confirm", json={"entries": []}).status_code == 422
    assert (
        client.post(
            "/api/nas/confirm",
            json={"entries": [{"path": "../secret", "sha256": "bad"}]},
        ).status_code
        == 422
    )


def test_reconnect_uses_system_mount_and_does_not_launch_duplicate_prompts(client, monkeypatch):
    process = Mock()
    process.poll.return_value = None
    calls = []

    def launch(command, **kwargs):
        calls.append(command)
        return process

    monkeypatch.setattr("kb.app.subprocess.Popen", launch)
    client.kb_app.state.storage.require_smb = True
    assert client.post("/api/nas/reconnect").status_code == 202
    assert client.post("/api/nas/reconnect").status_code == 202
    assert len(calls) == 1
    assert calls[0][0] == "osascript"
    assert calls[0][2].startswith("mount volume")
    assert "wangjun_dataHouse" in calls[0][2]
    process.poll.return_value = 0
