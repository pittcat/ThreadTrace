"""mock 分析产物隔离：报告不得把 TT_MOCK_LLM 演示输出当正式分析。"""
import json
from datetime import datetime, timedelta, timezone

from app.analysis.llm_client import CallResult
from app.analysis.provenance import story_needs_real_reanalysis
from app.db.models import AnalysisRun, RawMessage, Story, Thread
from app.reports.daily import generate_daily
from app.reports.monthly import generate_monthly
from app.reports.weekly import generate_weekly
from app.services.reanalyze_service import mock_derived_stories, reanalyze_mock_stories

NOW = datetime.now(timezone.utc)


def _make_thread(db, subject="mm/slub: copy requested size"):
    t = Thread(
        community="linux", subject_norm=subject,
        root_message_id=f"<root-{subject[:12]}@test>",
        started_at=NOW - timedelta(days=1), last_activity_at=NOW,
        message_count=1, base_score=5.0, status="analyzed",
    )
    db.add(t)
    db.flush()
    msg = RawMessage(
        message_id=f"<m{t.id}@test>", canonical_key=f"ck-{t.id}-{subject[:6]}",
        thread_id=t.id, community="linux", subject_norm=subject, subject_raw=subject,
        sender_email="dev@example.com", sender_name="Dev", sent_at=NOW - timedelta(hours=2),
        body_raw="technical discussion about memory allocation correctness",
        body_text="technical discussion about memory allocation correctness",
        source_url="https://example.com/m", source_ids_json='["linux:mm"]',
    )
    db.add(msg)
    db.commit()
    return t


def _add_story(db, thread, *, mock=True, title=None):
    endpoint = "mock-deterministic-v4@" if mock else "real-model@https://llm.example.test"
    run = AnalysisRun(thread_id=thread.id, input_hash=f"h-{thread.id}-{endpoint}",
                      model_endpoint=endpoint, status="success")
    db.add(run)
    db.flush()
    story = Story(
        thread_id=thread.id, status="completed",
        title=title or thread.subject_norm,
        pain_point="【mock 派生】痛点" if mock else "真实痛点",
        solution="【mock 派生】方案" if mock else "真实方案",
        embedded_significance="【mock 派生】意义" if mock else "真实嵌入式意义",
        trend_class="exploring", lifecycle_stage="vN_review",
        analysis_run_id=run.id,
    )
    db.add(story)
    db.commit()
    return story


def test_generated_reports_exclude_mock_stories(db, monkeypatch):
    monkeypatch.delenv("TT_MOCK_LLM", raising=False)
    mock_t = _make_thread(db, "mock story subject")
    real_t = _make_thread(db, "real story subject")
    _add_story(db, mock_t, mock=True, title="mock title")
    _add_story(db, real_t, mock=False, title="real title")

    date = NOW.strftime("%Y-%m")
    iso = NOW.isocalendar()
    week = f"{iso[0]}-W{iso[1]:02d}"
    daily = generate_daily(db, NOW.strftime("%Y-%m-%d"))
    weekly = generate_weekly(db, week)
    monthly = generate_monthly(db, date)

    assert [s["title"] for s in daily["stories"]] == ["real title"]
    assert daily["mock_excluded_count"] == 1
    assert "mock title" not in [s["title"] for s in weekly["deep_stories"]]
    assert weekly["mock_excluded_count"] == 1
    assert "mock title" not in [s["title"] for s in monthly["selection"]]
    assert monthly["mock_excluded_count"] == 1
    assert monthly["numbers"]["stories_mock_excluded"] == 1


def test_mock_mode_explicitly_enabled_keeps_demo_stories_reportable(db, monkeypatch):
    monkeypatch.setenv("TT_MOCK_LLM", "1")
    mock_t = _make_thread(db, "demo mock subject")
    _add_story(db, mock_t, mock=True, title="demo mock")
    daily = generate_daily(db, NOW.strftime("%Y-%m-%d"))
    assert "demo mock" in [s["title"] for s in daily["stories"]]


def test_story_detail_marks_mock_for_real_reanalysis(client, db, monkeypatch):
    monkeypatch.delenv("TT_MOCK_LLM", raising=False)
    t = _make_thread(db)
    story = _add_story(db, t, mock=True)
    assert story_needs_real_reanalysis(db, story)
    data = client.get(f"/api/stories/{story.id}").json()
    assert data["analysis_source"] == "mock"
    assert data["mock_derived"] is True
    assert data["needs_real_reanalysis"] is True
    assert data["pain_point"] == ""
    assert data["solution"] == ""
    assert data["embedded_significance"] == ""
    assert data["quarantine_notice"] == "mock_derived_hidden_until_real_reanalysis"


class RealishLLM:
    model = "real-test-model"

    def call(self, system, user, effort="high"):
        payload = {
            "title": "真实重跑标题",
            "pain_point": "真实痛点",
            "solution": "真实方案",
            "positions": [],
            "embedded_significance": "真实嵌入式意义",
            "trend_class": "exploring",
            "lifecycle_stage": "vN_review",
            "terms": [],
            "message_refs": [],
        }
        return CallResult(status="ok", content=json.dumps(payload, ensure_ascii=False),
                          output_tokens=100, stop_reason="end_turn", request_id="real-req")


def test_reanalyze_mock_story_replaces_content_without_duplicating(db, monkeypatch):
    monkeypatch.delenv("TT_MOCK_LLM", raising=False)
    t = _make_thread(db)
    story = _add_story(db, t, mock=True)
    assert len(mock_derived_stories(db)) == 1

    outcome = reanalyze_mock_stories(db, limit=10, client=RealishLLM())

    assert outcome["processed"] == 1
    assert outcome["succeeded"] == 1
    db.refresh(story)
    assert story.id == outcome["results"][0]["story_id"]
    assert story.title == "真实重跑标题"
    assert "【mock 派生】" not in story.pain_point
    assert not story_needs_real_reanalysis(db, story)
    assert len(mock_derived_stories(db)) == 0
    assert db.query(Story).count() == 1


def test_legacy_persisted_daily_report_is_sanitized_on_read(client, db, monkeypatch):
    date = NOW.strftime("%Y-%m-%d")
    mock_t = _make_thread(db, "legacy mock subject")
    real_t = _make_thread(db, "legacy real subject")
    _add_story(db, mock_t, mock=True, title="legacy mock")
    _add_story(db, real_t, mock=False, title="legacy real")
    monkeypatch.setenv("TT_MOCK_LLM", "1")
    generate_daily(db, date)  # 模拟历史污染：生成时允许 mock 入库快照

    monkeypatch.delenv("TT_MOCK_LLM", raising=False)
    data = client.get(f"/api/reports/daily/{date}").json()
    assert "legacy mock" not in [s["title"] for s in data["stories"]]
    assert "legacy real" in [s["title"] for s in data["stories"]]
    assert data["mock_excluded_count"] >= 1


def test_reanalyze_endpoint_requires_confirm(client):
    resp = client.post("/api/analysis/reanalyze-mock", json={"limit": 1, "confirm": False})
    assert resp.status_code == 400
