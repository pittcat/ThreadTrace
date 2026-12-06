"""API 路由（WP-03 数据契约 + WP-13..19 扩展）。响应中绝不出现密钥明文（CT-03）。"""
import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.provenance import (mock_mode_enabled, story_analysis_source,
                                     story_needs_real_reanalysis,
                                     story_reportable)
from app.core.config import resolve_credentials
from app.core.crypto import encrypt, scrub
from app.db.base import get_db
from app.db.models import (AnalysisAttempt, AppSetting, FetchRun, ModelCredential,
                           NoiseEntry, Pin, RawMessage, Report, Source, Story,
                           Term, Thread, is_noise_skip_story)
from app.reports.provenance import sanitize_report_content

logger = logging.getLogger(__name__)
router = APIRouter()

DEFAULT_SOURCES = [
    ("linux", "linux:bpf", "eBPF / bpf", False),
    ("linux", "linux:riscv", "RISC-V", False),
    ("linux", "linux:mm", "内存管理 (linux-mm)", False),
    ("linux", "linux:sched", "调度与锁 (tip/sched)", False),
    ("linux", "linux:baremetal", "裸机/嵌入式交叉", False),
    ("llvm", "llvm:project", "LLVM Project（llvm-dev 对应）", False),
    ("llvm", "llvm:clang-frontend", "Clang Frontend（clang-dev 对应）", False),
    ("llvm", "llvm:backend", "Codegen/后端 + lld 关键词", False),
    # 二期源（2026-12 接入实现，上游入口实测确认，见 collect_service.SUBSOURCE_MAP）
    ("linux", "linux:qemu", "QEMU 生态", False),
    ("linux", "linux:uboot", "U-Boot", False),
    ("linux", "linux:zephyr", "Zephyr RTOS", False),
    ("linux", "linux:nuttx", "NuttX", False),
    ("linux", "linux:riscv-eco", "RISC-V 生态", False),
    # 三期源（2026-12，用户指定方向：启动/闪存/反汇编/反编译 + ARM/DT 内核列表）
    ("linux", "linux:barebox", "barebox 引导加载器", False),
    ("linux", "linux:mtd", "MTD 闪存子系统", False),
    ("linux", "linux:buildroot", "Buildroot 镜像构建", False),
    ("linux", "linux:arm-kernel", "ARM SoC/板级移植", False),
    ("linux", "linux:binutils", "GNU Binutils 反汇编", False),
    ("linux", "linux:gdb", "GDB 嵌入式调试器", False),
    ("linux", "linux:devicetree", "Devicetree 硬件描述", False),
    ("bsd", "bsd:freebsd-arm", "FreeBSD ARM 移植", False),
    ("tooling", "tooling:ghidra", "Ghidra 反编译器", False),
]

DEFAULT_ENABLED = {"linux:bpf", "linux:riscv", "linux:mm", "linux:sched", "linux:baremetal"}


def ensure_default_sources(db: Session) -> None:
    for community, key, name, phase2 in DEFAULT_SOURCES:
        row = db.scalar(select(Source).where(Source.subsource_key == key))
        if not row:
            db.add(Source(community=community, subsource_key=key, display_name=name,
                          enabled=(not phase2) and key in DEFAULT_ENABLED, phase2=phase2))
        elif row.display_name != name or row.phase2 != phase2:
            # 登记表元信息随代码演进（如二期源转正）：同步名称与 phase 标记，
            # 不动用户已设置的 enabled 状态
            row.display_name = name
            row.phase2 = phase2
    db.commit()


@router.get("/health")
def health():
    return {"status": "ok"}


# ---------- 设置：源 ----------
@router.get("/settings/sources")
def list_sources(db: Session = Depends(get_db)):
    ensure_default_sources(db)
    rows = db.scalars(select(Source)).all()
    return {"sources": [
        {"id": s.id, "community": s.community, "subsource_key": s.subsource_key,
         "display_name": s.display_name, "enabled": s.enabled, "phase2": s.phase2}
        for s in rows]}


