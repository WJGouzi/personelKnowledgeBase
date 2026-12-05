import logging
import re
import threading

import jieba
from qdrant_client import QdrantClient
from qdrant_client import models as vector_models
from rank_bm25 import BM25L
from sqlalchemy import select

from kb.database import active_chunks, verify_evidence
from kb.gateway import ConfigurationError, ProviderError
from kb.models import Setting, Source, Version, Wiki

jieba.setLogLevel(logging.WARNING)
STOP_WORDS = {"的", "了", "是", "请", "我", "这个", "什么", "如何", "怎么", "一下", "吗"}


def tokenize(text):
    return [
        token.lower().strip()
        for token in jieba.cut(text)
        if token.strip() and token not in STOP_WORDS and re.search(r"\w", token)
    ]


class VectorIndex:
    def __init__(self, path=None):
        self.client = QdrantClient(path=str(path)) if path else QdrantClient(":memory:")
        self.lock = threading.RLock()

    def index(self, space, chunks, vectors):
        name = "kb_" + space[:24]
        with self.lock:
            if not self.client.collection_exists(name):
                self.client.create_collection(
                    name,
                    vectors_config=vector_models.VectorParams(
                        size=len(vectors[0]), distance=vector_models.Distance.COSINE
                    ),
                )
            self.client.upsert(
                name,
                [
                    vector_models.PointStruct(
                        id=chunk.id,
                        vector=vector,
                        payload={"source_id": chunk.source_id, "version_id": chunk.version_id},
                    )
                    for chunk, vector in zip(chunks, vectors)
                ],
            )

    def search(self, space, vector, versions, limit=100):
        with self.lock:
            name = "kb_" + space[:24]
            if not self.client.collection_exists(name):
                return []
            return self.client.query_points(
                name,
                query=vector,
                limit=limit,
                score_threshold=0.25,
                query_filter=vector_models.Filter(
                    must=[
                        vector_models.FieldCondition(
                            key="version_id", match=vector_models.MatchAny(any=list(versions))
                        )
                    ]
                ),
            ).points

    def close(self):
        with self.lock:
            self.client.close()


class Retriever:
    def __init__(self, factory, gateway, index):
        self.factory, self.gateway, self.index = factory, gateway, index

    def search(self, query, mode="hybrid", limit=8, historical=False, source_ids=None, execution=None):
        execution = execution if execution is not None else self.gateway.capture()
        if not query.strip():
            raise ValueError("问题不能为空")
        if mode not in {"keyword", "hybrid", "vector"}:
            raise ValueError("未知检索模式")
        if not 1 <= limit <= 30:
            raise ValueError("结果数量应在 1 到 30 之间")
        with self.factory() as session:
            chunks = active_chunks(session, historical)
            if source_ids:
                chunks = [chunk for chunk in chunks if chunk.source_id in source_ids]
            sources = {source.id: source for source in session.scalars(select(Source))}
            versions = {version.id: version for version in session.scalars(select(Version))}
            binding = session.get(Setting, "embedding_binding")
            binding_value = binding.value if binding else None
            query_words = set(tokenize(query))
            wiki_pages = [
                page
                for page in session.scalars(select(Wiki).where(Wiki.status == "published"))
                if not historical
                and verify_evidence(session, page.evidence)
                and query_words.intersection(tokenize(page.title + " " + page.content))
            ][:5]
        if not chunks:
            return {"evidence": [], "warnings": [], "mode": mode, "wiki": []}
        query_tokens = tokenize(query)
        lexical = []
        if mode != "vector" and query_tokens:
            corpus = [tokenize(chunk.text) or [""] for chunk in chunks]
            scores = BM25L(corpus).get_scores(query_tokens)
            lexical = [
                chunks[index].id
                for index in sorted(
                    range(len(chunks)), key=lambda index: scores[index], reverse=True
                )
                if set(query_tokens).intersection(corpus[index])
            ][:100]
        semantic, warnings = [], []
        if mode != "keyword":
            try:
                if not binding_value:
                    raise ConfigurationError("尚未建立向量索引，当前使用关键词检索")
                config = self.gateway.snapshot("embedding", execution=execution)[0]
                if self.gateway.fingerprint(config) != binding_value["space"]:
                    raise ConfigurationError("Embedding 配置与索引不一致，禁止混用向量")
                vectors, space = self.gateway.embed([query], execution=execution)
                if space != binding_value["space"]:
                    raise ConfigurationError("查询向量空间与索引不一致")
                if len(vectors[0]) != binding_value["dimensions"]:
                    raise ConfigurationError("平台返回的向量维度与索引不一致")
                points = self.index.search(
                    space, vectors[0], {chunk.version_id for chunk in chunks}
                )
                semantic = [str(point.id) for point in points]
            except (ConfigurationError, ProviderError) as error:
                if mode == "vector":
                    raise
                warnings.append(str(error))
        combined = {}
        guided = (
            [
                item["chunk_id"]
                for page in wiki_pages
                for item in page.evidence
                if item["chunk_id"] in {chunk.id for chunk in chunks}
            ]
            if mode != "vector"
            else []
        )
        for results in (lexical, semantic, list(dict.fromkeys(guided))):
            for position, chunk_id in enumerate(results):
                combined[chunk_id] = combined.get(chunk_id, 0) + 1 / (60 + position + 1)
        by_id = {chunk.id: chunk for chunk in chunks}
        ranked = [
            by_id[key] for key in sorted(combined, key=combined.get, reverse=True) if key in by_id
        ]
        selected, counts = [], {}
        for chunk in ranked:
            if counts.get(chunk.source_id, 0) >= 2:
                continue
            counts[chunk.source_id] = counts.get(chunk.source_id, 0) + 1
            selected.append(chunk)
            if len(selected) >= limit:
                break
        evidence = [
            {
                "chunk_id": chunk.id,
                "source_id": chunk.source_id,
                "version_id": chunk.version_id,
                "title": sources[chunk.source_id].title,
                "version": versions[chunk.version_id].number,
                "location": chunk.location,
                "text": chunk.text,
                "historical": not sources[chunk.source_id].active
                or sources[chunk.source_id].current_version_id != chunk.version_id,
                "score": combined[chunk.id],
            }
            for chunk in selected
        ]
        if evidence and mode != "keyword":
            try:
                evidence = self.gateway.rerank(query, evidence, execution=execution)
            except (ConfigurationError, ProviderError) as error:
                warnings.append("重排序未启用或失败，保留召回排序：" + str(error))
        selected_ids = {item["chunk_id"] for item in evidence}
        wiki_results = [
            {"id": page.id, "title": page.title, "content": page.content, "evidence": page.evidence}
            for page in wiki_pages
            if any(item["chunk_id"] in selected_ids for item in page.evidence)
        ]
        return {"evidence": evidence, "warnings": warnings, "mode": mode, "wiki": wiki_results}
