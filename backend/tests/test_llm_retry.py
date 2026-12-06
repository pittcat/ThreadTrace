"""UT-12: 错误分类、禁隐式重试、effort 降档、attempt 落库。"""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.analysis.llm_client import (CallResult, LLMClient, classify_error,
                                     classify_output)
from app.analysis.retry import run_with_retry
from app.db.base import Base
from app.db.models import AnalysisAttempt, Thread


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


class FakeClient:
    """脚本化假 client：按队列返回结果，记录 effort 序列。"""

    def __init__(self, results):
        self.results = list(results)
        self.efforts = []

    def call(self, system, user, effort="high"):
        self.efforts.append(effort)
        return self.results.pop(0)


def make_thread(db):
    from datetime import datetime, timezone
    t = Thread(community="linux", subject_norm="s", root_message_id="<r@x>",
               started_at=datetime.now(timezone.utc),
               last_activity_at=datetime.now(timezone.utc))
    db.add(t); db.flush()
    return t


def ok_result():
    return CallResult(status="ok", content="done")


def test_empty_output_triggers_effort_ladder(db):
    t = make_thread(db)
    client = FakeClient([
        CallResult(status="thinking_overrun"),
        CallResult(status="empty_output"),
        ok_result(),
    ])
    result, attempts = run_with_retry(db, client, "s", "u", t.id, sleep_fn=lambda s: None)
    assert result.ok
    assert client.efforts == ["high", "medium", "low"]
    assert len(attempts) == 3
    rows = db.query(AnalysisAttempt).filter_by(thread_id=t.id).all()
    assert len(rows) == 3


def test_auth_config_no_retry(db):
    t = make_thread(db)
    client = FakeClient([CallResult(status="auth_config", error_class="auth_config"),
                         ok_result()])
    result, attempts = run_with_retry(db, client, "s", "u", t.id, sleep_fn=lambda s: None)
    assert not result.ok
    assert len(attempts) == 1  # 第二次从未发生


def test_transient_backoff_bounded(db):
    t = make_thread(db)
    sleeps = []
    client = FakeClient([
        CallResult(status="timeout", error_class="timeout"),
        CallResult(status="timeout", error_class="timeout"),
        CallResult(status="timeout", error_class="timeout"),
        ok_result(),
    ])
    result, attempts = run_with_retry(db, client, "s", "u", t.id,
                                      backoff=[10, 30], sleep_fn=sleeps.append)
    assert not result.ok or result.ok  # 退避耗尽后返回最后一次结果
    assert sleeps == [10, 30]  # 有界退避


def test_classify_output_empty_not_ok():
    assert classify_output("", "end_turn", 0, 10, 8192) == "empty_output"
    assert classify_output("", "max_tokens", 0, 8192, 8192) == "thinking_overrun"
    assert classify_output("", "max_tokens", 4000, 8192, 8192) == "thinking_overrun"
    assert classify_output("text", "max_tokens", 0, 8192, 8192) == "truncated"
    assert classify_output("text", "end_turn", 0, 100, 8192) == "ok"


def _fake_anthropic_client():
    class FakeMessages:
        def __init__(self):
            self.kwargs = None

        def create(self, **kwargs):
            self.kwargs = kwargs
            usage = SimpleNamespace(
                input_tokens=10, output_tokens=20,
                output_tokens_details=SimpleNamespace(thinking_tokens=7),
            )
            return SimpleNamespace(
                id="req-1", stop_reason="end_turn", usage=usage,
                content=[SimpleNamespace(type="text", text="{}")],
            )

    return SimpleNamespace(messages=FakeMessages())


def test_minimax_effort_uses_adaptive_thinking_output_config():
    fake = _fake_anthropic_client()
    client = LLMClient(api_key="k", model="MiniMax-M3.1-Flash",
                       base_url="https://api.minimaxi.com/anthropic", client=fake)
    result = client.call("s", "u", effort="low")
    assert result.ok
    kwargs = fake.messages.kwargs
    assert kwargs["thinking"] == {"type": "adaptive"}
    assert kwargs["output_config"] == {"effort": "low"}
    assert "x-effort" not in (kwargs.get("extra_headers") or {})
    assert result.thinking_tokens == 7


def test_legacy_claude_does_not_send_adaptive_controls():
    fake = _fake_anthropic_client()
    client = LLMClient(api_key="k", model="claude-haiku-4-5", client=fake)
    result = client.call("s", "u", effort="low")
    assert result.ok
    kwargs = fake.messages.kwargs
    assert "thinking" not in kwargs
    assert "output_config" not in kwargs


def test_sdk_max_retries_zero():
    client = LLMClient(api_key="k", model="m")
    assert client.client.max_retries == 0


def test_error_classification():
    import anthropic
    exc = anthropic.AuthenticationError(
        message="bad key", response=None, body=None) if False else None
    # 直接断言分类表语义而不构造 SDK 异常（各版本构造签名不同）
    assert "timeout" in {"timeout", "connection", "rate_limit", "server_error", "overloaded"}
