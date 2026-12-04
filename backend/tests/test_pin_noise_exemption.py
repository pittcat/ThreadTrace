"""钉住降噪豁免（REQ-D4）持久化 + 手动分析绕过门控的回归测试。

Bug 背景：钉住端点只做一次性救援（status→pending），下一轮全量重算
classify_noise 仍命中 → 状态打回 filtered，relevance_gate 持续 noise_filtered，
用户钉住/手动重试均无效。
"""
import json
from datetime import datetime, timedelta, timezone

from app.analysis.mock import MockLLMClient
from app.db.models import NoiseEntry, Pin, RawMessage, Thread
from app.scoring.service import rescore_threads
from app.services.analyze_service import analyze_thread_by_id

NOW = datetime.now(timezone.utc)


def _make_noise_thread(db, subject="linux-next: build warning resolved"):
    """linux-next 例行帖：规则型噪音（与分数无关，稳定命中 linux_next_routine）。"""
    t = Thread(community="linux", root_message_id=f"<root-{subject[:16]}>",
               subject_norm=subject,
               started_at=NOW - timedelta(days=1), last_activity_at=NOW,
               domain_tags_json=json.dumps(["linux"]),
               relevance_score=0.0, base_score=0.0, status="pending")
    db.add(t)
    db.commit()
    db.add(RawMessage(message_id=f"<m-{t.id}@test>", canonical_key=f"ck-{t.id}",
                      thread_id=t.id, community="linux", subject_norm=subject,
                      sender_email="dev@example.com", sender_name="Dev",
                      subject_raw=subject, sent_at=NOW - timedelta(hours=5),
                      body_raw="routine build warning notice body content for context",
                      source_url="https://example.com/m1",
                      source_ids_json=json.dumps(["linux:mm"])))
    db.commit()
    return t


def test_noise_thread_gets_filtered_without_pin(client, db):
    """对照组：未钉住的噪音线程正常被过滤（修复不能破坏降噪本身）。"""
    t = _make_noise_thread(db)
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"
    assert db.query(NoiseEntry).filter_by(thread_id=t.id).count() == 1


def test_pin_exempts_filtering_across_rescore(client, db):
    """核心回归：钉住后历经多轮全量重算仍不被过滤（REQ-D4）。"""
    t = _make_noise_thread(db)
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"  # 先确认会被过滤

    resp = client.post("/api/pins", json={"thread_id": t.id})
    assert resp.status_code == 200

    # 模拟多轮采集后的全量重算——修复前这里会打回 filtered
    rescore_threads(db)
    rescore_threads(db)
    db.refresh(t)
    assert t.status != "filtered"
    assert db.query(NoiseEntry).filter_by(thread_id=t.id).count() == 0


def test_unpin_refilters_on_rescore(client, db):
    """取消钉住后豁免消失，下一轮重算重新过滤。"""
    t = _make_noise_thread(db)
    client.post("/api/pins", json={"thread_id": t.id})
    rescore_threads(db)
    db.refresh(t)
    assert t.status != "filtered"

    resp = client.delete(f"/api/pins/{t.id}")  # 端点内部自带 rescore
    assert resp.status_code == 200
    db.refresh(t)
    assert t.status == "filtered"


def test_manual_analyze_bypasses_noise_gate(client, db):
    """手动触发=用户明确同意消耗：filtered 线程也可分析。"""
    t = _make_noise_thread(db)
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"

    story = analyze_thread_by_id(db, t.id, client=MockLLMClient(), bypass_noise_gate=True)
    assert story.status == "completed", f"manual bypass should analyze, got {story.fail_reason}"


def test_auto_path_still_respects_noise_gate(client, db):
    """自动批次保持成本控制：无 bypass 时 filtered 线程仍被门控。"""
    t = _make_noise_thread(db)
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"

    story = analyze_thread_by_id(db, t.id, client=MockLLMClient())  # 无 bypass
    assert story.fail_reason == "noise_filtered"
