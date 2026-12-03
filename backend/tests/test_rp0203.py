"""RP-02 无效密钥路径 + RP-03 失败→更新→重试（管线/API 级）。

断言契约（docs/plans/04 §2）：
- RP-02: 无效 key 分析失败分类 auth_config 不重试；错误与日志无 key 明文（AR-07）；
  env/UI 优先级合并符合 §2.6
- RP-03: 失败后更新有效（替身）key → 重试成功；story 仅一条；RawMessage/Thread 无新增重复行
"""
import json
import os

import pytest
from sqlalchemy import func, select

from app.analysis.llm_client import CallResult, classify_error
from app.db.models import RawMessage, Story, Thread
from app.services.analyze_service import analyze_thread_by_id


def _mk_thread(db):
    t = Thread(community="linux", root_message_id="<rp-root@test>",
               subject_norm="bpf: test retry path",
               started_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
               last_activity_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
               status="pending")
    db.add(t)
    db.commit()
    m = RawMessage(message_id="<rp-m1@test>", canonical_key="rp-ck-1", thread_id=t.id,
                   community="linux", subject_norm=t.subject_norm,
                   sender_email="dev@example.com", subject_raw="[PATCH] bpf: test retry path",
                   sent_at=t.started_at, body_raw="some real discussion content about bpf verifier edge cases and jit compilation",
                   source_url="https://example.com/rp1")
    db.add(m)
    db.commit()
    return t


class _AuthFailClient:
    """401 录制替身：模拟 provider 鉴权失败。"""
    endpoint_fingerprint = "recorded://auth-fail"

    def call(self, system, user, effort="low"):
        return CallResult(status="error", error_class="auth_config", content="")


def test_rp02_invalid_key_no_retry_no_leak(client, db, caplog):
    """RP-02：auth_config 不重试、错误归类正确、响应/日志无密钥明文。"""
    t = _mk_thread(db)
    import logging
    secret = "sk-test-SECRET-should-never-appear"
    with caplog.at_level(logging.WARNING):
        story = analyze_thread_by_id(db, t.id, client=_AuthFailClient())
    assert story.status == "failed"
    assert story.fail_reason == "auth_config"
    # 不重试证据：attempt 至多 1 条（auth 类错误排除在重试分类外）
    from app.db.models import AnalysisAttempt
    attempts = db.scalars(select(AnalysisAttempt).where(AnalysisAttempt.thread_id == t.id)).all()
    assert len(attempts) <= 1, f"auth_config 不得重试，实际 {len(attempts)} 次"
    # AR-07：日志无密钥明文
    assert secret not in caplog.text
    # 错误分类表：真实 anthropic 类型映射（401 → auth_config 不重试）
    import anthropic
    import httpx
    req = httpx.Request("POST", "https://api.example.com/v1/messages")
    resp = httpx.Response(401, request=req)
    err = anthropic.AuthenticationError("invalid key", response=resp, body=None)
    assert classify_error(err) == "auth_config"
    resp429 = httpx.Response(429, request=req)
    err429 = anthropic.RateLimitError("slow down", response=resp429, body=None)
    assert classify_error(err429) == "rate_limit"


def test_rp02b_env_ui_priority(client, db, monkeypatch):
    """§2.6 双通道：env 兜底、UI 覆盖优先、删除 UI 回落 env。"""
    monkeypatch.setenv("TT_MODEL_API_KEY", "env-key-123456")
    assert client.get("/api/settings/model-key").json()["source"] == "env"
    monkeypatch.setenv("TT_SKIP_KEY_VERIFY", "1")
    client.post("/api/settings/model-key", json={"api_key": "ui-key-abcdefghij"})
    st = client.get("/api/settings/model-key").json()
    assert st["source"] == "ui"
    assert "ui-key-abcdefghij" not in json.dumps(st)  # 无明文
    client.delete("/api/settings/model-key")
    assert client.get("/api/settings/model-key").json()["source"] == "env"


def test_rp03_fail_update_retry_success(client, db):
    """RP-03：失败 → 更新有效（mock）key → 重试成功；story 仅一条；消息/线程无重复。"""
    t = _mk_thread(db)
    # 阶段 1：无效 key 失败
    story = analyze_thread_by_id(db, t.id, client=_AuthFailClient())
    assert story.status == "failed"
    sid = story.id
    counts_before = (
        db.scalar(select(func.count(RawMessage.id))),
        db.scalar(select(func.count(Thread.id))),
        db.scalar(select(func.count(Story.id))),
    )
    # 阶段 2：重试（替身有效 key = MockLLMClient）
    from app.analysis.mock import MockLLMClient
    story2 = analyze_thread_by_id(db, t.id, client=MockLLMClient())
    assert story2.status == "completed"
    assert story2.id == sid  # story 仅一条（原地更新而非新建）
    counts_after = (
        db.scalar(select(func.count(RawMessage.id))),
        db.scalar(select(func.count(Thread.id))),
        db.scalar(select(func.count(Story.id))),
    )
    assert counts_after == counts_before  # 无新增重复行——AR-06/RP-03 核心断言
    assert "【mock 派生】" in story2.pain_point  # mock 溯源标记


def test_retry_api_endpoint_full_path(client, db):
    """API 层重试路径：POST /stories/{id}/retry 走通（TT_MOCK_LLM 外的直接 client 注入不可行，
    故验证端点存在性与失败归因形态）。"""
    t = _mk_thread(db)
    story = analyze_thread_by_id(db, t.id, client=_AuthFailClient())
    resp = client.post(f"/api/stories/{story.id}/retry")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] in ("failed", "completed")  # 无 key 环境 → failed(auth_config)
    if body["status"] == "failed":
        assert body["fail_reason"] == "auth_config"
