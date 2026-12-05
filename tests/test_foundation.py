import hashlib
import io
import json
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from kb.database import active_chunks, invalidate_wiki, verify_evidence
from kb.gateway import ConfigurationError, Gateway, ProviderError
from kb.models import Base, Chunk, Connection, Model, Route, Source, Version, Wiki
from kb.parsing import parse, public_address
from kb.storage import NASStorage


@pytest.fixture
def factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def storage(tmp_path):
    return NASStorage(tmp_path, require_smb=False)


def test_upload_integrity_and_unique_versions(storage):
    source_id, version_id = str(uuid4()), str(uuid4())
    payload = "中文测试内容".encode()
    path, digest, size = storage.save(io.BytesIO(payload), "样本.txt", source_id, version_id, 100)
    assert path.read_bytes() == payload
    assert digest == hashlib.sha256(payload).hexdigest()
    assert size == len(payload)
    with pytest.raises(FileExistsError):
        storage.save(io.BytesIO(b"overwrite"), "样本.txt", source_id, version_id, 100)
    assert path.read_bytes() == payload


@pytest.mark.parametrize("name", ["../escape", "/tmp/escape", "..\\escape", "", ".."])
def test_unsafe_names_rejected(storage, name):
    with pytest.raises(ValueError):
        storage.save(io.BytesIO(b"x"), name, str(uuid4()), str(uuid4()), 10)


def test_oversize_cleanup(storage):
    with pytest.raises(ValueError, match="大小限制"):
        storage.save(io.BytesIO(b"123456"), "test.txt", str(uuid4()), str(uuid4()), 3)
    assert not list(storage.root.rglob("*.partial"))
    assert not list(storage.root.rglob("test.txt"))


def test_path_outside_root_rejected(storage):
    with pytest.raises(ValueError):
        storage.resolve("../outside")


def test_mount_failure_does_not_create_directory(tmp_path, monkeypatch):
    monkeypatch.setattr("kb.storage.subprocess.check_output", lambda *args, **kwargs: "")
    nas = NASStorage(tmp_path, require_smb=True)
    with pytest.raises(RuntimeError, match="未挂载"):
        nas.save(io.BytesIO(b"test"), "x.txt", str(uuid4()), str(uuid4()), 10)
    assert not list(tmp_path.iterdir())


def test_text_parse_preserves_content(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_text("滤网维护：定期检查，按情况更换。", encoding="utf-8")
    assert "按情况更换" in parse(path)[0][1]


def test_private_webpage_address_rejected(monkeypatch):
    monkeypatch.setattr(
        "kb.parsing.socket.getaddrinfo",
        lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 80))],
    )
    with pytest.raises(ValueError, match="内网"):
        public_address("localhost", 80)


def seed_model(factory, cipher, protocol="openai", capability="chat"):
    with factory.begin() as session:
        connection = Connection(
            name="test",
            protocol=protocol,
            base_url="https://provider.test/v1",
            secret=cipher.encrypt(b"unit-test-key").decode(),
        )
        session.add(connection)
        session.flush()
        model = Model(connection_id=connection.id, name="test-model", capabilities=[capability])
        session.add(model)
        session.flush()
        purpose = "embedding" if capability == "embedding" else "chat"
        session.add(Route(purpose=purpose, model_id=model.id))
        return model.id


def test_openai_adapter_and_encrypted_secret(factory):
    cipher = Fernet(Fernet.generate_key())
    seed_model(factory, cipher)

    def respond(request):
        assert request.headers["authorization"] == "Bearer unit-test-key"
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(200, json={"choices": [{"message": {"content": "test answer"}}]})

    gateway = Gateway(factory, cipher, httpx.MockTransport(respond))
    assert gateway.complete("chat", [{"role": "user", "content": "hello"}])[0] == "test answer"
    with factory() as session:
        secret = session.query(Connection).first().secret
        assert "unit-test-key" not in secret


def test_anthropic_adapter(factory):
    cipher = Fernet(Fernet.generate_key())
    seed_model(factory, cipher, "anthropic")

    def respond(request):
        assert request.url.path == "/v1/messages"
        assert request.headers["x-api-key"] == "unit-test-key"
        payload = json.loads(request.content)
        assert payload["system"] == "system rules"
        assert all(message["role"] != "system" for message in payload["messages"])
        return httpx.Response(200, json={"content": [{"type": "text", "text": "native answer"}]})

    gateway = Gateway(factory, cipher, httpx.MockTransport(respond))
    assert (
        gateway.complete(
            "chat",
            [
                {"role": "system", "content": "system rules"},
                {"role": "user", "content": "hello"},
            ],
        )[0]
        == "native answer"
    )


def test_missing_model_is_not_fake_answer(factory):
    gateway = Gateway(factory, Fernet(Fernet.generate_key()))
    with pytest.raises(ConfigurationError, match="先配置"):
        gateway.complete("chat", [{"role": "user", "content": "hello"}])


def test_invalid_embedding_response_rejected(factory):
    cipher = Fernet(Fernet.generate_key())
    seed_model(factory, cipher, capability="embedding")
    gateway = Gateway(
        factory,
        cipher,
        httpx.MockTransport(
            lambda request: httpx.Response(
                200, content=b'{"data":[{"index":0,"embedding":[NaN]},{"index":1,"embedding":[1]}]}'
            )
        ),
    )
    with pytest.raises(ProviderError):
        gateway.embed(["a", "b"])


def test_current_state_filters_stale_index_and_wiki(factory):
    with factory.begin() as session:
        source = Source(title="manual")
        session.add(source)
        session.flush()
        version = Version(
            source_id=source.id, number=1, checksum="x" * 64, path="test", status="ready"
        )
        session.add(version)
        session.flush()
        source.current_version_id = version.id
        chunk = Chunk(
            source_id=source.id,
            version_id=version.id,
            position=0,
            text="maintenance",
            location="page 1",
        )
        session.add(chunk)
        session.flush()
        evidence = [{"source_id": source.id, "version_id": version.id, "chunk_id": chunk.id}]
        wiki = Wiki(title="wiki", content="maintenance", evidence=evidence, status="published")
        session.add(wiki)
        assert verify_evidence(session, evidence)
        assert len(active_chunks(session)) == 1
        source.active = False
        invalidate_wiki(session, source.id)
        session.flush()
        assert not verify_evidence(session, evidence)
        assert active_chunks(session) == []
        assert wiki.status == "stale"
