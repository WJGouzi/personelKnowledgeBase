"""Cold backup, integrity verification, and restore into an isolated database."""

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from kb.config import NAS_ROOT, PROJECT_ROOT, Settings
from kb.models import Base
from kb.storage import NASStorage


FORMAT = 2


def database_command(url, program):
    parsed = make_url(url)
    if not parsed.drivername.startswith("postgresql") or not parsed.database:
        raise ValueError("备份与恢复只支持 PostgreSQL 数据库")
    command = [program]
    if parsed.host:
        command += ["--host", parsed.host]
    if parsed.port:
        command += ["--port", str(parsed.port)]
    command += ["--username", parsed.username or "", "--dbname", parsed.database]
    environment = os.environ.copy()
    if parsed.password:
        environment["PGPASSWORD"] = parsed.password
    return command, environment


def dump_database(url, destination, schema=None):
    command, environment = database_command(url, "pg_dump")
    command += ["--format=custom", "--no-owner", "--no-acl", "--file", str(destination)]
    if schema:
        command += ["--schema", schema]
    result = subprocess.run(command, env=environment, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"pg_dump 失败，退出码 {result.returncode}")
    destination.chmod(0o600)


def restore_database(url, archive):
    command, environment = database_command(url, "pg_restore")
    command += ["--no-owner", "--no-acl", "--exit-on-error", str(archive)]
    result = subprocess.run(command, env=environment, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"pg_restore 失败，退出码 {result.returncode}")


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_verified(source, destination):
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"备份输入不是普通文件：{source}")
    before = source.stat()
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest = hashlib.sha256()
    with source.open("rb") as input_file, destination.open("xb") as output_file:
        for block in iter(lambda: input_file.read(1024 * 1024), b""):
            output_file.write(block)
            digest.update(block)
        output_file.flush()
        os.fsync(output_file.fileno())
    destination.chmod(0o600)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError(f"备份期间文件发生变化：{source}")
    if file_digest(destination) != digest.hexdigest():
        raise RuntimeError(f"备份文件读回校验失败：{destination}")
    return {"sha256": digest.hexdigest(), "bytes": before.st_size}


def copy_tree(source, destination, manifest, prefix, links):
    if source.is_symlink() or not source.is_dir():
        raise ValueError(f"备份目录不可用：{source}")
    for directory, folders, files in os.walk(source, followlinks=False):
        base = Path(directory)
        (destination / base.relative_to(source)).mkdir(parents=True, exist_ok=True, mode=0o700)
        linked_folders = [name for name in folders if (base / name).is_symlink()]
        folders[:] = [name for name in folders if name not in linked_folders]
        for name in linked_folders:
            original = base / name
            links[f"{prefix}/{original.relative_to(source).as_posix()}"] = os.readlink(original)
        for name in files:
            original = base / name
            relative = original.relative_to(source)
            if original.is_symlink():
                links[f"{prefix}/{relative.as_posix()}"] = os.readlink(original)
                continue
            target = destination / relative
            manifest[f"{prefix}/{relative.as_posix()}"] = copy_verified(original, target)


def verify_source_tree(source, manifest, prefix, links):
    observed = set()
    observed_links = {}
    for directory, folders, files in os.walk(source, followlinks=False):
        base = Path(directory)
        linked_folders = [name for name in folders if (base / name).is_symlink()]
        folders[:] = [name for name in folders if name not in linked_folders]
        for name in linked_folders:
            path = base / name
            observed_links[f"{prefix}/{path.relative_to(source).as_posix()}"] = os.readlink(path)
        for name in files:
            path = base / name
            relative = f"{prefix}/{path.relative_to(source).as_posix()}"
            if path.is_symlink():
                observed_links[relative] = os.readlink(path)
                continue
            observed.add(relative)
            item = manifest.get(relative)
            if not item or path.stat().st_size != item["bytes"] or file_digest(path) != item["sha256"]:
                raise RuntimeError(f"备份期间来源文件发生变化：{path}")
    if observed != {path for path in manifest if path.startswith(prefix + "/")}:
        raise RuntimeError(f"备份期间来源目录文件清单发生变化：{source}")
    if observed_links != {path: target for path, target in links.items()
                          if path.startswith(prefix + "/")}:
        raise RuntimeError(f"备份期间来源符号链接发生变化：{source}")


def backend_running(port=8766):
    with socket.socket() as connection:
        connection.settimeout(0.5)
        return connection.connect_ex(("127.0.0.1", port)) == 0


