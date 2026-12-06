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


# ---------- 周报源多样性保底 ----------
def test_weekly_source_diversity_guarantee(client, db):
    """小社区低分线程凭保底进 deep_stories；高分大源不丢席位。"""
    import json as _json
    from datetime import datetime as _dt, timezone as _tz
    from app.db.models import Source
    from app.reports.weekly import generate_weekly, week_window

    now = _dt.now(_tz.utc)
    iso = now.isocalendar()
    week_key = f"{iso[0]}-W{iso[1]:02d}"
    start, _end = week_window(week_key)

    def mk(subject, subsource, rel, base, msgs=1):
        t = Thread(community="linux", root_message_id=f"<r-{subject[:14]}>", subject_norm=subject,
                   started_at=start, last_activity_at=start,
                   domain_tags_json=_json.dumps(["riscv"]),
                   relevance_score=rel, base_score=base, status="analyzed",
                   trend_class="exploring")
        db.add(t)
        db.commit()
        db.add(RawMessage(message_id=f"<m-{t.id}@x>", canonical_key=f"ckw-{t.id}",
                          thread_id=t.id, community="linux", subject_norm=subject,
                          sender_email="d@x.com", sender_name="D", subject_raw=subject,
                          sent_at=start, body_raw=f"body of {subject} with enough length for extraction",
                          source_url="https://x.com/m",
                          source_ids_json=_json.dumps([subsource])))
        db.add(Story(thread_id=t.id, status="completed", title=subject[:30],
                     pain_point="p", solution="s", trend_class="exploring",
                     positions_json="[]", embedded_significance="sig"))
        db.commit()
        return t

    # 源登记（enabled）：linux:mm 与 linux:nuttx
    for key in ("linux:mm", "linux:nuttx"):
        if not db.scalar(__import__("sqlalchemy").select(Source).where(Source.subsource_key == key)):
            db.add(Source(community="linux", subsource_key=key, display_name=key, enabled=True, phase2=False))
        else:
            db.query(Source).filter(Source.subsource_key == key).update({"enabled": True})
    db.commit()

    # 9 个 mm 高分线程（占满传统 Top-8）+ 1 个 nuttx 低分线程
    for i in range(9):
        mk(f"mm hot thread {i}", "linux:mm", rel=0.9, base=5.0, msgs=20)
    nuttx = mk("nuttx small but relevant", "linux:nuttx", rel=0.5, base=1.0, msgs=2)

    report = generate_weekly(db, week_key)
    deep = report["deep_stories"]
    nuttx_items = [it for it in deep if it["thread_id"] == nuttx.id]
    assert len(nuttx_items) == 1, "nuttx 低分线程应凭多样性保底进榜"
    assert nuttx_items[0].get("diversity_pick") is True
    mm_count = sum(1 for it in deep if it["thread_id"] != nuttx.id)
    assert mm_count >= 7, "高分 mm 线程的主体席位不受保底挤压"


# ---------- 降噪门控跳过不得永久挡住自动分析 ----------

def test_noise_skip_placeholder_does_not_block_reanalysis(client, db):
    """门控跳过占位（模型从未被调用）不算"分析过"。

    否则线程一旦被降噪误杀，占位故事会把它永久挡在自动分析候选之外——
    降噪解除后也永远不会被分析。
    """
    from app.db.models import NOISE_SKIP_REASON
    t = _make_thread(db, "qemu: released from noise", relevance=0.6, base=3.0)
    # 历史数据形态：门控跳过曾被记成 failed + noise_filtered
    db.add(Story(thread_id=t.id, status="failed", fail_reason=NOISE_SKIP_REASON,
                 title=""))
    db.commit()

    pending_ids = [x.id for x in pending_analysis_threads(db)]
    assert t.id in pending_ids, "降噪跳过占位不得挡住自动分析候选"

    # 新形态：skipped 状态同样不算分析过
    db.query(Story).filter_by(thread_id=t.id).update(
        {"status": "skipped", "fail_reason": NOISE_SKIP_REASON})
    db.commit()
    pending_ids = [x.id for x in pending_analysis_threads(db)]
    assert t.id in pending_ids, "skipped 占位不得挡住自动分析候选"


def test_real_analysis_failure_still_blocks_auto_retry(client, db):
    """真正的分析失败仍走手动重试通道——不在每个采集周期重复烧 token。"""
    t = _make_thread(db, "qemu: genuinely failed analysis", relevance=0.6, base=3.0)
    db.add(Story(thread_id=t.id, status="failed", fail_reason="parse_error", title=""))
    db.commit()
    pending_ids = [x.id for x in pending_analysis_threads(db)]
    assert t.id not in pending_ids, "真实失败不应进入自动重试候选"


def test_still_filtered_thread_does_not_consume_batch_slot(client, db):
    """仍被降噪过滤的线程不占自动批次名额（门控会跳过，纯浪费调度）。"""
    t = _make_thread(db, "qemu: still noise filtered", relevance=0.6, base=3.0)
    t.status = "filtered"
    db.commit()
    pending_ids = [x.id for x in pending_analysis_threads(db)]
    assert t.id not in pending_ids
