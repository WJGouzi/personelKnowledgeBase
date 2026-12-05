import hashlib
import json
from datetime import datetime
from html import escape
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile
from zoneinfo import ZoneInfo

import mistune
from fastapi import HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import load_only

from kb.database import EvidenceSnapshot, revision
from kb.models import Category, Wiki
from kb.wiki_links import WikiLinkIndex

STATUSES = {"published": "已审核", "compiled": "自动整理", "draft": "草稿", "stale": "待核验"}
STYLES = """
*{box-sizing:border-box}
:root{color-scheme:light dark;--paper:#fbfbf6;--ink:#19251e;--muted:#526157;--line:#d6ded4;--ink-link:#216752}
@media(prefers-color-scheme:dark){:root{--paper:#1a211d;--ink:#e1e9e2;--muted:#b7c6bb;--line:#46554a;--ink-link:#94d9b9}}
html{font:16px/1.72 system-ui,sans-serif;background:var(--paper);color:var(--ink);overflow-wrap:anywhere}
body{margin:0 auto;max-width:860px;padding:1.4rem clamp(1rem,4vw,2.3rem) 4rem}
nav,footer{color:var(--muted);font-size:.9rem}
footer{border-top:1px solid var(--line);margin-top:3rem;padding-top:1rem}
a{color:var(--ink-link);text-underline-offset:.18em}
header{border-bottom:1px solid var(--line);padding-block:.8rem;display:grid;gap:.3rem}
h1,h2,h3,p,pre{margin:0 0 1rem}
h1{font-size:clamp(1.65rem,5vw,2.2rem);line-height:1.18}
h2{font-size:1.2rem}
article,section{margin-block:1.25rem}
ul,ol{padding-inline-start:1.4rem}
article.ticket{border:1px solid var(--line);border-radius:.5rem;padding:1rem}
article.ticket:target{outline:2px solid var(--ink-link);outline-offset:3px}
code{background:color-mix(in srgb,var(--line) 50%,transparent);border-radius:.15em;padding:.04em .25em}
pre{white-space:pre-wrap;font:inherit}
pre code{padding:0;background:none;font-family:ui-monospace,monospace}
blockquote{border-inline-start:.2rem solid var(--line);padding-inline-start:1rem;margin-inline:0;color:var(--muted)}
small,.muted{color:var(--muted)}
table{display:block;max-width:100%;overflow:auto;border-collapse:collapse}
td,th{border:1px solid var(--line);padding:.35rem .6rem;text-align:start}
"""


class NoteSelection(BaseModel):
    id: str = Field(min_length=1, max_length=36)
    revision: int = Field(ge=1)


class ExportRequest(BaseModel):
    notes: list[NoteSelection] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def no_duplicates(self):
        if len({item.id for item in self.notes}) != len(self.notes):
            raise ValueError("同一篇笔记只能归档一次")
        return self


def safe_name(prefix, value):
    return prefix + hashlib.sha256(value.encode()).hexdigest()[:28]


def status_label(status):
    return STATUSES.get(status, "待核验")


def html_page(title, main, home=None):
    nav = f'<nav><a href="{escape(home)}">归档目录</a></nav>' if home else ""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>{escape(title)} · 知序离线归档</title><style>{STYLES}</style></head>
