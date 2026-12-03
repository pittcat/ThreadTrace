"""UT-00: 工程基座冒烟——应用可创建、健康检查可应答。"""
from fastapi.testclient import TestClient
from app.main import app


def test_app_health():
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
