"""自动分析（采集后链式）：选择逻辑、批次行为、端点与调度挂钩。"""
import json
from datetime import datetime, timedelta, timezone

from app.analysis.mock import MockLLMClient
from app.db.models import RawMessage, Story, Thread
from app.services.autoanalyze_service import (analyze_pending,
                                              pending_analysis_threads)

NOW = datetime.now(timezone.utc)


def _make_thread(db, subject, relevance=0.0, base=0.0, with_story=False):
    t = Thread(community="linux", root_message_id=f"<root-{subject[:20]}>",
               subject_norm=subject,
               started_at=NOW - timedelta(days=1), last_activity_at=NOW,
               domain_tags_json=json.dumps(["riscv"]),
               relevance_score=relevance, base_score=base, status="pending")
    db.add(t)
    db.commit()
    msg = RawMessage(message_id=f"<{t.id}-{subject[:8]}@test>", canonical_key=f"ck-{t.id}-{subject[:8]}",
                     thread_id=t.id, community="linux", subject_norm=subject,
                     sender_email="dev@example.com", sender_name="Dev",
                     subject_raw=subject, sent_at=NOW - timedelta(hours=5),
                     body_raw=f"discussion about {subject} with enough body content for mock extraction lines",
                     source_url="https://example.com/m1",
                     source_ids_json=json.dumps(["linux:qemu"]))
    db.add(msg)
    if with_story:
        db.add(Story(thread_id=t.id, status="completed", title="已有故事",
                     pain_point="p", solution="s", trend_class="exploring",
                     positions_json="[]", embedded_significance="sig"))
    db.commit()
    return t


def test_pending_selects_only_storyless_threads(client, db):
    t_new = _make_thread(db, "qemu: new device model", relevance=0.5, base=3.0)
    _make_thread(db, "mm: already analyzed", relevance=0.9, base=5.0, with_story=True)
    pending = pending_analysis_threads(db)
    ids = [t.id for t in pending]
    assert t_new.id in ids
    assert len(ids) == 1  # 有 story 的线程不进候选


def test_pending_orders_by_value(client, db):
    low = _make_thread(db, "qemu: low value", relevance=0.1, base=0.5)
    high = _make_thread(db, "qemu: high value", relevance=0.8, base=4.0)
    pending = pending_analysis_threads(db)
    assert pending[0].id == high.id
    assert pending[-1].id == low.id


def test_analyze_pending_creates_stories_and_is_idempotent(client, db):
    _make_thread(db, "qemu: nvme performance improvement", relevance=0.6, base=3.0)
    client_mock = MockLLMClient()
    summary = analyze_pending(db, client_mock, limit=10)
    assert summary["processed"] == 1
    assert summary["succeeded"] == 1
    # 第二轮：没有 pending（幂等——不重复烧 token）
    assert pending_analysis_threads(db) == []
    summary2 = analyze_pending(db, client_mock, limit=10)
    assert summary2["processed"] == 0


def test_analyze_pending_endpoint_requires_key(client):
    resp = client.post("/api/analysis/analyze-pending", json={"limit": 5})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "auth_config"


def test_analyze_pending_endpoint_mock_mode(client, monkeypatch):
    monkeypatch.setenv("TT_MOCK_LLM", "1")
    resp = client.post("/api/analysis/analyze-pending", json={"limit": 5})
    assert resp.status_code == 200
    job = resp.json()
    assert job["job_id"]
    status = client.get(f"/api/analysis/analyze-pending/{job['job_id']}").json()
    assert status["job_id"] == job["job_id"]


def test_scheduler_chains_post_collect_analysis(client, db, monkeypatch):
    """collect_job 完成采集后必须调用自动分析入口。"""
    calls = []
    monkeypatch.setattr(
        "app.services.collect_service.collect_all_enabled", lambda db, trigger: [])
    monkeypatch.setattr(
        "app.services.autoanalyze_service.run_post_collect_analysis",
        lambda: calls.append("analyzed") or None)
    from app.collectors.scheduler import collect_job
    collect_job()
    assert calls == ["analyzed"]
