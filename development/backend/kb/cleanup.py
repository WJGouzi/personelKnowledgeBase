"""Durable, idempotent cleanup for artifacts left by deleted sources."""

import shutil
import threading
from datetime import datetime, timezone

from sqlalchemy import select

from kb.database import transaction
from kb.models import Setting


PREFIX = "source_cleanup:"


class SourceCleanup:
    def __init__(self, factory, storage, index, wiki_files):
        self.factory, self.storage, self.index, self.wiki_files = factory, storage, index, wiki_files
        self.lock = threading.RLock()

    @staticmethod
    def enqueue(session, source_id, vectors, managed_paths, url_source, chunk_ids=()):
        session.add(Setting(name=PREFIX + source_id, value={
            "source_id": source_id,
            "vectors": vectors,
            "all_vector_ids": list(chunk_ids),
            "managed_paths": managed_paths,
            "url_source": url_source,
            "archive": True,
            "wiki_sync": True,
            "attempts": 0,
            "errors": [],
        }))

    def pending(self):
        with self.factory() as session:
            return [
                {"source_id": row.value["source_id"],
                 "attempts": row.value.get("attempts", 0),
                 "errors": row.value.get("errors", []),
                 "updated_at": row.value.get("updated_at")}
                for row in session.scalars(select(Setting).where(Setting.name.like(PREFIX + "%")))
            ]

    def retry(self, source_id=None):
        with self.lock:
            with self.factory() as session:
                rows = list(session.scalars(select(Setting).where(
                    Setting.name == PREFIX + source_id if source_id else Setting.name.like(PREFIX + "%")
                )))
                jobs = [(row.name, dict(row.value)) for row in rows]
            results = []
            for name, value in jobs:
                errors = []
                remaining_vectors = {}
                vectors = value.get("vectors", {})
                if value.get("all_vector_ids"):
                    try:
                        spaces = self.index.spaces()
                        existing = {space[:24] for space in vectors}
                        vectors = {space: value["all_vector_ids"] for space in (*vectors, *(spaces - existing))}
                        value["all_vector_ids"] = []
                    except Exception as error:
                        errors.append(f"向量集合读取失败：{type(error).__name__}")
                for space, ids in vectors.items():
                    try:
                        self.index.delete(space, ids)
                    except Exception as error:
                        remaining_vectors[space] = ids
                        errors.append(f"向量清理失败：{type(error).__name__}")
                value["vectors"] = remaining_vectors
                remaining_paths = []
                for relative in value.get("managed_paths", []):
                    try:
                        with self.storage.lock:
                            path = self.storage.resolve(relative)
                            path.unlink(missing_ok=True)
                            if value.get("url_source"):
                                path.with_name("origin.json").unlink(missing_ok=True)
                            if path.parent.is_dir() and not any(path.parent.iterdir()):
                                path.parent.rmdir()
                    except (OSError, RuntimeError, ValueError) as error:
                        remaining_paths.append(relative)
                        errors.append(f"原件副本清理失败：{type(error).__name__}")
                value["managed_paths"] = remaining_paths
                if value.get("archive"):
                    try:
                        with self.storage.lock:
                            archive = self.storage.resolve(f".knowledgebase/{value['source_id']}")
                            if archive.is_dir():
                                shutil.rmtree(archive)
                        value["archive"] = False
                    except (OSError, RuntimeError, ValueError) as error:
                        errors.append(f"版本快照清理失败：{type(error).__name__}")
                if value.get("wiki_sync"):
                    try:
                        self.wiki_files.sync()
                        value["wiki_sync"] = False
                    except (OSError, RuntimeError, ValueError) as error:
                        errors.append(f"Wiki 文件同步失败：{type(error).__name__}")
                value["attempts"] = value.get("attempts", 0) + 1
                value["errors"] = errors
                value["updated_at"] = datetime.now(timezone.utc).isoformat()
                done = not (value["vectors"] or value.get("all_vector_ids") or value["managed_paths"]
                            or value["archive"] or value["wiki_sync"])
                with transaction(self.factory) as session:
                    row = session.get(Setting, name)
                    if row:
                        if done:
                            session.delete(row)
                        else:
                            row.value = value
                results.append({"source_id": value["source_id"], "pending": not done,
                                "cleanup_errors": errors})
            return results
