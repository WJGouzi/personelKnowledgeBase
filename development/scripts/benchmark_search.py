"""Benchmark local keyword retrieval with synthetic data in an isolated PostgreSQL schema."""

import json
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from time import perf_counter
from uuid import uuid4

from sqlalchemy import create_engine, insert
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from kb.config import Settings
from kb.models import Base, Category, Chunk, Source, Version
from kb.retrieval import Retriever, tokenize

SOURCE_COUNT = 1000
CHUNKS_PER_SOURCE = 4
WORKERS = 6


def populate(factory):
    sources = [str(uuid4()) for _ in range(SOURCE_COUNT)]
    versions = [str(uuid4()) for _ in sources]
    with factory.begin() as session:
        session.execute(insert(Category), [{"id": "benchmark", "name": "隔离基准"}])
        session.execute(insert(Source), [
            {"id": source_id, "title": f"机电维护资料 {n:04}", "current_version_id": versions[n],
             "category_id": "benchmark"}
            for n, source_id in enumerate(sources)
        ])
        session.execute(insert(Version), [
            {"id": version_id, "source_id": sources[n], "number": 1, "checksum": "synthetic",
             "path": "unused", "status": "ready"}
            for n, version_id in enumerate(versions)
        ])
        session.execute(insert(Chunk), [
            {"id": str(uuid4()), "source_id": sources[n], "version_id": version_id, "position": position,
             "location": f"第 {position + 1} 页",
             "text": f"MNTOPIC{n:04d} 机电维护检查表 项目{position}。安全阀使用前校验并记录。" * 6}
            for n, version_id in enumerate(versions) for position in range(CHUNKS_PER_SOURCE)
        ])
    return sources


def measure(factory, sources):
    retriever = Retriever(factory, None, None)
    tokenize("预热分词")

    def query(n, scoped=False):
        started = perf_counter()
        result = retriever.search(f"MNTOPIC{n:04d}", mode="keyword", category_id="benchmark",
                                  source_ids=[sources[n]] if scoped else None)
        if not result["evidence"] or result["evidence"][0]["source_id"] != sources[n]:
            raise RuntimeError(f"基准题 {n} 未返回预期来源")
        return (perf_counter() - started) * 1000

    cold = query(1)
    warm = [query(n) for n in range(2, 12)]
    scoped = [query(n, True) for n in range(2, 12)]
    # The scoped queries above evict the all-library index. The burst includes a cold miss.
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        concurrent = sorted(pool.map(query, range(40, 64)))
    return {"sources": len(sources), "chunks": len(sources) * CHUNKS_PER_SOURCE, "cold_ms": round(cold),
            "warm_p50_ms": round(median(warm)), "scoped_p50_ms": round(median(scoped)),
            "concurrent_requests": len(concurrent), "workers": WORKERS,
            "concurrent_p50_ms": round(median(concurrent)), "concurrent_p95_ms": round(concurrent[22])}


def main():
    schema = "kbbench_" + uuid4().hex
    engine = create_engine(Settings().database_url, execution_options={"schema_translate_map": {None: schema}})
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        print(json.dumps(measure(factory, populate(factory))))
    finally:
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        engine.dispose()


if __name__ == "__main__":
    main()
