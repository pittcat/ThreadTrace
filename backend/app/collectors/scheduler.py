"""定时采集调度（WP-13）：APScheduler 进程内调度。

设计约束：
- 单机单用户场景，进程内调度足够（§0.3 裁决）——不引入 Celery/Redis。
- 任务幂等：采集层 message_id 去重兜底，重复运行不产生重复消息（RP-04）。
- 单源失败不崩溃整体调度（IT-06 证据 = fetch_runs 失败行）。
- clock 可注入：IT-06 时间压缩模拟 48h 用 mock 时钟验证连续调度。
"""
import logging
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.db.base import SessionLocal

logger = logging.getLogger(__name__)

COLLECT_INTERVAL_MINUTES = 360  # 6 小时一档：日 4 次，礼貌且足够新鲜


def collect_job():
    """调度入口：独立会话，异常不外抛（APScheduler 会吞掉但会断日志链）。

    采集完成后链式自动分析未分析线程（用户裁决：采集闭环必须走到故事层，
    否则新数据永远不会出现在报告里）。分析自带会话管理，此处不共享 db。
    """
    from app.services.collect_service import collect_all_enabled
    db = SessionLocal()
    try:
        results = collect_all_enabled(db, trigger="schedule")
        ok = sum(1 for r in results if "error" not in r)
        logger.info("scheduled collect done: %s/%s sources ok", ok, len(results))
    except Exception:
        logger.exception("scheduled collect crashed")
    finally:
        db.close()
    from app.services.autoanalyze_service import run_post_collect_analysis
    run_post_collect_analysis()


def create_scheduler(interval_minutes: int = COLLECT_INTERVAL_MINUTES,
                     clock=None) -> BackgroundScheduler:
    """构建调度器。clock 注入仅用于测试（IT-06）；生产用默认系统时钟。"""
    scheduler = BackgroundScheduler(
        timezone="UTC",
        **({"clock": clock} if clock else {}),  # type: ignore[arg-type]
    )
    scheduler.add_job(
        collect_job,
        trigger=IntervalTrigger(minutes=interval_minutes),
        id="collect_all",
        name="collect all enabled sources",
        max_instances=1,          # 防重入：上一轮未结束不叠加（AR-09 聚合速率防线）
        coalesce=True,            # 错过的执行合并为一次
        misfire_grace_time=600,
    )
    return scheduler


_scheduler: BackgroundScheduler | None = None


def start_scheduler(interval_minutes: int = COLLECT_INTERVAL_MINUTES) -> BackgroundScheduler:
    """应用启动钩子调用。重复调用安全（幂等）。"""
    global _scheduler
    if _scheduler and _scheduler.running:
        return _scheduler
    _scheduler = create_scheduler(interval_minutes)
    _scheduler.start()
    logger.info("scheduler started, interval=%smin", interval_minutes)
    return _scheduler


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
