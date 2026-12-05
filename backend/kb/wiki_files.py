import hashlib
import os
import threading
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from sqlalchemy import select

from kb.database import transaction
from kb.models import Chunk, Review, Setting, Source, Version, Wiki


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def label(text):
    return text.replace("\n", " ").replace("[", r"\[").replace("]", r"\]")


class WikiFiles:
    """Materialize database knowledge as linked Markdown without overwriting disk edits."""

    def __init__(self, factory, storage):
        self.factory, self.storage = factory, storage
        self.lock = threading.RLock()

    def write(self, relative, content, bindings):
        if (self.storage.root / relative).is_symlink():
            raise ValueError("Wiki 目标文件是符号链接，拒绝覆盖")
        path = self.storage.resolve(relative)
        expected = bindings.get(relative)
        actual = None
        if path.exists():
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual == digest(content):
                bindings[relative] = actual
                return
            if expected != actual:
                # An existing/unrecognized file is a human asset, never an overwrite target.
                proposal = f"wiki/reviews/file-{digest(relative)[:24]}-{digest(content)[:16]}.md"
                proposed = self.storage.resolve(proposal)
                proposed.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with proposed.open("x", encoding="utf-8") as output:
                        output.write(
                            f"# 文件更新待审核\n\n目标：`{relative}`\n\n"
                            "检测到 NAS 文件存在人工修改或未登记内容，原文件未覆盖。\n\n"
                            "## 系统建议内容\n\n" + content
                        )
                except FileExistsError:
                    pass
                return relative
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.parent / f".{uuid4().hex}.partial"
        try:
            with temporary.open("x", encoding="utf-8") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            self.storage.check()
            if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() != actual:
                return self.write(relative, content, bindings)
            os.replace(temporary, path)
            bindings[relative] = digest(content)
        finally:
            temporary.unlink(missing_ok=True)

    def sync(self):
        with self.lock, self.storage.lock:
            self.storage.initialize_layout()
            with transaction(self.factory) as session:
                row = session.get(Setting, "wiki_file_bindings")
                bindings = dict(row.value) if row else {}
                sources = list(session.scalars(select(Source).order_by(Source.created_at)))
                pages = list(session.scalars(select(Wiki).order_by(Wiki.title)))
                documents = {}
                conflicts = []
                source_links = []
                for source in sources:
                    version = (
                        session.get(Version, source.current_version_id)
                        if source.current_version_id
                        else None
                    )
                    if not version or version.status != "ready":
                        continue
                    status = "有效来源" if source.active else f"已下线：{source.reason}"
                    snapshot = (
                        Path(version.path).relative_to(self.storage.root.resolve()).as_posix()
                    )
                    card = (
                        f"# {source.title}\n\n状态：{status}\n\n来源 ID：`{source.id}`\n\n"
                        f"版本：{version.number}\n\n"
                        f"[原始版本快照](../../{quote(snapshot, safe='/')})\n\n"
                    )
                    summary = session.get(Setting, f"source_wiki:{source.id}")
                    if summary and summary.value.get("version_id") == version.id:
                        card += (
                            "## 来源摘要（模型生成，待核验）\n\n"
                            + summary.value["content"]
                            + "\n\n"
                        )
                        card += "## 摘要证据位置\n\n" + "".join(
                            f"[{number}] v{version.number} · {item['location']}\n\n"
                            for number, item in enumerate(summary.value.get("evidence", []), 1)
                        )
                    else:
                        card += "## 原文摘录（未生成模型摘要）\n\n"
                        for chunk in session.scalars(
                            select(Chunk)
                            .where(Chunk.version_id == version.id)
                            .order_by(Chunk.position)
                            .limit(3)
                        ):
                            card += f"位置：{chunk.location}\n\n{chunk.text}\n\n"
                    linked = [
                        page
                        for page in pages
                        if any(e["source_id"] == source.id for e in page.evidence)
                    ]
                    card += "## 相关主题\n\n" + "".join(
                        f"- [{label(page.title)}](../topics/{page.id}.md)（{page.status}）\n"
                        for page in linked
                    )
                    documents[f"wiki/sources/{source.id}.md"] = card
                    source_links.append(
                        f"- [{label(source.title)}](sources/{source.id}.md)（{status}）\n"
                    )
                topic_links = []
                for page in pages:
                    content = f"# {page.title}\n\n状态：{page.status} · 修订：{page.revision}\n\n{page.content}\n\n## 来源\n\n"
                    for number, evidence in enumerate(page.evidence, 1):
                        cited_version = session.get(Version, evidence["version_id"])
                        version_link = ""
                        if cited_version:
                            cited_path = (
                                Path(cited_version.path)
                                .relative_to(self.storage.root.resolve())
                                .as_posix()
                            )
                            version_link = f" · [原始版本](../../{quote(cited_path, safe='/')})"
                        content += (
                            f"[{number}] [{label(evidence['title'])}](../sources/{evidence['source_id']}.md)"
                            f" · v{evidence['version']} · {evidence['location']}{version_link}\n\n"
                        )
                    documents[f"wiki/topics/{page.id}.md"] = content
                    topic_links.append(
                        f"- [{label(page.title)}](topics/{page.id}.md)（{page.status}）\n"
                    )
                    for position, suggestion in enumerate(page.history):
                        if suggestion.get("kind") == "suggestion":
                            documents[f"wiki/reviews/{page.id}-{position}.md"] = (
                                f"# {page.title}：更新建议\n\n"
                                f"[原主题](../topics/{page.id}.md)\n\n"
                                "待审核，未覆盖人工内容。请在管理页面应用建议。\n\n"
                                + suggestion["content"]
                            )
                for review in session.scalars(select(Review)):
                    documents[f"wiki/reviews/{review.id}.md"] = (
                        f"# 资料比较与关联\n\n状态：{review.status} · 类型：{review.kind}\n\n"
                        + "".join(f"- [来源](../sources/{sid}.md)\n" for sid in review.source_ids)
                        + f"\n{review.content}\n\n审核意见：{review.decision}\n"
                    )
                documents["wiki/index.md"] = (
                    "# 知识总入口\n\n"
                    "原始资料位于 raw；主题草稿和待核验内容不能直接视为有效结论。\n\n"
                    "## 主题知识\n\n"
                    + "".join(topic_links)
                    + "\n## 来源资料\n\n"
                    + "".join(source_links)
                )
                for relative, content in documents.items():
                    conflict = self.write(relative, content, bindings)
                    if conflict:
                        conflicts.append(conflict)
                if row:
                    row.value = bindings
                else:
                    session.add(Setting(name="wiki_file_bindings", value=bindings))
                state = session.get(Setting, "wiki_sync")
                value = {
                    "error": f"{len(conflicts)} 个 NAS Wiki 文件有人工修改，建议已写入 wiki/reviews，原文件未覆盖"
                    if conflicts
                    else "",
                    "files": len(documents),
                    "conflicts": conflicts,
                }
                if state:
                    state.value = value
                else:
                    session.add(Setting(name="wiki_sync", value=value))

    def safe_sync(self):
        try:
            self.sync()
        except (OSError, ValueError, RuntimeError) as error:
            with transaction(self.factory) as session:
                row = session.get(Setting, "wiki_sync")
                if row:
                    row.value = {**row.value, "error": str(error)[:1000]}
                else:
                    session.add(Setting(name="wiki_sync", value={"error": str(error)[:1000]}))
