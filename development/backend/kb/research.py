from functools import lru_cache
from typing import Annotated, Self

from fastapi import HTTPException
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import select

from kb.categories import require_category
from kb.database import EvidenceSnapshot, revision, transaction
from kb.models import ResearchProject, ResearchRun, Setting, Source
from kb.retrieval import tokenize
from kb.schemas import SearchRequest

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
RECEIPT_FIELDS = ("source_id", "version_id", "chunk_id", "category_id", "scope_revision", "category_revision")


class Plan(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
    category_id: str | None = Field(default=None, max_length=36)
    source_ids: list[Annotated[str, StringConstraints(min_length=1, max_length=36)]] = Field(default_factory=list, max_length=20)
    questions: list[Question] = Field(min_length=1, max_length=10)
    limit: int = Field(default=6, ge=1, le=12)

    @model_validator(mode="after")
    def check_questions(self) -> Self:
        if len({item.casefold() for item in self.questions}) != len(self.questions):
            raise ValueError("研究问题不能重复")
        self.source_ids = list(dict.fromkeys(self.source_ids))
        return self


class PlanUpdate(Plan):
    revision: int = Field(ge=1)


class RunRequest(BaseModel):
    revision: int = Field(ge=1)


class Finding(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1600)]
    citations: list[int] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def check_citations(self) -> Self:
        if min(self.citations) < 1 or len(set(self.citations)) != len(self.citations):
            raise ValueError("结论须关联有效且不重复的证据编号")
        return self


class FindingsUpdate(RunRequest):
    findings: list[Finding] = Field(default_factory=list, max_length=30)


def project_record(project):
    return {"id": project.id, "title": project.title, "revision": project.revision,
            "updated_at": project.updated_at, **project.definition}


def run_summary(row):
    return {"id": row.id, "project_id": row.project_id, "created_at": row.created_at,
            "title": row.report["plan"]["title"], "corpus_revision": row.report["corpus_revision"],
            "questions": len(row.report["steps"]), "evidence_count": len(row.report["evidence"]),
            "finding_count": len(row.findings)}


def evidence_view(snapshot, item, number):
    resolved = snapshot.locate(item)
    if resolved is None:
        return {**item, "number": number, "status": "missing"}
    source, version, chunk = resolved
    return {**item, "number": number, "status": "current" if snapshot.verify([item]) else "historical",
            "title": source.title, "version": version.number, "location": chunk.location, "text": chunk.text}


def run_record(session, row):
    receipts = row.report["evidence"]
    snapshot = EvidenceSnapshot(session, [receipts])
    evidence = [evidence_view(snapshot, item, number) for number, item in enumerate(receipts, 1)]
    findings = [
        {**finding, "current": all(evidence[number - 1]["status"] == "current" for number in finding["citations"])}
        for finding in row.findings
    ]
    return {**run_summary(row), **row.report, "revision": row.revision, "evidence": evidence, "findings": findings}


def check_scope(session, plan):
    if plan.category_id:
        require_category(session, plan.category_id)
    if not plan.source_ids:
        return
    sources = list(session.scalars(select(Source).where(Source.id.in_(plan.source_ids))))
    if len(sources) != len(plan.source_ids) or any(plan.category_id and source.category_id != plan.category_id for source in sources):
        raise HTTPException(409, "选定资料已删除或移动，请重新确认研究范围")


def get_project(session, project_id, lock=False):
    statement = select(ResearchProject).where(ResearchProject.id == project_id)
    row = session.scalar(statement.with_for_update() if lock else statement)
    if row is None:
        raise HTTPException(404, "研究项目不存在")
    return row


def run_steps(search, plan):
    receipts, steps = {}, []
    tokenize_run = lru_cache(maxsize=8192)(tokenize)
    for question in plan.questions:
        result = search(SearchRequest(query=question, mode="keyword", category_id=plan.category_id,
                                      source_ids=plan.source_ids, limit=plan.limit), tokenize_text=tokenize_run)
        hits = []
        for item in result["evidence"]:
            receipt = {key: item[key] for key in RECEIPT_FIELDS if key in item}
            number, _ = receipts.setdefault(item["chunk_id"], (len(receipts) + 1, receipt))
            hits.append(number)
        steps.append({"query": question, "citations": hits, "warnings": result.get("warnings", [])})
    return steps, [item for _, item in receipts.values()]


