"""采集后自动分析（用户裁决 2025-12：采集闭环必须自动走到故事层）。

背景：调度器原本只采集不分析，新源线程入库后永远等手动触发，
报告因无 story 而空——采集自动化只做了一半。

纪律：
- 只选「从未分析过」的线程（无 Story 行）。失败重试走既有手动/重分析通道，
  不在每个采集周期里重复烧 token。
- 价值优先排序：relevance/base 高的先分析——批次中断时高价值已完成。
- relevance_gate 在分析流内部仍生效：被降噪过滤的线程不消耗模型调用（§2.4）。
- 无密钥时整个批次跳过（不写 auth_config 失败行污染线程状态）。
- 批次结束后刷新当前三报（本地确定性生成，无额外模型调用）。
"""
import logging
import threading
import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.db.models import (NOISE_SKIP_REASON, STORY_STATUS_SKIPPED, Story,
                           Thread, is_noise_skip_story)
from app.services.analyze_service import analyze_thread_by_id, make_client

logger = logging.getLogger(__name__)

MAX_BATCH_LIMIT = 500
_jobs: dict[str, dict] = {}
_jobs_guard = threading.Lock()


def pending_analysis_threads(db: Session) -> list[Thread]:
    """从未分析过的线程（无 Story 行），按价值降序。

    降噪门控跳过（模型从未被调用）不算"分析过"——占位故事不能永久挡住线程。
    否则线程一旦被降噪误杀，就再也没有机会进入自动分析候选（历史 failed+
    noise_filtered 占位同样按跳过处理）。
    """
    skip_story_ids = select(Story.thread_id).where(
        or_(
            Story.status == STORY_STATUS_SKIPPED,
            and_(Story.status == "failed",
                 Story.fail_reason == NOISE_SKIP_REASON),
        )
    )
    real_analysis_ids = select(Story.thread_id).where(
        Story.thread_id.not_in(skip_story_ids))
    rows = db.scalars(
        select(Thread)
        .where(Thread.id.not_in(real_analysis_ids))
        # 仍被降噪过滤的线程不占自动批次名额——门控会跳过它们，纯浪费调度
        .where(or_(Thread.status != "filtered", Thread.whitelist_boost.is_(True)))
        .order_by(Thread.relevance_score.desc(),
                  Thread.base_score.desc(),
                  Thread.last_activity_at.desc())
    ).all()
    return list(rows)


def analyze_pending(db: Session, client, limit: int, progress=None) -> dict:
    """同步分析至多 limit 条未分析线程。单条失败不中断批次。"""
    if limit < 1 or limit > MAX_BATCH_LIMIT:
        raise ValueError(f"limit must be 1..{MAX_BATCH_LIMIT}")
    candidates = pending_analysis_threads(db)
    selected = candidates[:limit]
    results = []
    for thread in selected:
        item = {"thread_id": thread.id, "subject": thread.subject_norm[:80]}
        try:
            story = analyze_thread_by_id(db, thread.id, client=client)
            item.update({
                "story_id": story.id,
                "status": story.status,
                "fail_reason": story.fail_reason or "",
                "ok": story.status == "completed",
            })
        except Exception as exc:  # 单条异常不中断批次；错误细节不进任务状态
            db.rollback()
            logger.exception("autoanalyze thread %s crashed", thread.id)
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


def get_analyze_pending_job(job_id: str) -> dict | None:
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
            logger.exception("post-autoanalyze %s report regeneration failed", kind)


def start_analyze_pending_job(limit: int = 100, regenerate_reports: bool = True) -> dict:
    """启动进程内后台批次。调用方负责在 API 层做 auth 预检。"""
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
            client = make_client(session)
            if client is None:
                _set_job(job_id, status="failed", error="auth_config")
                return
            planned = min(len(pending_analysis_threads(session)), limit)
            _set_job(job_id, total=planned, candidates=len(pending_analysis_threads(session)))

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

            summary = analyze_pending(session, client, limit, progress=progress)
            if regenerate_reports:
                _regenerate_current_reports(session)
            _set_job(job_id, status="completed",
                     succeeded=summary["succeeded"], failed=summary["failed"])
        except Exception as exc:
            session.rollback()
            logger.exception("autoanalyze job crashed")
            _set_job(job_id, status="failed", error=type(exc).__name__)
        finally:
            session.close()

    threading.Thread(target=runner, daemon=True).start()
    with _jobs_guard:
        return dict(_jobs[job_id])


def run_post_collect_analysis(limit: int = MAX_BATCH_LIMIT) -> dict | None:
    """调度器采集后的自动分析入口：独立会话，无密钥时整体跳过。

    同步执行（APScheduler 已在工作线程中，max_instances=1 防重入）。
    """
    db = SessionLocal()
    try:
        client = make_client(db)
        if client is None:
            logger.info("post-collect autoanalyze skipped: no api key")
            return None
        pending = pending_analysis_threads(db)
        if not pending:
            logger.info("post-collect autoanalyze: nothing pending")
            return {"candidates": 0, "processed": 0, "succeeded": 0, "failed": 0}
        logger.info("post-collect autoanalyze: %s pending threads", len(pending))
        summary = analyze_pending(db, client, limit)
        _regenerate_current_reports(db)
        logger.info("post-collect autoanalyze done: %s/%s ok",
                    summary["succeeded"], summary["processed"])
        return summary
    except Exception:
        logger.exception("post-collect autoanalyze crashed")
        db.rollback()
        return None
    finally:
        db.close()