def create_backup(output, database_url, nas_root, runtime_dir, env_path,
                  *, require_stopped=True, require_smb=True, schema=None):
    output = Path(output).expanduser().resolve()
    nas_root, runtime_dir, env_path = map(lambda path: Path(path).expanduser().resolve(),
                                          (nas_root, runtime_dir, env_path))
    if require_stopped and backend_running():
        raise RuntimeError("请先停止后端服务再进行冷备份，避免向量与 NAS 文件在复制时变化")
    NASStorage(nas_root, require_smb=require_smb).check()
    if output.exists() or not output.parent.is_dir():
        raise ValueError("备份目标必须是现有目录下尚不存在的新路径")
    if any(output.is_relative_to(path) or path.is_relative_to(output)
           for path in (nas_root, runtime_dir, env_path.parent)):
        raise ValueError("备份目标不能位于数据源内部，也不能包含数据源")
    key = runtime_dir / "master.key"
    if not key.is_file() or not env_path.is_file():
        raise ValueError("缺少加密主密钥或私有配置，无法创建完整备份")
    stage = output.with_name(f".{output.name}.{uuid4().hex}.partial")
    stage.mkdir(mode=0o700)
    files = {}
    links = {}
    try:
        dump = stage / "database.dump"
        dump_database(database_url, dump, schema=schema)
        files["database.dump"] = {"sha256": file_digest(dump), "bytes": dump.stat().st_size}
        files["runtime/master.key"] = copy_verified(key, stage / "runtime/master.key")
        files["config/.env"] = copy_verified(env_path, stage / "config/.env")
        vectors = runtime_dir / "vectors"
        if vectors.exists():
            copy_tree(vectors, stage / "runtime/vectors", files, "runtime/vectors", links)
        copy_tree(nas_root, stage / "nas", files, "nas", links)
        if vectors.exists():
            verify_source_tree(vectors, files, "runtime/vectors", links)
        verify_source_tree(nas_root, files, "nas", links)
        manifest = {"format": FORMAT, "created_at": datetime.now(timezone.utc).isoformat(),
                    "nas_root": str(nas_root),
                    "database": "PostgreSQL custom archive", "files": files,
                    "links": links}
        manifest_path = stage / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest_path.chmod(0o600)
        verify_backup(stage)
        stage.rename(output)
        return {"path": str(output), "files": len(files), "links": len(links),
                "bytes": sum(item["bytes"] for item in files.values())}
    except Exception:
        shutil.rmtree(stage)
        raise


def verify_backup(backup):
    backup = Path(backup).expanduser().resolve()
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format") not in (1, FORMAT) or not isinstance(manifest.get("files"), dict):
        raise ValueError("备份清单格式不受支持")
    links = manifest.get("links", {})
    if not isinstance(links, dict):
        raise ValueError("备份链接清单格式不受支持")
    for relative, target in links.items():
        parts = Path(relative).parts
        if (not isinstance(target, str) or not target or "\x00" in target
            or not isinstance(relative, str) or len(parts) < 2
            or relative != Path(relative).as_posix()
            or not (parts[0] == "nas" or parts[:2] == ("runtime", "vectors"))
            or Path(relative).is_absolute() or ".." in parts
            or relative in manifest["files"]):
            raise ValueError("备份链接清单包含不安全路径")
        if any(Path(other).is_relative_to(Path(relative)) for other in
               (set(links) | set(manifest["files"])) - {relative}):
            raise ValueError("备份链接路径包含其他数据")
    expected = set(manifest["files"])
    actual = set()
    for directory, folders, files in os.walk(backup, followlinks=False):
        base = Path(directory)
        for name in folders:
            if (base / name).is_symlink():
                raise ValueError("备份目录包含符号链接")
        for name in files:
            path = base / name
            if path.is_symlink():
                raise ValueError("备份包含符号链接")
            relative = path.relative_to(backup).as_posix()
            if relative != "manifest.json":
                actual.add(relative)
    if actual != expected:
        raise ValueError("备份文件清单与实际内容不一致")
    for relative, item in manifest["files"].items():
        path = backup / relative
        if path.stat().st_size != item["bytes"] or file_digest(path) != item["sha256"]:
            raise ValueError(f"备份文件校验失败：{relative}")
    result = subprocess.run(["pg_restore", "--list", str(backup / "database.dump")],
                            capture_output=True, check=False)
    if result.returncode:
        raise ValueError("PostgreSQL 备份归档无法读取")
    return {"path": str(backup), "files": len(expected), "links": len(links),
            "bytes": sum(item["bytes"] for item in manifest["files"].values())}