class SourceToggle(BaseModel):
    subsource_key: str
    enabled: bool


@router.put("/settings/sources")
def toggle_source(body: SourceToggle, db: Session = Depends(get_db)):
    src = db.scalar(select(Source).where(Source.subsource_key == body.subsource_key))
    if not src:
        raise HTTPException(404, "source not found")
    if src.phase2 and body.enabled:
        raise HTTPException(400, "phase2 source not available in phase 1")
    src.enabled = body.enabled
    db.commit()
    return {"ok": True}


# ---------- 设置：权重与输出偏好（REQ-B2/E2/I-05） ----------
@router.get("/settings/weights")
def get_weights(db: Session = Depends(get_db)):
    from app.scoring.service import load_weights
    return load_weights(db)


@router.put("/settings/weights")
def put_weights(body: dict, db: Session = Depends(get_db)):
    """保存权重并即时重算（REQ-E2：调整即时生效——IT-07 断言排序变化）。"""
    from app.scoring.service import DEFAULT_WEIGHTS, rescore_threads
    row = db.get(AppSetting, "weights") or AppSetting(key="weights")
    merged = {**DEFAULT_WEIGHTS, **body}
    merged["interest_tags"] = {**DEFAULT_WEIGHTS["interest_tags"],
                               **body.get("interest_tags", {})}
    row.value_json = json.dumps(merged, ensure_ascii=False)
    db.merge(row)
    db.commit()
    rescore_threads(db)  # 即时生效的关键：重算全部线程相关性排序
    return merged


# ---------- 设置：白名单 ----------
@router.get("/settings/whitelist")
def get_whitelist(db: Session = Depends(get_db)):
    row = db.get(AppSetting, "whitelist")
    return {"entries": json.loads(row.value_json) if row else []}


@router.post("/settings/whitelist")
def add_whitelist(body: dict, db: Session = Depends(get_db)):
    entry = (body.get("entry") or "").strip()
    if not entry:
        raise HTTPException(400, "empty entry")
    row = db.get(AppSetting, "whitelist") or AppSetting(key="whitelist", value_json="[]")
    entries = json.loads(row.value_json)
    if entry not in entries:
        entries.append(entry)
    row.value_json = json.dumps(entries)
    db.merge(row)
    db.commit()
    # 白名单命中线程打提升标（豁免降噪）
    _apply_whitelist_boost(db, entries)
    return {"entries": entries}


@router.delete("/settings/whitelist/{entry}")
def del_whitelist(entry: str, db: Session = Depends(get_db)):
    row = db.get(AppSetting, "whitelist")
    entries = json.loads(row.value_json) if row else []
    entries = [e for e in entries if e != entry]
    (row or AppSetting(key="whitelist")).value_json = json.dumps(entries)
    if row:
        db.merge(row)
    db.commit()
    _apply_whitelist_boost(db, entries)
    return {"entries": entries}


def _apply_whitelist_boost(db: Session, entries: list[str]) -> None:
    """白名单命中规则：subsource_key 或 domain tag 命中即提升。重算降噪豁免。"""
    from app.scoring.service import rescore_threads
    threads = db.scalars(select(Thread)).all()
    for t in threads:
        tags = set(json.loads(t.domain_tags_json or "[]"))
        subs = set()
        for m in db.scalars(select(RawMessage).where(RawMessage.thread_id == t.id)).all():
            subs.update(json.loads(m.source_ids_json or "[]"))
        t.whitelist_boost = bool(tags & set(entries)) or bool(subs & set(entries))
    db.commit()
    rescore_threads(db)


# ---------- 设置：模型密钥（双通道 §2.6） ----------
@router.get("/settings/model-key")
def model_key_status(db: Session = Depends(get_db)):
    creds = resolve_credentials(db)
    row = db.query(ModelCredential).order_by(ModelCredential.id.desc()).first()
    return {
        "configured": bool(creds["api_key"]),
        "source": creds["source"],  # ui | env | none
        "base_url": creds["base_url"],
        "model": creds["model"],
        "key_hint": row.key_hint if row and creds["source"] == "ui" else "",
    }


