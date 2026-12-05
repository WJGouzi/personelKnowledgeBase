import hashlib
import json
import os
import posixpath
import re
import threading
from urllib.parse import quote
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from kb.categories import can_upload_to_category, source_scope
from kb.database import transaction, verify_evidence
from kb.models import Category, Chunk, Review, SectionCard, Setting, Source, Version, Wiki
from kb.wiki_tools import export_manifest


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def label(text):
    return text.replace("\n", " ").replace("[", r"\[").replace("]", r"\]")


CONTENT_BEGIN = "<!-- KB:BEGIN CONTENT -->\n"
CONTENT_END = "\n<!-- KB:END CONTENT -->"


def topic_body(text, generated):
    """Only the body between stable markers may be brought back from disk."""
    if text.count(CONTENT_BEGIN) != 1 or text.count(CONTENT_END) != 1:
        return None
    if generated.count(CONTENT_BEGIN) != 1 or generated.count(CONTENT_END) != 1:
        return None
    before, rest = text.split(CONTENT_BEGIN, 1)
    body, after = rest.split(CONTENT_END, 1)
    expected_before, expected_rest = generated.split(CONTENT_BEGIN, 1)
    _, expected_after = expected_rest.split(CONTENT_END, 1)
    if before != expected_before or after != expected_after:
        return None
    return body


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
                categories = {c.id: c for c in session.scalars(select(Category))}
                owners = {}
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
                    status = ("外部原件已缺失，保留原文快照" if source.remote_missing else
                              "NAS 原件缺失，保留原文快照" if source.nas_missing else
                              "有效来源" if source.active else f"已下线：{source.reason}")
                    category_name = categories[source.category_id].name if source.category_id in categories else "未分类"
                    snapshot = (
                        self.storage.resolve(version.path).relative_to(self.storage.root.resolve()).as_posix()
                    )
                    card = (
                        f"# {source.title}\n\n状态：{status}\n\n来源 ID：`{source.id}`\n\n"
                        f"分类：{category_name} · `{source.category_id}`\n\n"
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
                    sections = list(session.scalars(
                        select(SectionCard).where(SectionCard.version_id == version.id).order_by(SectionCard.position)
                    ))
                    sections = [s for s in sections if verify_evidence(session, s.evidence, source.category_id)]
                    card += "## 章节知识目录（概览不替代章节）\n\n"
                    for section in sections:
                        card += (
                            f"- [{label(section.title)}](../sections/{section.id}.md)"
                            f" · {'章节' if section.boundary == 'heading' else '有界分段'}"
                            f" · {len(section.covered_ids)} 原文片段\n"
                        )
                        section_text = (
                            f"# {section.title}\n\n状态：{status} · 模型生成，待核验\n\n"
                            f"范围：{section.label}\n\n主题：{'、'.join(section.topics)}\n\n"
                            f"[来源目录](../sources/{source.id}.md)\n\n{section.content}\n\n## 原文证据\n\n"
                        )
                        for number, item in enumerate(section.evidence, 1):
                            section_text += f"[{number}] {item['location']}\n\n{item['text']}\n\n"
                        documents[f"wiki/sections/{section.id}.md"] = section_text
                        owners[f"wiki/sections/{section.id}.md"] = source.category_id
                    linked = [
                        page
                        for page in pages
                        if page.status != "archived"
                        and any(e["source_id"] == source.id for e in page.evidence)
                    ]
                    card += "## 相关主题\n\n" + "".join(
                        f"- [{label(page.title)}](../topics/{page.id}.md)（{page.status}）\n"
                        for page in linked
                    )
                    documents[f"wiki/sources/{source.id}.md"] = card
                    owners[f"wiki/sources/{source.id}.md"] = source.category_id
                    source_links.append(
                        f"- [{label(source.title)}](sources/{source.id}.md)（{status}）\n"
                    )
                topic_links = []
                for page in pages:
                    content = (f"# {page.title}\n\n状态：{page.status} · 修订：{page.revision}\n\n"
                               f"{CONTENT_BEGIN}{page.content}{CONTENT_END}\n\n## 来源\n\n")
                    category_name = categories[page.category_id].name if page.category_id in categories else "跨分类汇总"
                    content = f"分类：{category_name}\n\n" + content
                    policy = session.get(Setting, f"wiki_policy:{page.id}")
                    if policy:
                        content += "### 章节知识目录\n\n"
                        for card_id in policy.value.get("card_ids", []):
                            section = session.get(SectionCard, card_id)
                            if section and f"wiki/sections/{card_id}.md" in documents:
                                content += f"- [{label(section.title)}](../sections/{card_id}.md)\n"
                        content += "\n"
                    for number, evidence in enumerate(page.evidence, 1):
                        cited_version = session.get(Version, evidence["version_id"])
                        version_link = ""
                        if cited_version:
                            cited_path = (
                                self.storage.resolve(cited_version.path)
                                .relative_to(self.storage.root.resolve())
                                .as_posix()
                            )
                            version_link = f" · [原始版本](../../{quote(cited_path, safe='/')})"
                        content += (
                            f"[{number}] [{label(evidence['title'])}](../sources/{evidence['source_id']}.md)"
                            f" · v{evidence['version']} · {evidence['location']}{version_link}\n\n"
                        )
                    documents[f"wiki/topics/{page.id}.md"] = content
                    owners[f"wiki/topics/{page.id}.md"] = page.category_id
                    if page.status != "archived":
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
                    ids = {session.get(Source, sid).category_id for sid in review.source_ids if session.get(Source, sid)}
                    if len(ids) == 1:
                        owners[f"wiki/reviews/{review.id}.md"] = next(iter(ids))
                # Classified copies keep links valid; old auto-owned copies become migration notices.
                mirrors = {}
                for relative, category_id in owners.items():
                    parts = relative.split("/")
                    target = f"{parts[0]}/{parts[1]}/{category_id or 'aggregates'}/{parts[2]}"
                    def rebase(match):
                        link = match.group(1)
                        if "://" in link or link.startswith(("#", "/")):
                            return match.group(0)
                        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(relative), link))
                        return "](" + posixpath.relpath(resolved, posixpath.dirname(target)) + ")"
                    mirrors[target] = re.sub(r"\]\(([^)]+)\)", rebase, documents[relative])
                old = session.get(Setting, "classified_wiki_paths")
                for path in (old.value.get("paths", []) if old else []):
                    if path not in mirrors:
                        documents[path] = "# 分类归属已变更\n\n此文件不再属于当前分类，请从知识总入口查看最新归属。\n"
                documents.update(mirrors)
                if old:
                    old.value = {"paths": sorted(mirrors)}
                else:
                    session.add(Setting(name="classified_wiki_paths", value={"paths": sorted(mirrors)}))
                documents["schema/classifications/index.json"] = json.dumps(
                    [{"id": c.id, "name": c.name, "enabled": c.enabled, "revision": c.revision} for c in categories.values()],
                    ensure_ascii=False, indent=2,
                )
                for category in categories.values():
                    if can_upload_to_category(category):
                        for folder in (f"raw/files/{category.id}", f"raw/webpages/{category.id}"):
                            self.storage.resolve(folder).mkdir(parents=True, exist_ok=True)
                    base = f"schema/classifications/{category.id}"
                    documents[f"{base}/category.json"] = json.dumps(
                        {column.name: getattr(category, column.name) for column in category.__table__.columns},
                        ensure_ascii=False, indent=2,
                    )
                    documents[f"{base}/rules.json"] = json.dumps(
                        {"inherits": "../../knowledgebase-rules.md", "category_id": category.id, "revision": category.rule_revision, "rules": category.rules},
                        ensure_ascii=False, indent=2,
                    )
                    documents[f"{base}/sources.json"] = json.dumps(
                        [{**source_scope(session, s), "source_id": s.id, "title": s.title, "origin": s.origin, "active": s.active,
                          "versions": [{"id": v.id, "path": v.path, "sha256": v.checksum} for v in session.scalars(select(Version).where(Version.source_id == s.id))]}
                         for s in sources if s.category_id == category.id],
                        ensure_ascii=False, indent=2,
                    )
                    documents[f"wiki/categories/{category.id}/index.md"] = (
                        f"# {category.name}\n\n{category.description}\n\n"
                        + "".join(f"- [{label(s.title)}](../../sources/{category.id}/{s.id}.md)\n" for s in sources if s.category_id == category.id and f"wiki/sources/{s.id}.md" in documents)
                        + "\n## 主题知识\n\n"
                        + "".join(f"- [{label(p.title)}](../../topics/{category.id}/{p.id}.md)\n" for p in pages if p.category_id == category.id and p.status != "archived")
                    )
                documents["wiki/index.md"] = (
                    "# 知识总入口\n\n"
                    "原始资料位于 raw；主题草稿和待核验内容不能直接视为有效结论。\n\n"
                    "## 主题知识\n\n"
                    + "".join(topic_links)
                    + "\n## 来源资料\n\n"
                    + "".join(source_links)
                    + "\n## 分类入口\n\n"
                    + "".join(f"- [{label(c.name)}](categories/{c.id}/index.md)\n" for c in categories.values())
                )
                documents["wiki/compilation-manifest.json"] = json.dumps(
                    export_manifest(session, pages), ensure_ascii=False, indent=2,
                ) + "\n"
                # External edits to a canonical topic become reviewable drafts.
                # The generated envelope must still match, so source metadata cannot be imported.
                for page in pages:
                    relative = f"wiki/topics/{page.id}.md"
                    expected = bindings.get(relative)
                    if not expected or page.status == "archived":
                        continue
                    path = self.storage.resolve(relative)
                    if not path.is_file() or path.is_symlink():
                        continue
                    payload = path.read_bytes()
                    actual = hashlib.sha256(payload).hexdigest()
                    row_name = f"wiki_file_import:{page.id}"
                    review = session.get(Setting, row_name)
                    if actual == expected:
                        if review and review.value.get("status") != "rejected":
                            session.delete(review)
                        continue
                    try:
                        disk_text = payload.decode("utf-8")
                    except UnicodeDecodeError:
                        disk_text = ""
                    body = topic_body(disk_text, documents[relative]) if len(disk_text) <= 100000 else None
                    if body == page.content:
                        if review and review.value.get("status") != "rejected":
                            session.delete(review)
                        continue
                    if review and review.value.get("disk_sha256") == actual and review.value.get("revision") == page.revision:
                        continue
                    value = {
                        "wiki_id": page.id, "title": page.title, "path": relative,
                        "disk_sha256": actual, "revision": page.revision,
                        "status": "pending" if body is not None else "blocked",
                        "content": body if body is not None else "",
                        "error": "" if body is not None else "只允许修改主题正文标记之间的文本；或应用内修订已变化",
                    }
                    if review:
                        review.value = value
                    else:
                        session.add(Setting(name=row_name, value=value))
                # Remove obsolete files only when they still match the last system write.
                # A manually edited file is no longer managed and is left for its owner.
                for relative, expected in list(bindings.items()):
                    if relative in documents or not relative.startswith("wiki/"):
                        continue
                    path = self.storage.resolve(relative)
                    if path.is_file() and not path.is_symlink():
                        actual = hashlib.sha256(path.read_bytes()).hexdigest()
                        if actual == expected:
                            path.unlink()
                        else:
                            conflicts.append(relative)
                    bindings.pop(relative, None)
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

    def imports(self):
        with self.factory() as session:
            records = [row.value for row in session.scalars(
                select(Setting).where(Setting.name.like("wiki_file_import:%"))
            )]
            if not records:
                return []
            pages = {page.id: page for page in session.scalars(
                select(Wiki).where(Wiki.id.in_({item["wiki_id"] for item in records}), Wiki.status != "archived")
            )}
            results = []
            for item in records:
                page = pages.get(item["wiki_id"])
                if not page:
                    continue
                if item["status"] == "pending":
                    if item["content"] == page.content:
                        continue
                    if item["revision"] != page.revision:
                        item = {**item, "status": "blocked", "error": "主题已更新，请重新扫描文件修改"}
                results.append(item)
            return results

    def decide_import(self, wiki_id, sha256, revision, accept):
        with self.lock, self.storage.lock, transaction(self.factory) as session:
            row = session.get(Setting, f"wiki_file_import:{wiki_id}")
            page = session.get(Wiki, wiki_id)
            if not row or not page:
                raise HTTPException(404, "待审文件修改不存在")
            item = row.value
            if (item["disk_sha256"] != sha256 or item["revision"] != revision
                    or page.revision != revision or page.status == "archived"):
                raise HTTPException(409, "文件或主题修订已变化，请重新扫描")
            path = self.storage.resolve(item["path"])
            if (not path.is_file() or path.is_symlink()
                    or hashlib.sha256(path.read_bytes()).hexdigest() != sha256):
                raise HTTPException(409, "NAS 文件已变化，请重新同步后审核")
            if not accept:
                row.value = {**item, "status": "rejected"}
                return {"wiki_id": wiki_id, "status": "rejected"}
            if item["status"] != "pending":
                raise HTTPException(409, "该文件修改不能导入；请仅修改正文标记之间的文本")
            if item["content"] == page.content:
                raise HTTPException(409, "NAS 正文与主题一致，无需导入")
            page.history = [*page.history, {
                "content": page.content, "evidence": page.evidence,
                "kind": "revision", "revision": page.revision, "title": page.title,
                "nas_import": {"path": item["path"], "content": item["content"]},
            }]
            page.content = item["content"]
            page.status = "draft"
            page.manually_edited = True
            page.revision += 1
            bindings = session.get(Setting, "wiki_file_bindings")
            if bindings:
                bindings.value = {**bindings.value, item["path"]: sha256}
            session.delete(row)
            result = {"wiki_id": wiki_id, "status": "imported", "revision": page.revision}
        self.safe_sync()
        return result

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
