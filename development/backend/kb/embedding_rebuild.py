"""Plan or apply an offline rebuild of the local embedding index."""

import argparse
import json
import socket
from uuid import uuid4

from sqlalchemy import select, update

from kb.config import Settings
from kb.costs import calculate_cost, settings_for
from kb.database import active_chunks, make_database, model_configuration_state, revision
from kb.gateway import Gateway
from kb.models import Chunk, Connection, Job, Model, Route, Setting
from kb.retrieval import VectorIndex

BATCH_SIZE = 10


def pending_work(session):
    return session.scalar(select(Job.id).where(Job.status.in_(["queued", "running"])).limit(1)) is not None


def rebuild_plan(factory, gateway, model_id, historical=False):
    with factory.begin() as session:
        execution = gateway.capture(session, overrides={"embedding": model_id})
        configs = execution["configs"].get("embedding")
        if not configs:
            raise ValueError(execution["errors"].get("embedding", "目标向量模型不可用"))
        config = configs[0]
        if config["protocol"] != "openai":
            raise ValueError("目标模型须支持 OpenAI 兼容向量接口")
        chunks = active_chunks(session, historical=historical)
        binding = session.get(Setting, "embedding_binding")
        route = session.get(Route, "embedding")
        provider = session.get(Connection, config["connection_id"])
        size = sum(len(chunk.text.encode()) for chunk in chunks)
        estimated_tokens = {"input": size, "cache_read": 0, "cache_write": 0, "output": 0}
        request_count = (len(chunks) + BATCH_SIZE - 1) // BATCH_SIZE
        cost = calculate_cost(settings_for(session).rates.get(model_id), estimated_tokens, request_count)
        plan = {
            "provider": provider.name, "model": config["name"], "model_id": model_id,
            "historical": historical, "sources": len({chunk.source_id for chunk in chunks}), "chunks": len(chunks),
            "requests": request_count, "input_utf8_bytes": size, "estimated_cost": cost,
            "previous_model_id": route.model_id if route else None, "old_binding": dict(binding.value) if binding else None,
            "corpus_revision": revision(session), "model_revision": execution["revision"], "pending_jobs": pending_work(session),
        }
    return plan, execution, chunks


def rebuild(factory, gateway, index, plan, execution, chunks, progress=lambda _text: None):
    if plan["pending_jobs"]:
        raise ValueError("请先处理完排队或运行中的任务，再执行离线重建")
    if not chunks:
        raise ValueError("没有可重建的原文片段")
    execution = {**execution, "operation_id": str(uuid4())}
    namespace = "rebuilt_" + uuid4().hex
    expected_fingerprint = gateway.fingerprint(execution["configs"]["embedding"][0])
    dimensions = None
    ids = [chunk.id for chunk in chunks]
    for offset in range(0, len(chunks), BATCH_SIZE):
        batch = chunks[offset:offset + BATCH_SIZE]
        vectors, actual = gateway.embed([chunk.text for chunk in batch], execution=execution)
        dimensions = dimensions or len(vectors[0])
        if actual != expected_fingerprint or any(len(vector) != dimensions for vector in vectors):
            raise ValueError("向量来源或维度发生变化，保留原索引")
        index.index(namespace, batch, vectors)
        progress(f"已写入 {offset + len(batch)}/{len(chunks)} 个片段")

    for offset in range(0, len(ids), 256):
        batch_ids = ids[offset:offset + 256]
        readback = index.vectors(namespace, batch_ids)
        if set(readback) != set(batch_ids) or any(len(vector) != dimensions for vector in readback.values()):
            raise ValueError("新索引读回校验失败，保留原索引")

    with factory.begin() as session:
        state = model_configuration_state(session)
        current = session.get(Setting, "embedding_binding")
        if (state.value["number"] != plan["model_revision"] or revision(session) != plan["corpus_revision"]
                or (current.value if current else None) != plan["old_binding"] or pending_work(session)):
            raise ValueError("重建期间资料、模型或任务状态发生变化，保留原索引")
        for offset in range(0, len(ids), 500):
            session.execute(update(Chunk).where(Chunk.id.in_(ids[offset:offset + 500])).values(embedding_space=namespace))
        session.merge(Setting(name="embedding_binding", value={
            "space": namespace, "fingerprint": expected_fingerprint, "dimensions": dimensions,
        }))
        session.merge(Route(purpose="embedding", model_id=plan["model_id"], fallback_ids=[]))
        state.value = {"number": state.value["number"] + 1}
    return {"space": namespace, "dimensions": dimensions, "chunks": len(ids)}


def verify_backend_stopped():
    with socket.socket() as connection:
        connection.settimeout(.5)
        if connection.connect_ex(("127.0.0.1", 8766)) == 0:
            raise ValueError("请先停止当前知识库后端，再执行离线重建")


def main():
    parser = argparse.ArgumentParser(description="预览或离线重建知序的向量索引")
    parser.add_argument("--list-models", action="store_true", help="列出已配置的向量模型")
    parser.add_argument("--model-id")
    parser.add_argument("--include-history", action="store_true", help="将历史和下线版本也包含在向量化范围内")
    parser.add_argument("--apply", action="store_true", help="调用目标平台并在完整校验后切换模型与索引")
    args = parser.parse_args()
    if args.apply and (args.list_models or not args.model_id):
        parser.error("--apply 需要明确指定 --model-id")
    if args.apply:
        verify_backend_stopped()
    settings = Settings()
    engine, factory = make_database(settings.database_url)
    try:
        if args.list_models or not args.model_id:
            with factory() as session:
                for model, provider in session.execute(select(Model, Connection.name).join(Connection)):
                    if "embedding" in model.capabilities:
                        print(f"{model.id}  {provider}  {model.name}")
            return
        gateway = Gateway(factory, settings.cipher() if args.apply else None)
        plan, execution, chunks = rebuild_plan(factory, gateway, args.model_id, args.include_history)
        print(json.dumps(plan, ensure_ascii=False, indent=2), flush=True)
        if args.apply:
            index = VectorIndex(settings.runtime_dir / "vectors")
            try:
                result = rebuild(factory, gateway, index, plan, execution, chunks, lambda text: print(text, flush=True))
                print(json.dumps({"已切换": result}, ensure_ascii=False))
            finally:
                index.close()
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from error
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
