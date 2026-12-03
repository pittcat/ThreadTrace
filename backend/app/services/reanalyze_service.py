"""mock 分析产物修复：用真实模型批量重跑被污染的故事。

纪律：
- 绝不自动触发：只能由 API 用户显式 confirm 后启动（模型调用有成本）。
- mock 模式下禁止"修复"——否则只会再次写入 mock，造成假修复。
- 后台任务为进程内状态；单机单用户部署形态足够，重启后状态不持久。
"""
import logging
import threading
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.provenance import (client_is_mock, mock_mode_enabled,
                                     story_is_mock_derived)
from app.db.base import SessionLocal
from app.db.models import Story, Thread
from app.services.analyze_service import analyze_thread_by_id, make_client

logger = logging.getLogger(__name__)

MAX_BATCH_LIMIT = 500
_jobs: dict[str, dict] = {}
_jobs_guard = threading.Lock()


def mock_derived_stories(db: Session) -> list[Story]:
    """按最近活跃优先返回 mock 污染 story。"""
    rows = db.scalars(
        select(Story)
        .join(Thread, Story.thread_id == Thread.id)
        .order_by(Thread.last_activity_at.desc())
    ).all()
    return [s for s in rows if story_is_mock_derived(db, s)]


def reanalyze_mock_stories(db: Session, limit: int = 20, client=None,
                           progress=None) -> dict:
    """同步重跑至多 limit 条 mock story。测试可注入 client。

    返回逐条结果；单条失败不中断批次。异常只记录类型，避免把供应商错误正文
    （可能含敏感头信息）带入任务状态。
    """
    if limit < 1 or limit > MAX_BATCH_LIMIT:
        raise ValueError(f"limit must be 1..{MAX_BATCH_LIMIT}")
    if mock_mode_enabled():
        raise ValueError("mock_mode_active")
    client = client or make_client(db)
    if client is None:
        raise ValueError("auth_config")
    if client_is_mock(client):
        raise ValueError("mock_client_not_allowed")

    candidates = mock_derived_stories(db)
    selected = candidates[:limit]
    results = []
    for story in selected:
        thread_id = story.thread_id
        item = {"thread_id": thread_id, "story_id": story.id}
        try:
            updated = analyze_thread_by_id(db, thread_id, client=client)
            item.update({
                "status": updated.status,
                "fail_reason": updated.fail_reason or "",
                "ok": updated.status == "completed" and not story_is_mock_derived(db, updated),
            })
        except Exception as exc:  # 单条异常不中断批次；错误细节不进任务状态
            db.rollback()
            logger.exception("reanalyze thread %s crashed", thread_id)
            item.update({"status": "error", "fail_reason": type(exc).__name__, "ok": False})
        results.append(item)
        if progress:
            progress(len(results), len(selected), item)
    return {
        "candidates": len(candidates),
        "processed": len(selected),
        "succeeded": sum(1 for r in results if r.get("ok")),
        "failed": sum(1 for r in results if not r.get("ok")),
        "results": results,
    }


def _set_job(job_id: str, **updates) -> None:
    with _jobs_guard:
        if job_id in _jobs:
            _jobs[job_id].update(updates)


def _snapshot_job(job_id: str) -> dict:
    with _jobs_guard:
        return dict(_jobs[job_id])


def get_reanalyze_job(job_id: str) -> dict | None:
    with _jobs_guard:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def _regenerate_current_reports(db: Session) -> None:
    """批次结束后刷新当前三报（本地确定性生成，无额外模型调用）。"""
    from app.reports.daily import generate_daily
    from app.reports.monthly import generate_monthly
    from app.reports.weekly import generate_weekly
    now = datetime.now(timezone.utc)
    iso = now.isocalendar()
    for kind, key, fn in (
        ("daily", now.strftime("%Y-%m-%d"), generate_daily),
        ("weekly", f"{iso[0]}-W{iso[1]:02d}", generate_weekly),
        ("monthly", now.strftime("%Y-%m"), generate_monthly),
    ):
        try:
            fn(db, key)
        except Exception:
            logger.exception("post-reanalyze %s report regeneration failed", kind)


def start_reanalyze_job(limit: int = 20, regenerate_reports: bool = True) -> dict:
    """启动进程内后台批次。调用方负责在 API 层做 confirm/auth 预检。"""
    if limit < 1 or limit > MAX_BATCH_LIMIT:
        raise ValueError(f"limit must be 1..{MAX_BATCH_LIMIT}")
    job_id = str(uuid.uuid4())
    with _jobs_guard:
        _jobs[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "total": 0,
            "completed": 0,
            "succeeded": 0,
            "failed": 0,
            "candidates": 0,
            "results": [],
            "error": "",
            "ephemeral": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    def runner() -> None:
        session = SessionLocal()
        _set_job(job_id, status="running")
        try:
            planned = min(len(mock_derived_stories(session)), limit)
            _set_job(job_id, total=planned)

            def progress(done: int, total: int, item: dict) -> None:
                with _jobs_guard:
                    job = _jobs.get(job_id)
                    if not job:
                        return
                    results = list(job.get("results", []))[-99:] + [item]
                    job.update({
                        "total": total,
                        "completed": done,
                        "succeeded": sum(1 for r in results if r.get("ok")),
                        "failed": sum(1 for r in results if not r.get("ok")),
                        "results": results,
                        "current_thread_id": item.get("thread_id"),
                    })

            outcome = reanalyze_mock_stories(session, limit=limit, progress=progress)
            if regenerate_reports:
                _regenerate_current_reports(session)
            _set_job(
                job_id,
                status="done",
                total=outcome["processed"],
                completed=outcome["processed"],
                succeeded=outcome["succeeded"],
                failed=outcome["failed"],
                candidates=outcome["candidates"],
                results=outcome["results"][-100:],
                finished_at=datetime.now(timezone.utc).isoformat(),
            )
        except ValueError as exc:
            session.rollback()
            _set_job(job_id, status="failed", error=str(exc),
                     finished_at=datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            session.rollback()
            logger.exception("reanalyze job %s crashed", job_id)
            _set_job(job_id, status="failed", error=type(exc).__name__,
                     finished_at=datetime.now(timezone.utc).isoformat())
        finally:
            session.close()

    threading.Thread(target=runner, daemon=True).start()
    return _snapshot_job(job_id)