class ModelKeyIn(BaseModel):
    api_key: str
    base_url: str = ""
    model: str = ""


@router.post("/settings/model-key")
def save_model_key(body: ModelKeyIn, db: Session = Depends(get_db)):
    """保存密钥：Fernet 加密入库。保存时做最小化联通性验证（单条短 prompt）。"""
    key = body.api_key.strip()
    if len(key) < 8:
        raise HTTPException(400, "key too short")
    db.query(ModelCredential).delete()
    db.add(ModelCredential(
        encrypted_key=encrypt(key),
        base_url=body.base_url.strip(), model_name=body.model.strip(),
        key_hint=f"…{key[-4:]}"))
    db.commit()
    logger.info("model key updated via UI: %s", scrub(f"hint=…{key[-4:]}"))
    verify = _verify_connectivity(db)
    return {"ok": True, "source": "ui", "verification": verify}


def _verify_connectivity(db: Session) -> dict:
    """保存后联通性验证：单条短 prompt，只回状态不回内容（错误脱敏）。

    TT_SKIP_KEY_VERIFY=1 跳过真实调用（测试/离线回放环境）。"""
    import os
    if os.environ.get("TT_SKIP_KEY_VERIFY") == "1":
        return {"verified": None, "skipped": True}
    from app.services.analyze_service import make_client
    client = make_client(db)
    if client is None:
        return {"verified": False, "error_class": "auth_config"}
    try:
        result = client.call("You are a connectivity probe.", "reply with the single word: ok",
                             effort="low")
        if result.ok:
            return {"verified": True}
        return {"verified": False, "error_class": result.error_class or result.status}
    except Exception as exc:  # 防御：异常消息可能回显 header，只回类别
        from app.analysis.llm_client import classify_error
        return {"verified": False, "error_class": classify_error(exc)}


@router.delete("/settings/model-key")
def delete_model_key(db: Session = Depends(get_db)):
    db.query(ModelCredential).delete()
    db.commit()
    return {"ok": True, "source": "env_or_none"}


# ---------- 采集与分析触发 ----------
@router.get("/collect/schedule")
def collect_schedule(db: Session = Depends(get_db)):
    """采集调度概览：默认间隔 + 各启用源最近一次采集水印（REQ-E2 设置页展示）。"""
    from app.collectors.scheduler import COLLECT_INTERVAL_MINUTES
    rows = db.scalars(select(FetchRun).order_by(FetchRun.id.desc()).limit(500)).all()
    latest: dict[str, FetchRun] = {}
    for r in rows:
        latest.setdefault(r.source_key, r)  # 倒序遍历，首个即最新
    sources = db.scalars(select(Source).where(Source.enabled.is_(True))).all()
    items = []
    for s in sources:
        run = latest.get(s.subsource_key)
        items.append({
            "subsource_key": s.subsource_key,
            "display_name": s.display_name,
            "last_started_at": run.started_at.isoformat() if run else None,
            "last_status": run.status if run else None,
            "last_created": run.created if run else None,
            "last_error": run.error if run else None,
        })
    return {"interval_minutes": COLLECT_INTERVAL_MINUTES,
            "interval_hours": COLLECT_INTERVAL_MINUTES / 60,
            "sources": items}



@router.post("/collect/{subsource_key}")
def trigger_collect(subsource_key: str, db: Session = Depends(get_db)):
    from app.services.collect_service import collect_source
    try:
        stats = collect_source(db, subsource_key)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return stats


@router.post("/collect")
def trigger_collect_all(db: Session = Depends(get_db)):
    from app.services.collect_service import collect_all_enabled
    return {"results": collect_all_enabled(db, trigger="manual")}