<body><header>{nav}<strong>知序离线归档</strong></header><main>{main}</main>
<footer>知序 · 本地知识库</footer></body></html>"""


def offline_references(markdown):
    def parse_wiki(inline, match, state):
        state.append_token({"type": "wiki_reference", "raw": match.group("wiki_target")})
        return match.end()

    def parse_citation(inline, match, state):
        state.append_token({"type": "evidence_reference", "raw": match.group("evidence_number")})
        return match.end()

    markdown.inline.register("wiki_reference", r"\[\[(?P<wiki_target>[^\]\n]{1,255})\]\]", parse_wiki, before="link")
    markdown.inline.register("evidence_reference", r"\[(?P<evidence_number>[1-9]\d{0,5})\](?![\[(])",
                             parse_citation, before="link")


class OfflineRenderer(mistune.HTMLRenderer):
    def __init__(self, note_link, citations):
        super().__init__(escape=True)
        self.note_link = note_link
        self.citations = citations

    def wiki_reference(self, value):
        target, _, caption = value.partition("|")
        text = escape(caption.strip() or target.strip())
        href = self.note_link(target.split("#", 1)[0].strip())
        return f'<a href="{escape(href)}">{text}</a>' if href else f"{text}（归档中无此页）"

    def evidence_reference(self, value):
        href = self.citations.get(int(value))
        return f'<a href="{escape(href)}">[{value}]</a>' if href else f"[{value}]"

    def link(self, text, url, title=None):
        if url.startswith(("https://", "http://")) and url != text:
            return f'{text} <small>（{escape(url)}）</small>'
        return text

    def image(self, text, url, title=None):
        return f"（图片说明：{text}）" if text else "（图片引用）"


def evidence_location(snapshot, note, item, sources):
    resolved = snapshot.locate(item)
    if resolved is None:
        return None
    source, version, chunk = resolved
    group = sources.setdefault(version.id, {
        "source_id": source.id, "version_id": version.id, "title": source.title, "version": version.number,
        "sha256": version.checksum, "path": f"evidence/{safe_name('v-', version.id)}.html", "chunks": {},
    })
    anchor = safe_name("c-", chunk.id)
    current = snapshot.verify([item], note.category_id)
    recorded = group["chunks"].setdefault(chunk.id, {
        "anchor": anchor, "location": chunk.location, "text": chunk.text, "current": current,
    })
    recorded["current"] &= current
    return {"path": f'{group["path"]}#{anchor}', "chunk_id": chunk.id, "current": current,
            "label": f"{source.title} · v{version.number} · {chunk.location}"}


def write_bundle(zip_out, notes, index, categories, snapshot, exported_at, corpus_revision):
    paths = {note.id: f"topics/{safe_name('w-', note.id)}.html" for note in notes}
    sources = {}
    manifest_notes = []
    catalog = {}
    for note in notes:
        category = categories.get(note.category_id, "未分类")
        catalog.setdefault(category, []).append(note)
        citations, rows, references = {}, [], []
        for number, item in enumerate(note.evidence, 1):
            located = evidence_location(snapshot, note, item, sources)
            if located is None:
                rows.append(f"<li>[{number}] 原文引用已不可用</li>")
                references.append({"number": number, "chunk_id": item["chunk_id"], "status": "missing"})
                continue
            citations[number] = "../" + located["path"]
            suffix = "" if located["current"] else " · 历史引用"
            rows.append(f'<li><a href="{escape(citations[number])}">[{number}] {escape(located["label"])}</a>{suffix}</li>')
            references.append({"number": number, "status": "current" if located["current"] else "historical", **located})

        def note_link(target):
            other, _ = index.resolve(note, target)
            return paths[other.id].split("/")[-1] if other is not None and other.id in paths else None

        renderer = OfflineRenderer(note_link, citations)
        markdown = mistune.create_markdown(renderer=renderer, plugins=[offline_references, "table", "strikethrough"])
        tags = " · ".join(escape(tag) for tag in (note.tags or []))
        source_section = f'<section><h2>原文引用</h2><ul>{"".join(rows)}</ul></section>' if rows else ""
        content = (f'<h1>{escape(note.title)}</h1><p class="muted">{escape(category)} · 修订 {note.revision}'
                   f' · {status_label(note.status)}{" · " + tags if tags else ""}</p>'
                   f'<article>{markdown(note.content)}</article>{source_section}')
        zip_out.writestr(paths[note.id], html_page(note.title, content, "../index.html"))
        manifest_notes.append({"id": note.id, "title": note.title, "category": category,
                               "revision": note.revision, "status": note.status, "path": paths[note.id],
                               "references": references})

    manifest_sources = []
    for item in sources.values():
        chunks = item["chunks"]
        parts = []
        for chunk in chunks.values():
            current = "归档时有效" if chunk["current"] else "历史引用"
            parts.append(f'<article class="ticket" id="{chunk["anchor"]}"><h2>{escape(chunk["location"])}</h2>'
                         f'<p class="muted">{current}</p><pre>{escape(chunk["text"])}</pre></article>')
        title = f"{item['title']} · v{item['version']}"
        zip_out.writestr(item["path"], html_page(title, f"<h1>{escape(title)}</h1>{''.join(parts)}", "../index.html"))
        manifest_sources.append({**{key: value for key, value in item.items() if key != "chunks"}, "chunk_count": len(chunks)})

    sections = []
    for title, entries in sorted(catalog.items()):
        links = "".join(f'<li><a href="{paths[note.id]}">{escape(note.title)}</a>'
                        f' <small>{status_label(note.status)}</small></li>' for note in entries)
        sections.append(f"<section><h2>{escape(title)}</h2><ul>{links}</ul></section>")
    summary = (f'<p class="muted">{len(notes)} 篇笔记 · {len(sources)} 个来源版本 · 语料 v{corpus_revision}'
               f' · 归档于 {exported_at:%Y-%m-%d}</p>')
    zip_out.writestr("index.html", html_page("归档目录", f"<h1>笔记目录</h1>{summary}{''.join(sections)}"))
    zip_out.writestr("manifest.json", json.dumps({
        "format": 1, "created_at": exported_at.isoformat(), "corpus_revision": corpus_revision,
        "notes": manifest_notes, "sources": manifest_sources,
    }, ensure_ascii=False, indent=2))


def zip_stream(output):
    try:
        while block := output.read(64 * 1024):
            yield block
    finally:
        output.close()


def install_offline_wiki(app, factory):
    @app.get("/api/wiki/offline/catalog")
    def catalog(q: str = Query("", max_length=180), category_id: str | None = None, page: int = Query(1, ge=1)):
        take = 30
        criteria = [Wiki.status != "archived"]
        if category_id:
            criteria.append(Wiki.category_id == category_id)
        if q.strip():
            criteria.append(Wiki.title.icontains(q.strip(), autoescape=True))
        with factory() as session:
            count = session.scalar(select(func.count()).select_from(Wiki).where(*criteria))
            pages = max(1, (count + take - 1) // take)
            page = min(page, pages)
            rows = session.execute(
                select(Wiki.id, Wiki.title, Wiki.category_id, Wiki.status, Wiki.revision, Wiki.updated_at)
                .where(*criteria).order_by(Wiki.updated_at.desc(), Wiki.id).offset((page - 1) * take).limit(take)
            ).mappings()
            return {"items": [dict(row) for row in rows], "total": count, "page": page, "pages": pages}

    @app.post("/api/wiki/offline/export")
    def export(body: ExportRequest):
        output = SpooledTemporaryFile(max_size=2 * 1024 * 1024)
        when = datetime.now(ZoneInfo("Asia/Shanghai"))
        selected = {item.id: item.revision for item in body.notes}
        try:
            with factory() as session:
                epoch = revision(session)
                selected_pages = list(session.scalars(
                    select(Wiki).where(Wiki.id.in_(selected), Wiki.status != "archived").order_by(Wiki.title, Wiki.id)
                ))
                if {note.id: note.revision for note in selected_pages} != selected:
                    raise HTTPException(409, "选中的笔记已更新或移入回收站，请重新选择")
                metadata = list(session.scalars(select(Wiki).options(load_only(
                    Wiki.id, Wiki.title, Wiki.status, Wiki.history, Wiki.category_id,
                )).where(Wiki.status != "archived")))
                index = WikiLinkIndex(metadata)
                categories = dict(session.execute(select(Category.id, Category.name)).all())
                snapshot = EvidenceSnapshot(session, [note.evidence for note in selected_pages])
                with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
                    write_bundle(bundle, selected_pages, index, categories, snapshot, when, epoch)
                session.expire_all()
                latest = dict(session.execute(select(Wiki.id, Wiki.revision)
                                             .where(Wiki.id.in_(selected), Wiki.status != "archived")).all())
                if latest != selected or revision(session) != epoch:
                    raise HTTPException(409, "归档期间笔记或资料更新，请重新生成")
        except BaseException:
            output.close()
            raise
        output.seek(0)
        filename = f"knowledge-wiki-{when:%Y%m%d}.zip"
        return StreamingResponse(zip_stream(output), media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                          "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