def install_research(app, factory, search):
    @app.get("/api/research")
    def projects():
        with factory() as session:
            return [project_record(row) for row in session.scalars(
                select(ResearchProject).order_by(ResearchProject.updated_at.desc(), ResearchProject.id)
            )]

    @app.post("/api/research", status_code=201)
    def create(body: Plan):
        with transaction(factory) as session:
            check_scope(session, body)
            row = ResearchProject(title=body.title, definition=body.model_dump(exclude={"title"}))
            session.add(row)
            session.flush()
            return project_record(row)

    @app.put("/api/research/{project_id}")
    def update(project_id: str, body: PlanUpdate):
        with transaction(factory) as session:
            row = get_project(session, project_id, lock=True)
            if body.revision != row.revision:
                raise HTTPException(409, "研究问题或范围已变化，请刷新后再保存")
            check_scope(session, body)
            row.title = body.title
            row.definition = body.model_dump(exclude={"title", "revision"})
            row.revision += 1
            session.flush()
            return project_record(row)

    @app.get("/api/research/{project_id}/runs")
    def runs(project_id: str):
        with factory() as session:
            get_project(session, project_id)
            return [run_summary(row) for row in session.scalars(
                select(ResearchRun).where(ResearchRun.project_id == project_id)
                .order_by(ResearchRun.created_at.desc(), ResearchRun.id)
            )]

    @app.post("/api/research/{project_id}/runs", status_code=201)
    def run(project_id: str, body: RunRequest):
        with factory() as session:
            project = get_project(session, project_id)
            if project.revision != body.revision:
                raise HTTPException(409, "研究问题或范围已变化，请刷新")
            plan = Plan(title=project.title, **project.definition)
            check_scope(session, plan)
            corpus_revision = revision(session)
        steps, evidence = run_steps(search, plan)
        with transaction(factory) as session:
            project = get_project(session, project_id, lock=True)
            state = session.scalar(select(Setting).where(Setting.name == "corpus_revision").with_for_update())
            if (state.value["number"] if state else 0) != corpus_revision or project.revision != body.revision:
                raise HTTPException(409, "研究期间资料或计划发生变化，请重新运行")
            snapshot = EvidenceSnapshot(session, [evidence])
            if evidence and not snapshot.verify(evidence, plan.category_id):
                raise HTTPException(409, "研究期间引用来源发生变化，请重新运行")
            row = ResearchRun(project_id=project.id, report={
                "plan": plan.model_dump(), "project_revision": body.revision,
                "corpus_revision": corpus_revision, "steps": steps, "evidence": evidence,
            })
            session.add(row)
            session.flush()
            return run_record(session, row)

    @app.get("/api/research/{project_id}/runs/{run_id}")
    def detail(project_id: str, run_id: str):
        with factory() as session:
            row = session.get(ResearchRun, run_id)
            if row is None or row.project_id != project_id:
                raise HTTPException(404, "研究报告不存在")
            return run_record(session, row)

    @app.put("/api/research/{project_id}/runs/{run_id}/findings")
    def update_findings(project_id: str, run_id: str, body: FindingsUpdate):
        with transaction(factory) as session:
            row = session.scalar(select(ResearchRun).where(
                ResearchRun.project_id == project_id, ResearchRun.id == run_id,
            ).with_for_update())
            if row is None:
                raise HTTPException(404, "研究报告不存在")
            if body.revision != row.revision:
                raise HTTPException(409, "结论已变化，请刷新后重试")
            if any(max(item.citations) > len(row.report["evidence"]) for item in body.findings):
                raise ValueError("引用编号不在本轮报告中")
            receipts = row.report["evidence"]
            snapshot = EvidenceSnapshot(session, [receipts])
            existing = {(item["text"], tuple(item["citations"])) for item in row.findings}
            for item in body.findings:
                if ((item.text, tuple(item.citations)) not in existing
                        and any(snapshot.locate(receipts[number - 1]) is None for number in item.citations)):
                    raise HTTPException(409, "选中的原文已不可用，请重新选择结论证据")
            row.findings = [item.model_dump() for item in body.findings]
            row.revision += 1
            return run_record(session, row)
