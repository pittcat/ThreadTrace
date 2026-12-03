"""共享测试夹具：client（API 测试客户端）与 db（直连会话）共用同一内存库。"""
import os
os.environ.setdefault("TT_DB_PATH", ":memory:")
os.environ.setdefault("TT_DISABLE_SCHEDULER", "1")
os.environ.setdefault("TT_SKIP_KEY_VERIFY", "1")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base, get_db
from app.main import app


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    return engine, Session


@pytest.fixture()
def client(db_session):
    engine, Session = db_session

    def override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def db(client, db_session):
    """与 client 共库的直接会话——准备测试数据用。"""
    engine, Session = db_session
    session = Session()
    yield session
    session.close()
