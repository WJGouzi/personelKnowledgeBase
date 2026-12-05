import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from kb.app import create_app
from kb.config import Settings
from kb.gateway import Gateway
from kb.models import Base
from kb.retrieval import VectorIndex
from kb.storage import NASStorage


@pytest.fixture
def client(tmp_path):
    root = tmp_path / "nas"
    root.mkdir()
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        runtime_dir=tmp_path / "runtime", access_token="unit-test-token", start_worker=False
    )
    app = create_app(
        settings,
        factory=factory,
        storage=NASStorage(root, require_smb=False),
        index=VectorIndex(),
        gateway=Gateway(factory, Fernet(Fernet.generate_key())),
    )
    with TestClient(app, headers={"X-KB-Token": "unit-test-token"}) as http:
        http.kb_app = app
        yield http
    engine.dispose()