@router.post("/backfill/{subsource_key}")
def trigger_backfill(subsource_key: str, days: int = 30, db: Session = Depends(get_db)):
    """回填采集（月级爬虫）。后台线程执行——立即返回，进度经 /collect/runs 观察。"""
    import threading
    from app.db.base import SessionLocal
    def job():
        session = SessionLocal()
        try:
            from app.services.collect_service import backfill_source
            backfill_source(session, subsource_key, days=days)
        except Exception as exc:
            logger.warning("backfill %s failed: %s", subsource_key, exc)
        finally:
            session.close()
    threading.Thread(target=job, daemon=True).start()
    return {"started": True, "source": subsource_key, "days": days}


@router.get("/collect/runs")
def list_fetch_runs(limit: int = 20, db: Session = Depends(get_db)):
    rows = db.scalars(select(FetchRun).order_by(FetchRun.id.desc()).limit(limit)).all()
    return {"runs": [
        {"id": r.id, "source_key": r.source_key, "trigger": r.trigger,
         "status": r.status, "created": r.created, "duplicates": r.duplicates,
         "entries_seen": r.entries_seen, "error": r.error,
         "started_at": r.started_at.isoformat(),
         "finished_at": r.finished_at.isoformat() if r.finished_at else None}
        for r in rows]}


@router.post("/threads/{thread_id}/analyze")
def trigger_analyze(thread_id: int, db: Session = Depends(get_db)):
    from app.services.analyze_service import analyze_thread_by_id
    thread = db.get(Thread, thread_id)
    if not thread:
        raise HTTPException(404, "thread not found")
    story = analyze_thread_by_id(db, thread_id, bypass_noise_gate=True)  # 手动触发=用户明确同意消耗
    return {"story_id": story.id, "status": story.status, "fail_reason": story.fail_reason}


@router.post("/stories/{story_id}/retry")
def retry_story(story_id: int, db: Session = Depends(get_db)):
    """失败/隔离重试入口（RP-02/原型 pending-card）。不重复采集，只重跑分析。"""
    story = db.get(Story, story_id)
    if not story:
        raise HTTPException(404, "story not found")
    from app.services.analyze_service import analyze_thread_by_id
    story = analyze_thread_by_id(db, story.thread_id, bypass_noise_gate=True)
    return {"story_id": story.id, "status": story.status, "fail_reason": story.fail_reason}


# ---------- mock 分析产物隔离与修复 ----------
@router.get("/analysis/mock-contamination")
def mock_contamination_status(db: Session = Depends(get_db)):
    """报告当前库中仍由 mock 客户端派生的 story 数量与样例。"""
    from app.services.reanalyze_service import mock_derived_stories
    rows = mock_derived_stories(db)
    return {
        "mock_mode": mock_mode_enabled(),
        "count": len(rows),
        "completed_count": sum(1 for s in rows if s.status == "completed"),
        "failed_count": sum(1 for s in rows if s.status == "failed"),
        "stories": [
            {"story_id": s.id, "thread_id": s.thread_id, "title": s.title,
             "status": s.status}
            for s in rows[:30]
        ],
    }


class ReanalyzeMockIn(BaseModel):
    limit: int = 20
    confirm: bool = False


