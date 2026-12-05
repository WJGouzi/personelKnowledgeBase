"""Exercise the running application's upload API; remove only this run's own fixtures."""

import argparse
import hashlib
import os
import re
import time
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy import delete, select

from kb.config import NAS_ROOT, Settings
from kb.database import bump_revision, make_database, transaction
from kb.models import Answer, Chunk, Feedback, Job, Review, Setting, Source, Version


def wait_for_job(client, job_id):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        jobs = client.get("/api/jobs").json()
        job = next((row for row in jobs if row["id"] == job_id), None)
        if job and job["status"] == "done":
            return
        if job and job["status"] == "failed":
            raise AssertionError(job["error"])
        time.sleep(0.15)
    raise AssertionError("Task did not finish within 45 seconds")


def main(marker=None, cleanup_only=False):
    settings = Settings()
    engine, factory = make_database(settings.database_url)
    marker = marker or uuid4().hex
    if not re.fullmatch(r"[0-9a-f]{32}", marker):
        raise ValueError("验收标识必须为 32 位十六进制字符串")
    prefix = f"__NAS验收-{marker}"
    owned_sources = set()
    owned_jobs = []
    if cleanup_only:
        with factory() as session:
            owned_sources = {
                source.id
                for source in session.scalars(select(Source))
                if source.title.startswith(prefix)
            }
            versions = set(
                session.scalars(select(Version.id).where(Version.source_id.in_(owned_sources)))
            )
            owned_jobs = list(session.scalars(select(Job.id).where(Job.target_id.in_(versions))))
    automatic_path = NAS_ROOT / "raw/files" / (prefix + "-自动发现.txt")
    with httpx.Client(
        base_url="http://127.0.0.1:8765",
        headers={"X-KB-Token": settings.access_token},
        timeout=30,
        trust_env=False,
    ) as client:
        if client.get("/api/routes").json():
            raise RuntimeError("验收脚本只在无云端模型路由时运行，避免测试资料产生 API 费用")
        client.post("/api/nas/initialize").raise_for_status()

        def upload(name, payload, source_id=None):
            response = client.post(
                "/api/sources/upload",
                files={"file": (name, payload, "text/plain")},
                data={"source_id": source_id} if source_id else {},
            )
            response.raise_for_status()
            result = response.json()
            owned_sources.add(result["source_id"])
            owned_jobs.append(result["job_id"])
            assert result["sha256"] == hashlib.sha256(payload).hexdigest()
            assert result["bytes"] == len(payload)
            wait_for_job(client, result["job_id"])
            with factory() as session:
                version = session.get(Version, result["version_id"])
                path = Path(version.path)
                assert path.is_relative_to(NAS_ROOT / ".knowledgebase" / result["source_id"])
                assert path.read_bytes() == payload
                visible_raw = (
                    NAS_ROOT / "raw/files" / result["source_id"] / result["version_id"] / name
                )
                assert visible_raw.read_bytes() == payload
            source_wiki = NAS_ROOT / "wiki/sources" / (result["source_id"] + ".md")
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not source_wiki.exists():
                time.sleep(0.1)
            assert source_wiki.exists()
            return result

        try:
            if cleanup_only:
                return
            first_payload = f"{marker} 设备滤网维护：普通环境定期检查，按情况更换。\n".encode()
            second_payload = f"{marker} 设备滤网维护：特殊高粉尘环境增加检查频率。\n".encode()
            first = upload(prefix + "-手册.txt", first_payload)
            second = upload(prefix + "-补充.txt", second_payload)
            result = client.post("/api/search", json={"query": marker, "mode": "keyword"})
            result.raise_for_status()
            assert {item["source_id"] for item in result.json()["evidence"]} == owned_sources
            print(
                "PASS: real HTTP upload -> NAS read-back -> PostgreSQL task -> two-source retrieval"
            )
            response = client.patch(
                f"/api/sources/{second['source_id']}/state",
                json={"active": False, "reason": "验收测试：下线"},
            )
            response.raise_for_status()
            result = client.post("/api/search", json={"query": marker, "mode": "keyword"}).json()
            assert {item["source_id"] for item in result["evidence"]} == {first["source_id"]}
            print("PASS: deactivation takes effect without trusting stale index metadata")
            updated = upload(
                prefix + "-手册.txt",
                f"{marker} 设备滤网维护：这是更新版本。\n".encode(),
                first["source_id"],
            )
            with factory() as session:
                old = session.get(Version, first["version_id"])
                assert Path(old.path).read_bytes() == first_payload
                assert old.id != updated["version_id"]
            print("PASS: new version preserves original NAS snapshot")
            with automatic_path.open("xb") as output:
                output.write(f"{marker} 自动发现资料。\n".encode())
                output.flush()
                os.fsync(output.fileno())
            assert automatic_path.read_bytes() == f"{marker} 自动发现资料。\n".encode(), (
                "External raw fixture did not persist; discovery has not been tested"
            )
            client.post("/api/nas/scan").raise_for_status()
            deadline = time.monotonic() + 50
            discovered = None
            while time.monotonic() < deadline:
                discovered = next(
                    (
                        source
                        for source in client.get("/api/sources").json()
                        if source["origin"] == str(automatic_path)
                    ),
                    None,
                )
                if discovered:
                    break
                time.sleep(0.25)
            assert discovered, "Background raw discovery did not import within 50 seconds"
            owned_sources.add(discovered["id"])
            version_id = discovered["versions"][0]["id"]
            task = next(
                job
                for job in client.get("/api/jobs").json()
                if job["target_id"] == version_id and job["kind"] == "ingest"
            )
            owned_jobs.append(task["id"])
            wait_for_job(client, task["id"])
            print("PASS: external raw file -> background stable discovery -> ingestion")
        finally:
            automatic_path.unlink(missing_ok=True)
            for job_id in owned_jobs:
                wait_for_job(client, job_id)
            paths = []
            generated = []
            with transaction(factory) as session:
                for source_id in owned_sources:
                    source = session.get(Source, source_id)
                    if source is None or not source.title.startswith(prefix):
                        raise RuntimeError("Fixture identity changed; refusing cleanup")
                versions = list(
                    session.scalars(select(Version).where(Version.source_id.in_(owned_sources)))
                )
                for version in versions:
                    path = Path(version.path)
                    expected = NAS_ROOT / ".knowledgebase" / version.source_id / version.id
                    if path.parent != expected or not path.name.startswith(prefix):
                        raise RuntimeError("Unexpected snapshot path; refusing cleanup")
                    paths.append(path)
                    raw = NAS_ROOT / "raw/files" / version.source_id / version.id / path.name
                    if raw.exists():
                        if raw.read_bytes() != path.read_bytes():
                            raise RuntimeError("Raw fixture was changed; refusing cleanup")
                        paths.append(raw)
                for answer in session.scalars(select(Answer)):
                    if any(item["source_id"] in owned_sources for item in answer.evidence):
                        session.execute(delete(Feedback).where(Feedback.answer_id == answer.id))
                        session.delete(answer)
                for review in session.scalars(select(Review)):
                    if set(review.source_ids).intersection(owned_sources):
                        generated.append(f"wiki/reviews/{review.id}.md")
                        session.delete(review)
                generated.extend(f"wiki/sources/{source_id}.md" for source_id in owned_sources)
                bindings = session.get(Setting, "wiki_file_bindings")
                if bindings:
                    value = dict(bindings.value)
                    for relative in generated:
                        path = NAS_ROOT / relative
                        if path.exists():
                            if hashlib.sha256(path.read_bytes()).hexdigest() != value.get(relative):
                                raise RuntimeError("Wiki fixture was edited; refusing cleanup")
                            path.unlink()
                        value.pop(relative, None)
                    bindings.value = value
                managed = session.get(Setting, "nas_managed_paths")
                if managed:
                    managed.value = {
                        key: value
                        for key, value in managed.value.items()
                        if not any(f"/{source_id}/" in key for source_id in owned_sources)
                    }
                catalog = session.get(Setting, "nas_catalog")
                if catalog:
                    catalog.value = {
                        **catalog.value,
                        "entries": {
                            key: value
                            for key, value in catalog.value["entries"].items()
                            if value.get("source_id") not in owned_sources
                            and key != str(automatic_path.relative_to(NAS_ROOT))
                        },
                    }
                session.execute(delete(Job).where(Job.id.in_(owned_jobs)))
                session.execute(delete(Chunk).where(Chunk.source_id.in_(owned_sources)))
                session.execute(delete(Version).where(Version.source_id.in_(owned_sources)))
                session.execute(delete(Source).where(Source.id.in_(owned_sources)))
                bump_revision(session)
            for path in paths:
                path.unlink()
                path.parent.rmdir()
            for source_id in owned_sources:
                (NAS_ROOT / ".knowledgebase" / source_id).rmdir()
                raw_source = NAS_ROOT / "raw/files" / source_id
                if raw_source.exists():
                    raw_source.rmdir()
            client.post("/api/nas/wiki-sync").raise_for_status()
            print("PASS: own NAS fixtures and database rows removed; existing data preserved")
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cleanup-run", help="Clean only a known failed run's unique identifier")
    arguments = parser.parse_args()
    main(arguments.cleanup_run, cleanup_only=bool(arguments.cleanup_run))