def rewrite_restored_version_paths(engine, target_root, manifest):
    """Verify every restored original and replace old NAS paths atomically."""
    source_root = Path(manifest["nas_root"]) if manifest.get("nas_root") else None

    def original_relative(path):
        if source_root and path.is_relative_to(source_root):
            return path.relative_to(source_root)
        if (len(path.parts) >= 4 and path.parts[1] == "Volumes"
            and re.fullmatch(r"wangjun_dataHouse(?:-\d+)?", path.parts[2])
            and path.parts[3] == "knowledgeBase"):
            return Path(*path.parts[4:])
        return None

    rewritten = 0
    with engine.begin() as connection:
        for version_id, original, checksum in connection.execute(
            text("select id, path, checksum from versions")
        ):
            path = Path(original)
            if path.is_absolute():
                path = original_relative(path)
                if path is None:
                    raise ValueError(f"恢复版本包含无法定位到 NAS 的文件路径：{version_id}")
            if not path.parts or ".." in path.parts:
                raise ValueError(f"恢复版本包含不安全文件路径：{version_id}")
            restored = (target_root / "nas" / path).resolve()
            if not restored.is_relative_to((target_root / "nas").resolve()) or not restored.is_file():
                raise ValueError(f"恢复版本缺少原件：{version_id}")
            if file_digest(restored) != checksum:
                raise ValueError(f"恢复版本原件摘要不匹配：{version_id}")
            connection.execute(text("update versions set path=:path where id=:id"),
                               {"path": path.as_posix(), "id": version_id})
            rewritten += 1
        for source_id, origin in connection.execute(text("select id, origin from sources")):
            path = Path(origin)
            relative = original_relative(path) if path.is_absolute() else None
            if relative is None or ".." in relative.parts or not relative.is_relative_to("raw"):
                continue
            restored = (target_root / "nas" / relative).resolve()
            if restored.is_relative_to((target_root / "nas" / "raw").resolve()):
                connection.execute(text("update sources set origin=:path where id=:id"),
                                   {"path": str(restored), "id": source_id})
    return rewritten


def restore_isolated(backup, target_database_url, target_root, source_database_url):
    verify_backup(backup)
    source, target = make_url(source_database_url), make_url(target_database_url)
    def identity(url):
        return (url.host or "127.0.0.1", url.port or 5432, url.database)
    if identity(source) == identity(target):
        raise ValueError("恢复目标不能是当前业务数据库")
    target_root = Path(target_root).expanduser().resolve()
    if target_root.exists() or not target_root.parent.is_dir():
        raise ValueError("恢复文件目标必须是尚不存在的新目录")
    engine = create_engine(target_database_url, hide_parameters=True)
    try:
        with engine.connect() as connection:
            existing = connection.execute(text(
                "select count(*) from information_schema.tables where table_schema='public' "
                "and table_name = any(:tables)"
            ), {"tables": list(Base.metadata.tables)}).scalar_one()
            if existing:
                raise ValueError("恢复数据库已有知识库表，请使用空数据库")
    finally:
        engine.dispose()
    restore_database(target_database_url, Path(backup) / "database.dump")
    target_root.mkdir(mode=0o700)
    for name in ("nas", "runtime", "config"):
        source_dir = Path(backup) / name
        if source_dir.exists():
            shutil.copytree(source_dir, target_root / name)
    manifest = json.loads((Path(backup) / "manifest.json").read_text(encoding="utf-8"))
    for relative, link_target in manifest.get("links", {}).items():
        restored = target_root / relative
        restored.parent.mkdir(parents=True, exist_ok=True)
        restored.symlink_to(link_target)
    for relative, item in manifest["files"].items():
        if relative == "database.dump":
            continue
        restored = target_root / relative
        if restored.stat().st_size != item["bytes"] or file_digest(restored) != item["sha256"]:
            raise RuntimeError(f"恢复文件读回校验失败：{relative}")
    # Old SMB paths must not point the isolated database back at production.
    rewritten = rewrite_restored_version_paths(engine, target_root, manifest)
    engine.dispose()
    return {"database": target.database, "files": str(target_root),
            "verified_versions": rewritten}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="后端停止、NAS 已挂载时创建完整冷备份")
    create.add_argument("output", type=Path)
    verify = commands.add_parser("verify", help="校验备份文件与 PostgreSQL 归档")
    verify.add_argument("backup", type=Path)
    restore = commands.add_parser("restore-isolated", help="恢复到独立空数据库和新目录")
    restore.add_argument("backup", type=Path)
    restore.add_argument("--target-root", required=True, type=Path)
    args = parser.parse_args()
    settings = Settings()
    if args.command == "create":
        result = create_backup(args.output, settings.database_url, NAS_ROOT,
                               settings.runtime_dir, PROJECT_ROOT / ".env")
    elif args.command == "verify":
        result = verify_backup(args.backup)
    else:
        target_url = os.environ.get("KB_RESTORE_DATABASE_URL")
        if not target_url:
            raise ValueError("请通过 KB_RESTORE_DATABASE_URL 指定独立空数据库")
        result = restore_isolated(args.backup, target_url,
                                  args.target_root, settings.database_url)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
