import hashlib
import os
import re
import subprocess
import threading
from pathlib import Path
from uuid import UUID, uuid4

from kb.config import NAS_MOUNT, NAS_ROOT, locate_nas_mount


class NASStorage:
    def __init__(self, root=NAS_ROOT, mount=NAS_MOUNT, require_smb=True):
        self.root = Path(root)
        self.mount = Path(mount)
        self.require_smb = require_smb
        self._default_share = self.root == NAS_ROOT and self.mount == NAS_MOUNT
        self.lock = threading.RLock()

    def initialize_layout(self):
        self.check()
        for name in (
            "raw/files",
            "raw/webpages",
            "wiki/sources",
            "wiki/topics",
            "wiki/concepts",
            "wiki/reviews",
            "schema",
            "site",
        ):
            current = self.root
            for part in Path(name).parts:
                current = current / part
                if current.is_symlink():
                    raise ValueError("系统目录包含符号链接，拒绝初始化")
            self.resolve(name).mkdir(parents=True, exist_ok=True)
        rules = self.resolve("schema/knowledgebase-rules.md")
        try:
            with rules.open("x", encoding="utf-8") as output:
                output.write(
                    "# 知识整理规则\n\n"
                    "- raw 是原始资料，禁止模型改写。\n"
                    "- 只扫描 raw；wiki、site、内部快照不是输入资料。\n"
                    "- 结论必须引用来源和版本；冲突并列，不能按上传日期裁决。\n"
                    "- 人工修改不得被自动覆盖；过期来源不参与默认问答。\n"
                )
        except FileExistsError:
            pass
        return self.check()

    def probe(self):
        result = self.check()
        path = self.resolve(f".kb-probe-{uuid4().hex}")
        try:
            with path.open("xb") as output:
                output.write(b"knowledgebase")
                output.flush()
                os.fsync(output.fileno())
            if path.read_bytes() != b"knowledgebase":
                raise OSError("NAS 读回校验失败")
        finally:
            path.unlink(missing_ok=True)
        return {**result, "readable": True, "writable": True}

    def check(self):
        if self.require_smb:
            mounts = subprocess.check_output(["/sbin/mount"], text=True, timeout=5)
            if self._default_share:
                self.mount = locate_nas_mount(mounts)
                self.root = self.mount / "knowledgeBase"
            if not any(f" on {self.mount} (smbfs," in line for line in mounts.splitlines()):
                raise RuntimeError("NAS 未挂载，已阻止文件访问")
        if not self.root.is_dir():
            raise RuntimeError("NAS 知识库目录不存在")
        return {"root": str(self.root), "mounted": True}

    def resolve(self, path):
        self.check()
        requested = Path(path)
        if requested.is_absolute() and self._default_share:
            parts = requested.parts
            if (len(parts) >= 4 and parts[1] == "Volumes"
                and re.fullmatch(r"wangjun_dataHouse(?:-\d+)?", parts[2])
                and parts[3] == "knowledgeBase"):
                requested = Path(*parts[4:])
        candidate = (self.root / requested).resolve()
        if not candidate.is_relative_to(self.root.resolve()):
            raise ValueError("文件地址超出 NAS 知识库目录")
        return candidate

    @staticmethod
    def filename(name):
        if (
            not name
            or name in {".", ".."}
            or len(name.encode()) > 220
            or any(character in name for character in "/\\\x00\r\n")
        ):
            raise ValueError("文件名不安全或过长")
        return name

    def save(self, stream, name, source_id, version_id, limit):
        self.check()
        self.filename(name)
        UUID(source_id)
        UUID(version_id)
        directory = self.resolve(Path(".knowledgebase") / source_id / version_id)
        directory.mkdir(parents=True, exist_ok=False, mode=0o700)
        temporary = directory / f".{uuid4().hex}.partial"
        target = directory / name
        checksum = hashlib.sha256()
        size = 0
        published = False
        try:
            with temporary.open("xb") as output:
                while block := stream.read(64 * 1024):
                    size += len(block)
                    if size > limit:
                        raise ValueError("文件超过上传大小限制")
                    output.write(block)
                    checksum.update(block)
                output.flush()
                os.fsync(output.fileno())
            if size == 0:
                raise ValueError("文件为空")
            self.check()
            if target.exists():
                raise FileExistsError("拒绝覆盖已有文件")
            os.replace(temporary, target)
            published = True
            with target.open("rb") as saved:
                actual = hashlib.file_digest(saved, "sha256").hexdigest()
            if actual != checksum.hexdigest():
                raise OSError("NAS 文件读回校验失败")
            return target, actual, size
        except Exception:
            temporary.unlink(missing_ok=True)
            if published:
                target.unlink(missing_ok=True)
            if not any(directory.iterdir()):
                directory.rmdir()
            raise

    def browse(self, relative=""):
        directory = self.resolve(relative)
        if not directory.is_dir():
            raise ValueError("不是目录")
        entries = []
        for item in sorted(directory.iterdir(), key=lambda entry: (not entry.is_dir(), entry.name)):
            if item.name.startswith("."):
                continue
            try:
                resolved = self.resolve(item)
                entries.append(
                    {
                        "name": item.name,
                        "path": str(resolved.relative_to(self.root.resolve())),
                        "directory": resolved.is_dir(),
                        "bytes": resolved.stat().st_size if resolved.is_file() else None,
                    }
                )
            except (OSError, ValueError):
                continue
            if len(entries) >= 300:
                break
        return entries
