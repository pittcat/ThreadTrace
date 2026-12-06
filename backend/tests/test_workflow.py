"""IT-07/IT-08/IT-09 + UT-09 幂等 + 月报迁移矩阵集成验证。"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import NoiseEntry, Pin, RawMessage, Story, Term, Thread
from app.reports.daily import generate_daily
from app.reports.monthly import generate_monthly, replay_trend_at
from app.reports.weekly import generate_weekly
from app.scoring.service import rescore_threads

NOW = datetime.now(timezone.utc)


def _make_thread(db, subject="riscv: vector crypto accel", community="linux",
                 subsource="linux:riscv", tag_hits=None, base=None):
    t = Thread(community=community, root_message_id=f"<root-{subject[:20]}>", subject_norm=subject,
               started_at=NOW - timedelta(days=2), last_activity_at=NOW,
               domain_tags_json=json.dumps(tag_hits or ["riscv"]),
               base_score=base if base is not None else 5.0, status="pending")
    db.add(t)
    db.commit()
    msg = RawMessage(message_id=f"<{t.id}@test>", canonical_key=f"ck-{t.id}",
                     thread_id=t.id, community=community,
                     subject_norm=subject,
                     sender_email="dev@example.com", sender_name="Dev",
                     subject_raw=subject, sent_at=NOW - timedelta(hours=20),
                     body_raw=f"discussion about {subject} riscv support",
                     source_url="https://example.com/m1",
                     source_ids_json=json.dumps([subsource]))
    db.add(msg)
    db.commit()
    return t


def _make_story(db, thread, title="测试故事"):
    s = Story(thread_id=thread.id, status="completed", title=title,
              pain_point="p", solution="s", trend_class="exploring",
              positions_json="[]", embedded_significance="sig")
    db.add(s)
    db.commit()
    return s


# ---------- IT-07：输出偏好与权重调整即时生效 ----------
def test_it07_weight_change_rescores_immediately(client, db):
    t = _make_thread(db)
    _make_story(db, t)
    rescore_threads(db)
    db.refresh(t)
    before = t.relevance_score
    # 保存前断言排序基线存在
    assert before > 0
    # riscv 权重 8→1（降低兴趣）
    client.put("/api/settings/weights", json={"interest_tags": {"riscv": 1}})
    db.refresh(t)
    after_low = t.relevance_score
    # riscv 权重拉到 10（提高兴趣）
    client.put("/api/settings/weights", json={"interest_tags": {"riscv": 10}})
    db.refresh(t)
    after_high = t.relevance_score
    assert after_low < after_high  # 排序分即时变化——IT-07 核心断言


def test_it07b_term_review_state_machine(client, db):
    """术语 auto_draft → reviewed 状态机合法迁移断言（IT-07 复核分支）。"""
    t = _make_thread(db)
    term = Term(term="cswitch", difficulty="medium", brief="b",
                first_seen_thread_id=t.id, status="auto_draft")
    db.add(term)
    db.commit()
    resp = client.post(f"/api/terms/{term.id}/review", json={"brief": "修订后的解释"})
    assert resp.json()["status"] == "reviewed"
    db.refresh(term)
    assert term.status == "reviewed" and term.brief == "修订后的解释"
    # 重复复核 → 非法迁移被拒
    resp2 = client.post(f"/api/terms/{term.id}/review", json={})
    assert resp2.status_code == 400


# ---------- IT-08：钉住豁免降噪 ----------
def test_it08_pin_exempts_noise_filtering(client, db):
    t = _make_thread(db, subject="fix typo in comment", base=-3.0)
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"
    assert db.scalar(select(NoiseEntry).where(NoiseEntry.thread_id == t.id)) is not None
    # 钉住 → 立即豁免
    client.post("/api/pins", json={"thread_id": t.id, "note": "想跟"})
    db.refresh(t)
    assert t.status != "filtered"
    assert db.scalar(select(NoiseEntry).where(NoiseEntry.thread_id == t.id)) is None
    pins = client.get("/api/pins").json()["pins"]
    assert len(pins) == 1 and pins[0]["note"] == "想跟"
    # 移出 → 回到过滤（重算后）
    client.delete(f"/api/pins/{t.id}")
    db.refresh(t)
    assert t.status == "filtered"


# ---------- UT-09：重采重复率为 0（指纹幂等） ----------
def test_ut09_recollect_idempotent(client, db):
    t1 = _make_thread(db)
    # 同一 message-id 重复插入尝试
    dup = RawMessage(message_id=f"<{t1.id}@test>", canonical_key=f"ck-{t1.id}",
                     thread_id=t1.id, community="linux",
                     subject_norm="dup",
                     sender_email="dev@example.com", subject_raw="dup",
                     sent_at=NOW, body_raw="dup", source_url="https://example.com/m1")
    db.add(dup)
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        db.commit()  # UNIQUE(message_id) 拒重——UT-09 数据库层断言
    db.rollback()


# ---------- IT-09 月报：迁移矩阵重放 ----------
def test_it09_replay_classification_deterministic(db):
    """给定同一消息集与 cutoff，重放分类必须确定性一致。"""
    t = _make_thread(db)
    msgs = [{"sender_email": "daniel@iogearbox.net", "body": "applied to bpf-next",
             "sent_at": NOW - timedelta(days=5)}]
    maintainers = {"daniel@iogearbox.net"}
    cutoff = NOW
    r1 = replay_trend_at(msgs, maintainers, [], cutoff)
    r2 = replay_trend_at(msgs, maintainers, [], cutoff)
    assert r1 == r2 and r1 == "landing"
    # cutoff 之前无消息 → None（该周无快照）
    assert replay_trend_at(msgs, maintainers, [], NOW - timedelta(days=10)) is None


def test_it09_monthly_report_structure(db):
    """月报八栏目结构齐全 + 重建值标注（AR-13）。"""
    month_key = NOW.strftime("%Y-%m")
    t = _make_thread(db)
    _make_story(db, t)
    content = generate_monthly(db, month_key)
    for key in ("numbers", "migration_matrix", "landing_rhythm", "tracking_arcs",
                "noise_retrospective", "term_maturation", "watchlist", "selection"):
        assert key in content, f"missing section {key}"
    assert content["kind"] == "monthly"
    assert content["numbers"]["threads_active"] >= 1
    # AR-13：迁移矩阵方法论标注
    assert "重建" in content["migration_matrix"]["methodology"]
    for seq in content["migration_matrix"]["sequences"]:
        assert seq["reconstructed"] is True
    # CQ-08 可复现性：同月重生成，迁移矩阵一致
    content2 = generate_monthly(db, month_key)
    assert [s["thread_id"] for s in content2["migration_matrix"]["sequences"]] == \
           [s["thread_id"] for s in content["migration_matrix"]["sequences"]]


def test_it09_noise_retrospective_flags_rule_name(db):
    """降噪复盘：误杀嫌疑必须挂规则名（REQ-B4 延伸至月报）。"""
    month_start = NOW.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    t = _make_thread(db, subject="fix typo trivial")
    t.base_score = -3.0
    db.commit()
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"
    # 注入月内的维护者正向证据消息
    msg = RawMessage(message_id=f"<ev{t.id}@test>", canonical_key=f"ev-{t.id}",
                     thread_id=t.id, community="linux",
                     subject_norm=t.subject_norm,
                     sender_email="daniel@iogearbox.net", sender_name="Daniel",
                     subject_raw=t.subject_norm, sent_at=NOW,
                     body_raw="looks good to me, applied", source_url="https://example.com/m2")
    db.add(msg)
    db.commit()
    content = generate_monthly(db, NOW.strftime("%Y-%m"))
    retro = content["noise_retrospective"]
    suspects = [r for r in retro if r["thread_id"] == t.id]
    assert suspects, "误杀嫌疑应被捕获"
    assert suspects[0]["rule_name"] in ("trivial_cleanup", "below_threshold")
    assert suspects[0]["classification"] in ("wrong_at_filter_time", "evidence_evolved")


def test_reports_api_endpoints(client, db):
    month_key = NOW.strftime("%Y-%m")
    resp = client.post(f"/api/reports/monthly/{month_key}/generate")
    assert resp.status_code == 200
    assert resp.json()["kind"] == "monthly"
    got = client.get(f"/api/reports/monthly/{month_key}")
    assert got.status_code == 200
    assert client.get("/api/reports/monthly/1999-01").status_code == 404
    lst = client.get("/api/reports").json()["reports"]
    assert any(r["kind"] == "monthly" and r["period_key"] == month_key for r in lst)
    # 周报端点
    iso = NOW.isocalendar()
    week_key = f"{iso[0]}-W{iso[1]:02d}"
    client.post(f"/api/reports/weekly/{week_key}/generate")
    assert client.get(f"/api/reports/weekly/{week_key}").status_code == 200


# ---------- IT-10：日报降噪透明（噪声线程不是"分析失败"卡片） ----------

def _make_noise_thread(db, subject="upstream topic with no configured keyword"):
    """一个会被噪声规则拦下的线程（基础分 0 → below_threshold）。"""
    t = Thread(community="linux", root_message_id=f"<root-noise-{subject[:12]}>",
               subject_norm=subject, started_at=NOW - timedelta(days=2),
               last_activity_at=NOW, domain_tags_json=json.dumps([]),
               base_score=0.0, status="pending")
    db.add(t)
    db.commit()
    db.add(RawMessage(message_id=f"<mn-{t.id}@test>", canonical_key=f"ckn-{t.id}",
                      thread_id=t.id, community="linux", subject_norm=subject,
                      sender_email="dev@example.com", sender_name="Dev",
                      subject_raw=subject, sent_at=NOW - timedelta(hours=20),
                      body_raw="plain body text without any configured domain keyword",
                      source_url="https://example.com/m1",
                      source_ids_json=json.dumps(["linux:mm"])))
    db.commit()
    return t


def _make_gate_skip_story(db, thread):
    """模拟 relevance_gate 跳过留下的占位故事：未消耗模型调用。"""
    story = Story(thread_id=thread.id, status="failed", fail_reason="noise_filtered",
                  title="")
    db.add(story)
    db.commit()
    return story


def test_it10_daily_report_excludes_noise_threads_with_rule_names(client, db):
    """降噪线程不得以"分析失败"卡片出现在日报；降噪说明必须带规则名（REQ-B4）。"""
    t = _make_noise_thread(db)
    _make_gate_skip_story(db, t)
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"

    date = NOW.strftime("%Y-%m-%d")
    resp = client.post(f"/api/reports/daily/{date}/generate")
    assert resp.status_code == 200
    content = resp.json()
    # 降噪线程不进故事清单
    assert all(s.get("thread_id") != t.id for s in content["stories"])
    # 降噪说明带规则名
    assert content["noise_stats"]["total"] >= 1
    assert "below_threshold" in content["noise_stats"]["by_rule"]
    entry = next(n for n in content["noise_entries"] if n["thread_id"] == t.id)
    assert entry["rule_name"] == "below_threshold"


def test_it10_live_daily_report_excludes_noise_threads(client, db):
    """实时组装路径（无预生成报告时）必须与持久化路径同构：噪声线程不进清单。"""
    t = _make_noise_thread(db)
    _make_gate_skip_story(db, t)
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"

    date = NOW.strftime("%Y-%m-%d")
    resp = client.get(f"/api/reports/daily/{date}")
    assert resp.status_code == 200
    content = resp.json()
    assert content["generated"] == "live"
    assert all(s.get("thread_id") != t.id for s in content["stories"])
    assert content["noise_stats"]["total"] >= 1
    assert "below_threshold" in content["noise_stats"]["by_rule"]


def test_it10_noise_gate_skip_is_not_analysis_failure(client, db):
    """门控跳过必须记 skipped 而非 failed——跳过不是失败（记账口径）。

    修 bug 前：模型从未被调用，却记成 status=failed / fail_reason=noise_filtered，
    日报显示"⚠ 分析失败"，月报分析成功率被跳过量拉低。
    """
    from app.analysis.mock import MockLLMClient
    from app.services.analyze_service import analyze_thread_by_id

    t = _make_noise_thread(db)
    rescore_threads(db)
    db.refresh(t)
    assert t.status == "filtered"

    story = analyze_thread_by_id(db, t.id, client=MockLLMClient())  # 无 bypass
    assert story.status == "skipped", f"门控跳过应记 skipped，实际 {story.status}"
    assert story.fail_reason == "noise_filtered"

    # 月报口径：跳过不计入失败数，另计跳过数
    month_key = NOW.strftime("%Y-%m")
    report = generate_monthly(db, month_key)
    assert report["numbers"]["stories_failed"] == 0
    assert report["numbers"]["stories_noise_skipped"] >= 1
