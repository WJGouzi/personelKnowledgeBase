from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

from sqlalchemy import event
from test_workflows import upload

from kb.models import Answer, Wiki
from kb.retrieval import Retriever, tokenize


def test_concurrent_keyword_requests_share_one_index_build(monkeypatch):
    entered = Event()
    release = Event()
    ready = Barrier(2)
    builds = []

    def build(texts, tokenizer):
        builds.append(texts)
        entered.set()
        assert release.wait(5)
        return object()

    monkeypatch.setattr("kb.retrieval.lexical_index", build)
    retriever = Retriever(None, None, None)

    def search():
        ready.wait(5)
        return retriever.lexical_data(("同一份资料",), tokenize)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(search) for _ in range(2)]
        try:
            assert entered.wait(5)
        finally:
            release.set()
        assert results[0].result() is results[1].result()
    assert len(builds) == 1


def test_graph_evidence_validation_uses_bounded_queries(client):
    upload(client, "共同来源.txt", "滤网应定期检查。")
    evidence = client.post("/api/search", json={
        "query": "滤网", "mode": "keyword",
    }).json()["evidence"]
    assert evidence
    with client.kb_app.state.factory.begin() as session:
        session.add_all([
            Wiki(title=f"主题 {number}", content="滤网应定期检查。[1]",
                 evidence=evidence, category_id="test-category", status="draft")
            for number in range(80)
        ])
    engine = client.kb_app.state.factory.kw["bind"]
    queries = []

    def count(_connection, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        result = client.get("/api/knowledge/graph")
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert result.status_code == 200, result.text
    assert sum(node["kind"] == "wiki" for node in result.json()["nodes"]) == 80
    assert len(queries) <= 30, f"关系图读取执行了 {len(queries)} 条 SELECT"


def test_answer_history_evidence_validation_uses_bounded_queries(client):
    upload(client, "手册.txt", "滤网应定期检查。")
    evidence = client.post("/api/search", json={
        "query": "滤网", "mode": "keyword",
    }).json()["evidence"]
    with client.kb_app.state.factory.begin() as session:
        session.add_all([
            Answer(question=f"问题 {number}", content="检索证据", evidence=evidence)
            for number in range(50)
        ])
    engine = client.kb_app.state.factory.kw["bind"]
    queries = []

    def count(_connection, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        result = client.get("/api/answers")
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert result.status_code == 200, result.text
    assert len(result.json()) == 50
    assert all(answer["evidence_valid"] for answer in result.json())
    assert len(queries) <= 12, f"问答历史读取执行了 {len(queries)} 条 SELECT"
