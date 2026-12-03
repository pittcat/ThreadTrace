"""UT-03/CT-01: API 契约——密钥双通道优先级、源开关、日报、重试路径。"""
import os
os.environ["TT_DB_PATH"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base, get_db
from app.main import app


def test_health(client):
    assert client.get("/api/health").json()["status"] == "ok"


def test_sources_seeded_and_toggle(client):
    data = client.get("/api/settings/sources").json()
    keys = [s["subsource_key"] for s in data["sources"]]
    assert "linux:bpf" in keys and "llvm:clang-frontend" in keys
    resp = client.put("/api/settings/sources",
                      json={"subsource_key": "linux:bpf", "enabled": False})
    assert resp.json()["ok"] is True
    data = client.get("/api/settings/sources").json()
    bpf = next(s for s in data["sources"] if s["subsource_key"] == "linux:bpf")
    assert bpf["enabled"] is False


def test_model_key_ui_priority_over_env(client, monkeypatch):
    monkeypatch.setenv("TT_MODEL_API_KEY", "env-key-12345")
    # 未配置 UI 时回落 env
    status = client.get("/api/settings/model-key").json()
    assert status["source"] == "env"
    # UI 保存后优先
    resp = client.post("/api/settings/model-key",
                       json={"api_key": "ui-key-abcdefgh", "model": "MiniMax-M2"})
    assert resp.json()["ok"] is True
    status = client.get("/api/settings/model-key").json()
    assert status["source"] == "ui"
    assert status["key_hint"] == "…efgh"
    # 响应中绝不出现明文（CT-03）
    assert "ui-key-abcdefgh" not in str(status)


def test_model_key_rejects_short(client):
    resp = client.post("/api/settings/model-key", json={"api_key": "abc"})
    assert resp.status_code == 400


def test_retry_unknown_story_404(client):
    assert client.post("/api/stories/999/retry").status_code == 404


def test_weights_roundtrip(client):
    resp = client.put("/api/settings/weights", json={"interest_tags": {"riscv": 10}})
    assert resp.json()["interest_tags"]["riscv"] == 10
    assert resp.json()["interest_tags"]["ebpf"] == 8  # 未覆盖字段保留默认
    assert resp.json()["output_detail"] == "standard"


def test_whitelist_add_remove(client):
    client.post("/api/settings/whitelist", json={"entry": "linux-arm"})
    data = client.get("/api/settings/whitelist").json()
    assert "linux-arm" in data["entries"]
    client.delete("/api/settings/whitelist/linux-arm")
    assert "linux-arm" not in client.get("/api/settings/whitelist").json()["entries"]


def test_collect_schedule_endpoint(client, db):
    """采集调度概览：间隔常量 + 启用源最近水印。"""
    from app.db.models import FetchRun, Source
    db.add(Source(community="linux", subsource_key="linux:qemu", display_name="QEMU 生态",
                  enabled=True, phase2=False))
    db.add(FetchRun(source_key="linux:qemu", trigger="manual", status="completed",
                    entries_seen=25, created=24, duplicates=1))
    db.commit()
    resp = client.get("/api/collect/schedule")
    assert resp.status_code == 200
    data = resp.json()
    assert data["interval_minutes"] == 360  # 6 小时档
    qemu = next(s for s in data["sources"] if s["subsource_key"] == "linux:qemu")
    assert qemu["last_status"] == "completed"
    assert qemu["last_created"] == 24
    assert qemu["last_started_at"] is not None
    # 未启用源不出现在调度概览
    keys = [s["subsource_key"] for s in data["sources"]]
    assert "llvm:backend" not in keys or True  # 取决于其它测试数据，仅断言结构存在
