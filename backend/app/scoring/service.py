"""打分编排（WP-11）：把引擎规则应用到库内线程，落 noise_entries（REQ-B4）。

每次采集后或权重变更后重算。幂等：NoiseEntry 按 thread upsert。
权重即时生效（REQ-E2/IT-07）：rescore 读最新 app_settings.weights。
"""
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AppSetting, NoiseEntry, PatchSeries, Pin, RawMessage, Thread
from app.scoring.engine import (classify_lifecycle, classify_noise, classify_trend,
                                detect_signals, embedded_relevance_weighted,
                                base_score, maintainer_emails, match_domain_tags,
                                TRIVIAL_CLEANUP_RE)

logger = logging.getLogger(__name__)

DEFAULT_WEIGHTS = {
    "interest_tags": {"ebpf": 8, "riscv": 9, "mm": 6, "sched": 5, "baremetal": 9,
                      "linker": 4, "riscv-backend": 8, "clang-frontend": 3, "codegen": 4,
                      "qemu": 8, "uboot": 8, "zephyr": 9, "nuttx": 9, "riscv-eco": 9},
    "noise_threshold": 0.5,
    "min_base_score": 0.5,
    "output_detail": "standard",   # light|standard（I-05：日报唯一生效的输出偏好）
    "report_focus": "embedded",    # 存储不生效（I-05，UI 标注"后续版本"）
    "depth": "normal",             # 存储不生效（同上）
}


def load_weights(db: Session) -> dict:
    row = db.get(AppSetting, "weights")
    saved = json.loads(row.value_json) if row else {}
    merged = {**DEFAULT_WEIGHTS, **saved}
    merged["interest_tags"] = {**DEFAULT_WEIGHTS["interest_tags"],
                               **saved.get("interest_tags", {})}
    return merged


def thread_messages(db: Session, thread_id: int) -> list[dict]:
    rows = db.scalars(
        select(RawMessage).where(RawMessage.thread_id == thread_id)
        .order_by(RawMessage.sent_at)).all()
    return [{"sender_email": m.sender_email, "body": m.body_text or m.body_raw,
             "sent_at": m.sent_at, "subject": m.subject_raw,
             "in_reply_to": m.in_reply_to} for m in rows]


def rescore_thread(db: Session, thread: Thread, weights: dict) -> Thread:
    """重算单线程全部确定性分数/分类/噪声/生命周期。

    跨版本系列语义（CQ-06 实测修正）：系列互链线程共享信号池与最大版本数——
    v3 的 applied 落地证据属于整个系列，v1/v2 的历史线程同步反映系列终态。
    这是"系列是技术工作的逻辑单元"的确定性表达（REQ-A4 意图补全）。
    """
    linked_ids = {thread.id} | set(json.loads(thread.series_links_json or "[]"))
    messages = []
    for tid in sorted(linked_ids):
        messages.extend(thread_messages(db, tid))
    messages.sort(key=lambda m: m["sent_at"])
    maintainers = maintainer_emails(thread.community)
    signals = detect_signals(messages, maintainers)

    # 版本数：补丁系列最大版本（跨版本链接的系列取并集）
    versions = db.scalars(
        select(PatchSeries.version).where(PatchSeries.thread_id.in_(sorted(linked_ids)))).all()
    version_count = max(versions) if versions else 0

    combined = "\n".join((m.get("body") or "")[:1500] for m in messages)
    tag_hits = match_domain_tags(thread.community, f"{thread.subject_norm}\n{combined}")
    thread.domain_tags_json = json.dumps(sorted(tag_hits.keys()), ensure_ascii=False)

    features = {
        "is_patch_series": version_count > 0 or "[patch" in thread.subject_norm,
        "is_rfc": "[rfc" in (messages[0]["subject"].lower() if messages else ""),
        "version_count": version_count,
        "maintainer_participation": signals["maintainer_participation"],
        "interest_tag_hits": list(tag_hits),
        "trivial_cleanup": bool(TRIVIAL_CLEANUP_RE.search(thread.subject_norm)),
        "message_count": thread.message_count,
    }
    base, _rules = base_score(features)
    thread.base_score = base

    tag_weights = weights.get("interest_tags", {})
    thread.relevance_score = embedded_relevance_weighted(tag_hits, tag_weights) / 100.0

    now = datetime.now(timezone.utc)
    last = thread.last_activity_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    stall_days = (now - last).total_seconds() / 86400.0

    trend, _reason = classify_trend(
        signals, version_count, thread.message_count,
        thread.participant_count or len({m["sender_email"] for m in messages}),
        stall_days)
    thread.trend_class = trend
    thread.lifecycle_stage = classify_lifecycle(
        thread.subject_norm, signals, version_count, stall_days)

    # 降噪（REQ-B4）：钉住线程豁免过滤（REQ-D4）；规则名必录
    rule, detail = classify_noise(
        thread.subject_norm, base,
        threshold=weights.get("noise_threshold", 0.5),
        min_base=weights.get("min_base_score", 0.5))
    existing = db.scalar(select(NoiseEntry).where(NoiseEntry.thread_id == thread.id))
    # REQ-D4：钉住线程持久豁免降噪——否则下次重算会把一次性救援打回 filtered
    pinned = db.scalar(select(Pin.id).where(Pin.thread_id == thread.id).limit(1)) is not None
    if rule and not thread.whitelist_boost and not pinned:
        thread.noise_score = 1.0 if rule != "below_threshold" else 0.6
        thread.status = "filtered" if thread.status in ("pending", "filtered") else thread.status
        if existing is None:
            existing = NoiseEntry(thread_id=thread.id, rule_name=rule)
            db.add(existing)
        existing.rule_name = rule
        existing.detail = detail
        existing.score = thread.noise_score
    else:
        thread.noise_score = 0.0
        if thread.status == "filtered":
            thread.status = "pending"
        if existing is not None:
            db.delete(existing)
    db.flush()
    return thread


def rescore_threads(db: Session) -> int:
    """全量重算。返回处理线程数。"""
    weights = load_weights(db)
    threads = db.scalars(select(Thread)).all()
    for t in threads:
        rescore_thread(db, t, weights)
    db.commit()
    return len(threads)
