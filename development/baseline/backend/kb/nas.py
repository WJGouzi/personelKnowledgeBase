import hashlib
import io
import os
import shutil
import threading
from datetime import datetime, timezone

from sqlalchemy import select

from kb.database import transaction
from kb.models import Setting, Source, Version
from kb.parsing import SUPPORTED


def walk_error(error):
    raise error


class NASManager:
    """Persist scan observations; only raw inputs can become ingestion candidates."""

    def __init__(self, factory, storage, save_source, limit):
        self.factory, self.storage = factory, storage
        self.save_source, self.limit = save_source, limit
        self.lock = threading.RLock()

    def state(self):
        with self.factory() as session:
            row = session.get(Setting, "nas_catalog")
            return row.value if row else {"initialized": False, "enabled": False, "entries": {}}

    def initialize(self):
        with self.lock:
            self.storage.initialize_layout()
            if not self.state()["initialized"]:
                self.adopt_archives()
                self.scan(baseline=True)
            return self.state()

    def adopt_archives(self):
        """Copy previously uploaded snapshots into raw without moving or replacing originals."""
        with self.storage.lock, transaction(self.factory) as session:
            row = session.get(Setting, "nas_managed_paths")
            managed = dict(row.value) if row else {}
            for source in session.scalars(select(Source)):
                if source.origin != "upload" and source.kind != "url":
                    continue
                category = "webpages" if source.kind == "url" else "files"
                for version in session.scalars(
                    select(Version).where(Version.source_id == source.id)
                ):
                    archived = self.storage.resolve(version.path)
                    relative = f"raw/{category}/{source.id}/{version.id}/{archived.name}"
                    if relative in managed:
                        continue
                    target = self.storage.resolve(relative)
                    if target.exists():
                        # Preserve any pre-existing raw content, even if it differs from the archive.
                        with target.open("rb") as stream:
                            actual = hashlib.file_digest(stream, "sha256").hexdigest()
                        if actual != version.checksum:
                            continue
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        temporary = target.parent / f".{version.id}.partial"
                        try:
                            with archived.open("rb") as stream, temporary.open("xb") as output:
                                shutil.copyfileobj(stream, output)
                                output.flush()
                                os.fsync(output.fileno())
                            with temporary.open("rb") as stream:
                                if (
                                    hashlib.file_digest(stream, "sha256").hexdigest()
                                    != version.checksum
                                ):
                                    raise OSError("历史归档复制读回校验失败")
                            # Hard links are not reliable across all SMB servers; exclusive publish
                            # protects pre-existing raw files while retaining the archive.
                            with temporary.open("rb") as stream, target.open("xb") as output:
                                shutil.copyfileobj(stream, output)
                        finally:
                            temporary.unlink(missing_ok=True)
                    managed[relative] = {"sha256": version.checksum, "source_id": source.id}
            if row:
                row.value = managed
            else:
                session.add(Setting(name="nas_managed_paths", value=managed))

    def configure(self, enabled):
        with self.lock, transaction(self.factory) as session:
            row = session.get(Setting, "nas_catalog")
            if not row:
                raise ValueError("请先初始化 NAS 目录")
            row.value = {**row.value, "enabled": enabled}
            return row.value

    def scan(self, baseline=False, automatic=False):
        with self.lock, self.storage.lock:
            self.storage.check()
            state = self.state()
            if not state["initialized"] and not baseline:
                raise ValueError("请先初始化 NAS 目录")
            entries = {key: dict(value) for key, value in state["entries"].items()}
            with self.factory() as session:
                managed = session.get(Setting, "nas_managed_paths")
                managed_paths = dict(managed.value) if managed else {}
                registered = {}
                for source in session.scalars(select(Source)):
                    version = session.scalar(
                        select(Version)
                        .where(Version.source_id == source.id)
                        .order_by(Version.number.desc())
                        .limit(1)
                    )
                    if version:
                        registered[source.origin] = {
                            "source_id": source.id,
                            "imported_sha256": version.checksum,
                            "historical": False,
                        }
            observed, seen = {}, set()
            raw = self.storage.resolve("raw")
            count = 0
            for directory, folders, files in os.walk(raw, followlinks=False, onerror=walk_error):
                folders[:] = [
                    name
                    for name in folders
                    if not name.startswith(".") and not (raw / directory / name).is_symlink()
                ]
                for name in sorted(files):
                    count += 1
                    if count > 5000:
                        raise ValueError("扫描文件超过 5000 个，请分批整理；本次清单未发布")
                    if os.path.islink(os.path.join(directory, name)) or name.startswith("."):
                        continue
                    path = self.storage.resolve(os.path.join(directory, name))
                    relative = str(path.relative_to(self.storage.root.resolve()))
                    tracked = managed_paths.get(relative)
                    if tracked == "metadata":
                        continue
                    previous = {
                        **registered.get(str(path), {}),
                        **(
                            {"source_id": tracked["source_id"], "historical": False}
                            if isinstance(tracked, dict)
                            else {}
                        ),
                        **entries.get(relative, {}),
                    }
                    stat = path.stat()
                    error = ""
                    checksum = ""
                    if path.suffix.lower() not in SUPPORTED:
                        error = "格式暂不支持"
                    elif stat.st_size > self.limit or not stat.st_size:
                        error = "文件为空或超过上传限制"
                    elif (
                        previous.get("mtime_ns") == stat.st_mtime_ns
                        and previous.get("bytes") == stat.st_size
                        and previous.get("sha256")
                    ):
                        checksum = previous["sha256"]
                    elif (
                        isinstance(tracked, dict)
                        and tracked.get("mtime_ns") == stat.st_mtime_ns
                        and tracked.get("bytes") == stat.st_size
                    ):
                        checksum = tracked["sha256"]
                    else:
                        with path.open("rb") as stream:
                            payload = stream.read(self.limit + 1)
                        if len(payload) > self.limit:
                            error = "文件仍在写入或超过限制"
                        checksum = hashlib.sha256(payload).hexdigest()
                        after = path.stat()
                        if (stat.st_size, stat.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                            error = "文件仍在写入，等待下一次扫描"
                    tracked_checksum = (
                        tracked.get("sha256") if isinstance(tracked, dict) else tracked
                    )
                    if tracked_checksum == checksum and relative not in entries:
                        if isinstance(tracked, dict):
                            managed_paths[relative] = {
                                **tracked,
                                "mtime_ns": stat.st_mtime_ns,
                                "bytes": stat.st_size,
                            }
                        continue
                    seen.add(relative)
                    same = bool(checksum) and previous.get("sha256") == checksum
                    imported = previous.get("imported_sha256") == checksum and bool(checksum)
                    ignored = previous.get("status") == "ignored" and same
                    observed[relative] = {
                        **previous,
                        "path": relative,
                        "bytes": stat.st_size,
                        "sha256": checksum,
                        "mtime_ns": stat.st_mtime_ns,
                        "historical": previous.get("historical", baseline),
                        "observations": previous.get("observations", 0) + 1 if same else 1,
                        "status": "blocked"
                        if error
                        else ("imported" if imported else "ignored" if ignored else "pending"),
                        "error": error,
                    }
            self.storage.check()
            for path, old in entries.items():
                if path not in seen:
                    observed[path] = {
                        **old,
                        "status": "missing",
                        "error": "原文件未发现；知识未下线",
                    }
            value = {
                "initialized": True,
                "enabled": state.get("enabled", True) if not baseline else True,
                "entries": observed,
                "last_scan": datetime.now(timezone.utc).isoformat(),
                "error": "",
            }
            with transaction(self.factory) as session:
                managed = session.get(Setting, "nas_managed_paths")
                if managed:
                    managed.value = managed_paths
                row = session.get(Setting, "nas_catalog")
                if row:
                    row.value = value
                else:
                    session.add(Setting(name="nas_catalog", value=value))
            if automatic and value["enabled"]:
                for entry in observed.values():
                    if (
                        entry["status"] == "pending"
                        and not entry["historical"]
                        and entry["observations"] >= 2
                    ):
                        try:
                            self.confirm([{"path": entry["path"], "sha256": entry["sha256"]}])
                        except (OSError, ValueError, RuntimeError) as error:
                            self.error(str(error))
            return self.state()

    def error(self, message):
        with self.lock, transaction(self.factory) as session:
            row = session.get(Setting, "nas_catalog")
            if row:
                row.value = {**row.value, "error": message[:1000]}

    def confirm(self, selected, ignore=False):
        results = []
        with self.lock:
            state = self.state()
            entries = {key: dict(value) for key, value in state["entries"].items()}
            for item in selected:
                entry = entries.get(item["path"])
                if not entry or entry["status"] not in {"pending", "ignored"}:
                    raise ValueError("清单状态已变化，请重新扫描")
                if not item["sha256"] or entry["sha256"] != item["sha256"]:
                    raise ValueError("清单摘要已变化，请重新扫描")
                path = self.storage.resolve(item["path"])
                if not path.is_relative_to(self.storage.root.resolve() / "raw"):
                    raise ValueError("仅允许导入 raw 内资料")
                with path.open("rb") as stream:
                    payload = stream.read(self.limit + 1)
                if (
                    len(payload) > self.limit
                    or hashlib.sha256(payload).hexdigest() != item["sha256"]
                ):
                    raise ValueError("文件内容已变化，请重新扫描后确认")
                if ignore:
                    entry["status"] = "ignored"
                else:
                    with self.factory() as session:
                        source = session.scalar(select(Source).where(Source.origin == str(path)))
                        if not source and entry.get("source_id"):
                            source = session.get(Source, entry["source_id"])
                        if source and not source.active:
                            raise ValueError("该来源已人工下线，不会自动恢复；请先在资料库确认")
                        source_id = source.id if source else entry.get("source_id")
                    result = self.save_source(io.BytesIO(payload), path.name, str(path), source_id)
                    results.append(result)
                    entry.update(
                        status="imported",
                        source_id=result["source_id"],
                        imported_sha256=entry["sha256"],
                        historical=False,
                    )
                # Commit each completed file so a later failure cannot duplicate earlier imports.
                with transaction(self.factory) as session:
                    row = session.get(Setting, "nas_catalog")
                    row.value = {**row.value, "entries": entries}
        return results