@router.post("/analysis/reanalyze-mock")
def start_reanalyze_mock(body: ReanalyzeMockIn, db: Session = Depends(get_db)):
    """显式确认后用当前真实模型批量重跑 mock story。

    confirm 是成本保护：该操作会消耗真实模型 tokens，绝不默认/自动触发。
    """
    if not body.confirm:
        raise HTTPException(400, "explicit confirmation required")
    if mock_mode_enabled():
        raise HTTPException(400, "TT_MOCK_LLM=1 active; cannot reanalyze with a real model")
    creds = resolve_credentials(db)
    if not creds["api_key"]:
        raise HTTPException(400, "auth_config")
    from app.services.reanalyze_service import start_reanalyze_job
    try:
        return start_reanalyze_job(limit=body.limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/analysis/reanalyze-mock/{job_id}")
def reanalyze_mock_job(job_id: str):
    from app.services.reanalyze_service import get_reanalyze_job
    job = get_reanalyze_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return job


class AnalyzePendingIn(BaseModel):
    limit: int = 100


@router.post("/analysis/analyze-pending")
def start_analyze_pending(body: AnalyzePendingIn, db: Session = Depends(get_db)):
    """手动补批：分析全部「从未分析过」的线程（调度器每轮采集后也会自动跑）。

    无需 confirm——这是系统既定的自动行为，此处仅是提前触发/补漏。
    """
    creds = resolve_credentials(db)
    if not creds["api_key"] and not mock_mode_enabled():
        raise HTTPException(400, "auth_config")
    from app.services.autoanalyze_service import start_analyze_pending_job
    try:
        return start_analyze_pending_job(limit=body.limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/analysis/analyze-pending/{job_id}")
def analyze_pending_job(job_id: str):
    from app.services.autoanalyze_service import get_analyze_pending_job
    job = get_analyze_pending_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return job


@router.get("/threads")
def list_threads(status: str = "", limit: int = 100, db: Session = Depends(get_db)):
    query = select(Thread).order_by(Thread.last_activity_at.desc()).limit(limit)
    if status:
        query = query.where(Thread.status == status)
    rows = db.scalars(query).all()
    return {"threads": [
        {"id": t.id, "subject": t.subject_norm, "community": t.community,
         "status": t.status, "trend_class": t.trend_class,
         "lifecycle_stage": t.lifecycle_stage, "message_count": t.message_count,
         "relevance_score": t.relevance_score, "base_score": t.base_score,
         "domain_tags": json.loads(t.domain_tags_json or "[]"),
         "last_activity_at": t.last_activity_at.isoformat()}
        for t in rows]}


# ---------- 阅读面：日报/周报/月报/故事/术语 ----------
def story_card(db: Session, story: Story) -> dict:
    thread = db.get(Thread, story.thread_id)
    analysis_source = story_analysis_source(db, story)
    return {
        "story_id": story.id, "thread_id": story.thread_id,
        "title": story.title or (thread.subject_norm if thread else ""),
        "status": story.status, "fail_reason": story.fail_reason,
        "analysis_source": analysis_source,
        "mock_derived": analysis_source == "mock",
        "needs_real_reanalysis": story_needs_real_reanalysis(db, story),
        "trend_class": story.trend_class,
        "lifecycle_stage": story.lifecycle_stage or (thread.lifecycle_stage if thread else ""),
        "embedded_significance": story.embedded_significance[:200],
        "community": thread.community if thread else "",
        "message_count": thread.message_count if thread else 0,
        "noise_score": thread.noise_score if thread else 0,
        "relevance_score": thread.relevance_score if thread else 0,
        "base_score": thread.base_score if thread else 0,
        "pinned": db.scalar(select(Pin).where(Pin.thread_id == story.thread_id)) is not None,
    }


@router.get("/reports/daily/{date}")
def daily_report(date: str, db: Session = Depends(get_db)):
    report = db.scalar(select(Report).where(Report.kind == "daily", Report.period_key == date))
    if report:
        return sanitize_report_content(db, json.loads(report.content_json))
    # 无预生成报告时实时组装（M1 切片行为保留；正式路径走 POST generate）
    from app.reports.daily import noise_view, utc_window_for_date
    start, end = utc_window_for_date(date)
    stories = db.scalars(select(Story).order_by(Story.id.desc()).limit(50)).all()
    # 降噪线程与门控跳过占位都不进故事清单（与持久化路径同构，见 app/reports/daily.py）
    noise_ids = {n.thread_id for n in db.scalars(select(NoiseEntry)).all()}
    pinned_ids = {p.thread_id for p in db.scalars(select(Pin)).all()}
    kept = []
    for st in stories:
        if st.thread_id in noise_ids and st.thread_id not in pinned_ids:
            continue
        if is_noise_skip_story(st):
            continue
        kept.append(st)
    reportable = [s for s in kept if story_reportable(db, s)]
    mock_excluded_count = len(kept) - len(reportable)
    # 降噪说明：本路径不做日窗口收窄（实时切片 = 全库最近 N 条故事），
    # 所以降噪视图也覆盖全库降噪记录——规则名透明（REQ-B4）。
    # 持久化路径按日窗口收窄，两条路径各自内部自洽。
    noise_rows = db.scalars(select(NoiseEntry)).all()
    noise_items, noise_stats = noise_view(
        noise_rows, {n.thread_id: db.get(Thread, n.thread_id) for n in noise_rows})
    # 与持久化报告同构的时间元信息：实时组装的"生成时间"即打开瞬间
    now = datetime.now(timezone.utc)
    window_msgs = db.scalars(select(RawMessage).where(
        RawMessage.sent_at >= start, RawMessage.sent_at < end)).all()
    src_stats: dict[str, dict] = {}
    for m in window_msgs:
        for sk in json.loads(m.source_ids_json or "[]"):
            entry = src_stats.setdefault(
                sk, {"new_messages": 0, "community": m.community, "_threads": set()})
            entry["new_messages"] += 1
            if m.thread_id:
                entry["_threads"].add(m.thread_id)
    source_activity = [
        {"subsource_key": k, "new_messages": v["new_messages"],
         "active_threads": len(v["_threads"]), "community": v["community"]}
        for k, v in sorted(src_stats.items())
    ]
    return {"date": date, "kind": "daily",
            "window": {"start": start.isoformat(), "end": end.isoformat(),
                       "semantics": "utc_half_open"},
            "source_activity": source_activity,
            "stories": [story_card(db, s) for s in reportable],
            "filtered_out_count": noise_stats["total"],  # 与规则分桶同源
            "mock_excluded_count": mock_excluded_count,
            "noise_entries": noise_items,
            "noise_stats": noise_stats,
            "generated": "live",
            "generated_at": now.isoformat()}


@router.post("/reports/daily/{date}/generate")
def generate_daily_report(date: str, db: Session = Depends(get_db)):
    from app.reports.daily import generate_daily
    return generate_daily(db, date)


@router.get("/reports/weekly/{week}")
def weekly_report(week: str, db: Session = Depends(get_db)):
    report = db.scalar(select(Report).where(Report.kind == "weekly", Report.period_key == week))
    if report:
        return sanitize_report_content(db, json.loads(report.content_json))
    raise HTTPException(404, f"weekly report {week} not generated yet")


@router.post("/reports/weekly/{week}/generate")
def generate_weekly_report(week: str, db: Session = Depends(get_db)):
    from app.reports.weekly import generate_weekly
    return generate_weekly(db, week)


@router.get("/reports/monthly/{month}")
def monthly_report(month: str, db: Session = Depends(get_db)):
    report = db.scalar(select(Report).where(Report.kind == "monthly", Report.period_key == month))
    if report:
        return sanitize_report_content(db, json.loads(report.content_json))
    raise HTTPException(404, f"monthly report {month} not generated yet")


@router.post("/reports/monthly/{month}/generate")
def generate_monthly_report(month: str, db: Session = Depends(get_db)):
    from app.reports.monthly import generate_monthly
    return generate_monthly(db, month)


@router.get("/reports")
def list_reports(limit: int = 30, db: Session = Depends(get_db)):
    rows = db.scalars(select(Report).order_by(Report.generated_at.desc()).limit(limit)).all()
    return {"reports": [
        {"kind": r.kind, "period_key": r.period_key,
         "generated_at": r.generated_at.isoformat(),
         "generation_run_id": r.generation_run_id}
        for r in rows]}


@router.get("/noise")
def list_noise(db: Session = Depends(get_db)):
    """降噪记录导出（REQ-B4 证据面）。"""
    rows = db.scalars(select(NoiseEntry)).all()
    return {"entries": [
        {"thread_id": n.thread_id, "rule_name": n.rule_name, "detail": n.detail,
         "score": n.score, "created_at": n.created_at.isoformat()}
        for n in rows]}


@router.get("/stories/{story_id}")
def story_detail(story_id: int, db: Session = Depends(get_db)):
    story = db.get(Story, story_id)
    if not story:
        raise HTTPException(404, "story not found")
    thread = db.get(Thread, story.thread_id)
    refs = json.loads(story.message_refs_json or "[]")
    messages = db.scalars(
        select(RawMessage).where(RawMessage.thread_id == story.thread_id)
        .order_by(RawMessage.sent_at)).all()
    # 跨版本互链（REQ-A4 展示面）
    linked = []
    for lt_id in json.loads(thread.series_links_json or "[]") if thread else []:
        lt = db.get(Thread, lt_id)
        if lt:
            lt_story = db.scalar(select(Story).where(Story.thread_id == lt.id))
            linked.append({"thread_id": lt.id, "subject": lt.subject_norm,
                           "story_id": lt_story.id if lt_story else None,
                           "lifecycle_stage": lt.lifecycle_stage})
    payload = {
        **story_card(db, story),
        "pain_point": story.pain_point, "solution": story.solution,
        "positions": json.loads(story.positions_json or "[]"),
        "embedded_significance": story.embedded_significance,
        "lifecycle": json.loads(story.lifecycle_json or "[]"),
        "message_refs": refs,
        "series_links": linked,
        "incomplete_series": thread.incomplete_series if thread else False,
        "domain_tags": json.loads(thread.domain_tags_json or "[]") if thread else [],
        "messages": [
            {"message_id": m.message_id, "sender": m.sender_name or m.sender_email,
             "sent_at": m.sent_at.isoformat(), "source_url": m.source_url,
             "subject": m.subject_raw}
            for m in messages],
    }
    if story_needs_real_reanalysis(db, story):
        payload.update({
            "title": thread.subject_norm if thread else story.title,
            "pain_point": "",
            "solution": "",
            "positions": [],
            "embedded_significance": "",
            "lifecycle": [],
            "quarantine_notice": "mock_derived_hidden_until_real_reanalysis",
        })
    return payload


# ---------- 术语库（WP-14/REQ-C5） ----------
@router.get("/terms")
def list_terms(q: str = "", difficulty: str = "", status: str = "",
               db: Session = Depends(get_db)):
    rows = db.scalars(select(Term).order_by(Term.occurrence_count.desc())).all()
    out = [
        {"id": t.id, "term": t.term, "difficulty": t.difficulty, "brief": t.brief,
         "linux_view": t.linux_view, "llvm_view": t.llvm_view,
         "embedded_view": t.embedded_view, "occurrence_count": t.occurrence_count,
         "status": t.status}
        for t in rows
        if (not q or q.lower() in t.term.lower())
        and (not difficulty or t.difficulty == difficulty)
        and (not status or t.status == status)
    ]
    return {"terms": out}


class TermReviewIn(BaseModel):
    brief: str | None = None
    linux_view: str | None = None
    llvm_view: str | None = None
    embedded_view: str | None = None
    difficulty: str | None = None


@router.post("/terms/{term_id}/review")
def review_term(term_id: int, body: TermReviewIn, db: Session = Depends(get_db)):
    """术语复核（WP-14/IT-07 状态机）：auto_draft → reviewed，可顺手修订解释。"""
    term = db.get(Term, term_id)
    if not term:
        raise HTTPException(404, "term not found")
    if term.status == "reviewed":
        raise HTTPException(400, "already reviewed")  # 状态机合法迁移断言
    for field in ("brief", "linux_view", "llvm_view", "embedded_view", "difficulty"):
        val = getattr(body, field, None)
        if val is not None:
            setattr(term, field, val)
    term.status = "reviewed"
    db.commit()
    return {"ok": True, "term": term.term, "status": term.status}


@router.post("/terms/{term_id}/expand")
def expand_term(term_id: int, db: Session = Depends(get_db)):
    """LLM 补全三层对照解释（WP-14）。只补空缺段，已复核不改。"""
    term = db.get(Term, term_id)
    if not term:
        raise HTTPException(404, "term not found")
    if term.status == "reviewed":
        return {"ok": False, "reason": "already_reviewed"}
    from app.services.analyze_service import make_client
    client = make_client(db)
    if client is None:
        raise HTTPException(400, "model key not configured")
    from app.analysis.prompts import build_term_prompt
    from app.analysis.flow import extract_json
    from app.analysis.sanitize import wrap_untrusted
    msgs = db.scalars(select(RawMessage).where(
        RawMessage.thread_id == term.first_seen_thread_id).limit(6)).all()
    snippets = "\n".join(wrap_untrusted((m.body_text or "")[:600]) for m in msgs)
    system, user = build_term_prompt(term.term, snippets)
    result = client.call(system, user, effort="medium")
    if not result.ok:
        return {"ok": False, "reason": result.error_class or result.status}
    try:
        payload = extract_json(result.content)
    except Exception:
        return {"ok": False, "reason": "parse_error"}
    for field in ("linux_view", "llvm_view", "embedded_view"):
        if not getattr(term, field) and payload.get(field):
            setattr(term, field, payload[field])
    if payload.get("difficulty") in ("easy", "medium", "hard"):
        term.difficulty = payload["difficulty"]
    db.commit()
    return {"ok": True, "term": term.term}


# ---------- 长线跟踪池（WP-15/REQ-D4） ----------
@router.get("/pins")
def list_pins(db: Session = Depends(get_db)):
    rows = db.scalars(select(Pin)).all()
    out = []
    for p in rows:
        t = db.get(Thread, p.thread_id)
        if not t:
            continue
        story = db.scalar(select(Story).where(Story.thread_id == t.id))
        out.append({
            "pin_id": p.id, "thread_id": t.id, "note": p.note,
            "subject": t.subject_norm,
            "title": story.title if story and story.title else t.subject_norm,
            "story_id": story.id if story else None,
            "lifecycle_stage": t.lifecycle_stage, "trend_class": t.trend_class,
            "message_count": t.message_count,
            "last_activity_at": t.last_activity_at.isoformat(),
            "created_at": p.created_at.isoformat(),
        })
    return {"pins": out}


class PinIn(BaseModel):
    thread_id: int
    note: str = ""


@router.post("/pins")
def add_pin(body: PinIn, db: Session = Depends(get_db)):
    thread = db.get(Thread, body.thread_id)
    if not thread:
        raise HTTPException(404, "thread not found")
    existing = db.scalar(select(Pin).where(Pin.thread_id == body.thread_id))
    if existing:
        return {"ok": True, "pin_id": existing.id, "already": True}
    pin = Pin(thread_id=body.thread_id, note=body.note)
    db.add(pin)
    # 钉住豁免降噪（REQ-D4）：立即移出 noise 并重算状态
    noise = db.scalar(select(NoiseEntry).where(NoiseEntry.thread_id == body.thread_id))
    if noise:
        db.delete(noise)
    if thread.status == "filtered":
        thread.status = "pending"
    db.commit()
    return {"ok": True, "pin_id": pin.id}


@router.delete("/pins/{thread_id}")
def remove_pin(thread_id: int, db: Session = Depends(get_db)):
    pin = db.scalar(select(Pin).where(Pin.thread_id == thread_id))
    if not pin:
        raise HTTPException(404, "pin not found")
    db.delete(pin)
    db.commit()
    from app.scoring.service import rescore_threads  # 移出后重算过滤
    rescore_threads(db)
    return {"ok": True}


@router.get("/threads/{thread_id}/attempts")
def thread_attempts(thread_id: int, db: Session = Depends(get_db)):
    rows = db.scalars(select(AnalysisAttempt).where(AnalysisAttempt.thread_id == thread_id)
                      .order_by(AnalysisAttempt.id)).all()
    return {"attempts": [
        {"attempt_no": a.attempt_no, "effort": a.effort, "status": a.status,
         "error_class": a.error_class, "thinking_tokens": a.thinking_tokens,
         "output_tokens": a.output_tokens, "stop_reason": a.stop_reason,
         "request_id": a.request_id, "duration_ms": a.duration_ms,
         "created_at": a.created_at.isoformat()}
        for a in rows]}
