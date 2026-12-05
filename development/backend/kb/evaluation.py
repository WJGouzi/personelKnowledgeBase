import hashlib
import json
import re
from functools import lru_cache
from time import perf_counter
from typing import Literal, Self

from fastapi import HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, or_, select

from kb.categories import require_category
from kb.database import revision, transaction
from kb.models import Chunk, EvaluationCase, EvaluationRun, Setting, Source, Version
from kb.retrieval import tokenize
from kb.schemas import AskRequest, SearchRequest

MAX_CASES = 30


class ExpectedSource(BaseModel):
    source_id: str = Field(min_length=1, max_length=36)
    version_id: str | None = Field(default=None, max_length=36)
    location: str | None = Field(default=None, min_length=1, max_length=255)
    chunk_id: str | None = Field(default=None, min_length=1, max_length=36)

    @model_validator(mode="after")
    def check_anchor(self) -> Self:
        if (self.location or self.chunk_id) and not self.version_id:
            raise ValueError("指定页码或片段时须选择原文版本")
        return self


class CaseDefinition(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    category_id: str | None = Field(default=None, max_length=36)
    source_ids: list[str] = Field(default_factory=list)
    historical: bool = False
    expectation: Literal["matches", "empty"] = "matches"
    targets: list[ExpectedSource] = Field(default_factory=list, max_length=8)
    expected_facts: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("query", mode="before")
    @classmethod
    def trim_query(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def check_targets(self) -> Self:
        if (self.expectation == "matches") != bool(self.targets):
            raise ValueError("命中题须选择预期资料，无结果题须清空预期资料")
        anchors = {(target.source_id, target.version_id,
                    None if target.chunk_id else target.location, target.chunk_id) for target in self.targets}
        if len(anchors) != len(self.targets):
            raise ValueError("同一预期位置只能指定一次")
        self.source_ids = list(dict.fromkeys(self.source_ids))
        self.expected_facts = list(dict.fromkeys(item.strip() for item in self.expected_facts if item.strip()))
        if any(len(item) > 120 for item in self.expected_facts):
            raise ValueError("预期事实用短语表示，每条最多 120 个字符")
        if self.expectation == "empty" and self.expected_facts:
            raise ValueError("无结果题无需指定预期事实")
        return self


class SaveCase(CaseDefinition):
    enabled: bool = True


class RunRequest(BaseModel):
    limit: int = Field(default=8, ge=1, le=30)
    replay_id: str | None = Field(default=None, max_length=36)
    allow_online: bool = False
    case_ids: list[str] = Field(default_factory=list, max_length=5)


def case_record(row):
    return {"id": row.id, "enabled": row.enabled, **row.definition, "updated_at": row.updated_at}


def check_scope(session, body):
    if body.category_id:
        require_category(session, body.category_id)
    for source_id in body.source_ids:
        scoped_source = session.get(Source, source_id)
        if not scoped_source or (body.category_id and scoped_source.category_id != body.category_id):
            raise ValueError("限定资料不存在或不在所选分类内")
    for target in body.targets:
        source = session.get(Source, target.source_id)
        if (not source or (body.category_id and source.category_id != body.category_id)
                or (body.source_ids and target.source_id not in body.source_ids)):
            raise ValueError("预期资料不存在或不在所选检索范围内")
        if target.version_id:
            version = session.get(Version, target.version_id)
            if not version or version.source_id != target.source_id or version.status != "ready":
                raise ValueError("预期版本不存在、尚未就绪或不属于所选资料")
        if target.location or target.chunk_id:
            statement = select(Chunk.id).where(Chunk.source_id == target.source_id, Chunk.version_id == target.version_id)
            if target.location:
                statement = statement.where(Chunk.location == target.location)
            if target.chunk_id:
                statement = statement.where(Chunk.id == target.chunk_id)
            if not session.scalar(statement.limit(1)):
                raise ValueError("预期位置不属于所选资料版本")


def matches_target(item, target):
    return item["source_id"] == target["source_id"] and all(
        not target.get(key) or item[key] == target[key] for key in ("version_id", "location", "chunk_id")
    )


def run_case(search, case, limit, ask=None):
    started = perf_counter()
    scope = {"query": case["query"], "category_id": case["category_id"], "source_ids": case.get("source_ids", [])}
    try:
        if ask:
            result = ask(AskRequest(**scope, mode="hybrid", limit=limit))
        else:
            result = search(SearchRequest(**scope, historical=case["historical"], mode="keyword", limit=limit))
    except ValueError as error:
        return {"case_id": case["id"], "status": "error", "error": str(error),
                "match_rank": None, "matches": [], "evidence": [],
                "elapsed_ms": round((perf_counter() - started) * 1000)}
    evidence = result["evidence"]
    citations = {int(number) for number in re.findall(r"\[(\d+)\]", result.get("content", ""))} if ask else set()
    matches = [
        {**target, "rank": next((rank for rank, item in enumerate(evidence, 1)
                                if (not ask or rank in citations) and matches_target(item, target)), None)}
        for target in case["targets"]
    ]
    ranks = [item["rank"] for item in matches if item["rank"] is not None]
    facts = []
    answer_state = result.get("answer_state")
    if ask:
        facts = [
            {"text": item, "matched": item.casefold() in result.get("content", "").casefold()}
            for item in case.get("expected_facts", [])
        ]
        passed = (answer_state == "no_evidence" if case["expectation"] == "empty" else
                  answer_state == "verified" and len(ranks) == len(matches) and all(item["matched"] for item in facts))
    else:
        passed = not evidence if case["expectation"] == "empty" else len(ranks) == len(matches)
    status = ("error" if ask and answer_state in {"unconfigured", "model_error", "local_sensitive"}
              else "passed" if passed else "failed")
    return {
        "case_id": case["id"], "status": status,
        "match_rank": min(ranks, default=None), "matches": matches,
        "evidence": [{key: item[key] for key in ("chunk_id", "source_id", "version_id", "title", "version", "location")}
                     for item in evidence],
        "elapsed_ms": round((perf_counter() - started) * 1000),
        **({"answer_state": answer_state, "facts": facts, "cited_ranks": sorted(citations),
            "configuration_revision": result.get("configuration_revision")} if ask else {}),
    }


def run_record(row, detail=False):
    report = row.report
    if not detail:
        report = {key: value for key, value in report.items() if key not in {"cases", "results"}}
    return {"id": row.id, "created_at": row.created_at, **report}


def install_evaluation(app, factory, search, ask):
    @app.get("/api/evaluation/targets/{source_id}/{version_id}")
    def targets(source_id: str, version_id: str, q: str = Query("", max_length=120),
                offset: int = Query(0, ge=0)):
        with factory() as session:
            version = session.get(Version, version_id)
            if not version or version.source_id != source_id or version.status != "ready":
                raise HTTPException(404, "所选原文版本不可用")
            statement = select(Chunk.id, Chunk.location, func.substr(Chunk.text, 1, 180)).where(
                Chunk.source_id == source_id, Chunk.version_id == version_id,
            )
            if term := q.strip():
                statement = statement.where(or_(
                    Chunk.location.icontains(term, autoescape=True), Chunk.text.icontains(term, autoescape=True),
                ))
            rows = session.execute(statement.order_by(Chunk.position, Chunk.id).offset(offset).limit(13)).all()
            return {"items": [{"chunk_id": chunk_id, "location": location, "text": snippet}
                              for chunk_id, location, snippet in rows[:12]], "has_more": len(rows) > 12}

    @app.get("/api/evaluation/cases")
    def cases():
        with factory() as session:
            return [case_record(row) for row in session.scalars(
                select(EvaluationCase).order_by(EvaluationCase.updated_at.desc(), EvaluationCase.id)
            )]

    @app.post("/api/evaluation/cases", status_code=201)
    def create_case(body: SaveCase):
        with transaction(factory) as session:
            check_scope(session, body)
            if session.scalar(select(func.count()).select_from(EvaluationCase)) >= MAX_CASES:
                raise ValueError("题库已达到 30 题，请编辑已有题目")
            row = EvaluationCase(definition=body.model_dump(exclude={"enabled"}), enabled=body.enabled)
            session.add(row)
            session.flush()
            return case_record(row)

    @app.put("/api/evaluation/cases/{case_id}")
    def replace_case(case_id: str, body: SaveCase):
        with transaction(factory) as session:
            row = session.get(EvaluationCase, case_id)
            if not row:
                raise HTTPException(404, "评估用例不存在")
            # Archived or deleted references may remain on an inactive case for record keeping.
            if body.enabled or body.model_dump(exclude={"enabled"}) != CaseDefinition.model_validate(row.definition).model_dump():
                check_scope(session, body)
            row.definition, row.enabled = body.model_dump(exclude={"enabled"}), body.enabled
            session.flush()
            return case_record(row)

    @app.get("/api/evaluation/runs")
    def reports():
        with factory() as session:
            return [run_record(row) for row in session.scalars(
                select(EvaluationRun).order_by(EvaluationRun.created_at.desc(), EvaluationRun.id).limit(30)
            )]

    @app.get("/api/evaluation/runs/{run_id}")
    def report(run_id: str):
        with factory() as session:
            row = session.get(EvaluationRun, run_id)
            if not row:
                raise HTTPException(404, "评估报告不存在")
            return run_record(row, detail=True)

    @app.post("/api/evaluation/runs", status_code=201)
    def run(body: RunRequest):
        with factory() as session:
            corpus_revision = revision(session)
            config = session.get(Setting, "model_configuration_revision")
            model_revision = config.value["number"] if config else 0
            if body.replay_id:
                baseline = session.get(EvaluationRun, body.replay_id)
                if not baseline:
                    raise HTTPException(404, "待重放的评估报告不存在")
                definitions, limit = baseline.report["cases"], baseline.report["limit"]
                online = baseline.report["mode"] == "online"
                if online and not body.allow_online:
                    raise ValueError("联机报告重放需要再次确认模型调用")
            else:
                statement = select(EvaluationCase).where(EvaluationCase.enabled.is_(True)).order_by(EvaluationCase.id)
                online = body.allow_online
                if online and not body.case_ids:
                    raise ValueError("请选择 1 至 5 道题运行联机评估")
                if body.case_ids:
                    statement = statement.where(EvaluationCase.id.in_(body.case_ids))
                rows = session.scalars(statement.limit(MAX_CASES))
                definitions = [{"id": row.id, **row.definition} for row in rows]
                if body.case_ids and len(definitions) != len(set(body.case_ids)):
                    raise ValueError("题目已停用或删除，请重新选择")
                limit = body.limit
        if not definitions:
            raise ValueError("先添加并启用评估题目")
        if online and (len(definitions) > 5 or any(case["historical"] for case in definitions)):
            raise ValueError("联机评估支持最多 5 道只查当前版本的题目")
        started = perf_counter()
        run_tokenizer = lru_cache(maxsize=8192)(tokenize)

        def retrieve(body):
            return search(body, tokenize_text=run_tokenizer)

        results = [run_case(retrieve, case, limit, ask=ask if online else None) for case in definitions]
        fingerprint = hashlib.sha256(json.dumps(
            definitions, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        with transaction(factory) as session:
            state = session.scalar(select(Setting).where(Setting.name == "corpus_revision").with_for_update())
            if (state.value["number"] if state else 0) != corpus_revision:
                raise HTTPException(409, "运行期间资料发生变化，请重新评估")
            if online:
                config = session.get(Setting, "model_configuration_revision")
                if ((config.value["number"] if config else 0) != model_revision or any(
                    result.get("configuration_revision", model_revision) != model_revision for result in results
                )):
                    raise HTTPException(409, "运行期间模型配置发生变化，请重新评估")
            row = EvaluationRun(report={
                "corpus_revision": corpus_revision, "case_fingerprint": fingerprint,
                "mode": "online" if online else "keyword", "limit": limit, "replay_id": body.replay_id,
                "configuration_revision": model_revision if online else None,
                "duration_ms": round((perf_counter() - started) * 1000),
                "total": len(results), "passed": sum(result["status"] == "passed" for result in results),
                "errors": sum(result["status"] == "error" for result in results),
                "cases": definitions, "results": results,
            })
            session.add(row)
            session.flush()
            return run_record(row, detail=True)
