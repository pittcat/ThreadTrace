"""日报生成（WP-16，§7.1 结构全项）。

结构契约：时间窗/源活跃度/重点清单(排序分+阶段标记+嵌入式分+原文线索+深挖标记)/
新增术语堆/降噪说明(noise_entries 规则名透明, REQ-B4)。

纪律：
- UTC 窗口，开闭区间写入报告（AR-10）；按 message_id 幂等，边界重复展示去重。
- 排序分 = f(基础分, 嵌入式相关性, 权重表)——权重变更即时反映（REQ-E2/IT-07）。
- output_detail=light 时只保留 Top-5 与一行摘要（I-05 唯一生效的输出偏好）。
- 钉住线程豁免过滤进清单（REQ-D4）。
"""
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.provenance import story_reportable
from app.db.models import (NoiseEntry, Pin, RawMessage, Report, Story, Term,
                           Thread, is_noise_skip_story)
from app.scoring.service import load_weights

logger = logging.getLogger(__name__)

LIGHT_MODE_TOP_N = 5
STANDARD_MODE_TOP_N = 20


def utc_window_for_date(date: str) -> tuple[datetime, datetime]:
    """AR-10 纪律：全部内部 UTC。返回 [start, end) 半开区间。"""
    start = datetime.fromisoformat(date).replace(tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def story_sort_key(story: Story, thread: Thread, weights: dict) -> float:
    """排序分：嵌入式相关性权重主导，基础分与活跃度加权。

    公式确定性（IT-07 断言方向：提高某标签权重 → 命中该标签的故事排序上升）。
    interest 权重通过 relevance_score 已体现；此处叠加基础分加权。
    """
    relevance = thread.relevance_score  # 0-1，已含用户权重
    base = max(thread.base_score, 0.0)
    activity = min(thread.message_count / 20.0, 1.0)
    w_rel = float(weights.get("w_relevance", 0.6))
    w_base = float(weights.get("w_base", 0.3))
    w_act = float(weights.get("w_activity", 0.1))
    return round(relevance * 100 * w_rel + base * 10 * w_base + activity * 10 * w_act, 3)


def build_story_item(db: Session, story: Story, thread: Thread,
                     weights: dict, detail: str) -> dict:
    messages = db.scalars(
        select(RawMessage).where(RawMessage.thread_id == thread.id)
        .order_by(RawMessage.sent_at)).all()
    first = messages[0] if messages else None
    sort_score = story_sort_key(story, thread, weights)
    # "值得放到周报深挖" 标记：高分 + 有维护者参与或落地趋势
    deep = (thread.base_score >= 3.0
            or thread.trend_class == "landing"
            or bool(json.loads(thread.series_links_json or "[]")))
    item = {
        "story_id": story.id,
        "thread_id": thread.id,
        "title": story.title or thread.subject_norm,
        "summary": story.pain_point[:300] if detail == "light" else story.pain_point,
        "sort_score": sort_score,
        "lifecycle_stage": story.lifecycle_stage or thread.lifecycle_stage,
        "trend_class": story.trend_class or thread.trend_class,
        "embedded_relevance": round(thread.relevance_score * 100, 1),
        "relevance_score": thread.relevance_score,  # 0-1 分数（前端卡片契约）
        "noise_score": thread.noise_score,
        "status": story.status,
        "fail_reason": story.fail_reason or "",
        "embedded_significance": story.embedded_significance or "",
        "base_score": thread.base_score,
        "community": thread.community,
        "message_count": thread.message_count,
        "domain_tags": json.loads(thread.domain_tags_json or "[]"),
        "worth_weekly_deepdive": deep,
        "pinned": db.scalar(select(Pin).where(Pin.thread_id == thread.id)) is not None,
        "source_url": first.source_url if first else "",
        "incomplete_series": thread.incomplete_series,
        # 证据链接化：正文内 <message-id> 引用 → 原文 URL 映射（按时间序，前端编号渲染）
        "evidence_urls": {m.message_id: m.source_url for m in messages if m.source_url},
    }
    return item


def noise_view(entries: list[NoiseEntry], threads: dict[int, Thread]) -> tuple[list[dict], dict]:
    """降噪说明条目 + 规则分桶统计（REQ-B4：规则名透明）。

    两条日报路径（持久化生成 / 实时组装）共用同一口径。
    """
    items: list[dict] = []
    by_rule: dict[str, int] = {}
    for n in entries:
        t = threads.get(n.thread_id)
        if t is None:
            continue
        items.append({
            "thread_id": t.id,
            "subject": t.subject_norm,
            "rule_name": n.rule_name,
            "detail": n.detail,
            "community": t.community,
        })
        by_rule[n.rule_name] = by_rule.get(n.rule_name, 0) + 1
    return items, {"total": len(items), "by_rule": by_rule}


def generate_daily(db: Session, date: str) -> dict:
    """生成某日日报并落库（upsert by kind+period_key）。返回内容 dict。"""
    start, end = utc_window_for_date(date)
    weights = load_weights(db)
    detail = weights.get("output_detail", "standard")
    top_n = LIGHT_MODE_TOP_N if detail == "light" else STANDARD_MODE_TOP_N

    # 窗口内活跃线程：last_activity 落窗 或 首次出现于窗口内
    threads = db.scalars(
        select(Thread).where(
            Thread.last_activity_at >= start, Thread.last_activity_at < end)
    ).all()

    # 源活跃度：窗口内每源新邮件数（社区分组）
    window_msgs = db.scalars(
        select(RawMessage).where(
            RawMessage.sent_at >= start, RawMessage.sent_at < end)
    ).all()
    src_stats: dict[str, dict] = {}
    for m in window_msgs:
        for src in json.loads(m.source_ids_json or "[]"):
            entry = src_stats.setdefault(
                src, {"new_messages": 0, "community": m.community, "_threads": set()})
            entry["new_messages"] += 1
            if m.thread_id:
                entry["_threads"].add(m.thread_id)
    source_activity = [
        {"subsource_key": k, "new_messages": v["new_messages"],
         "active_threads": len(v["_threads"]), "community": v["community"]}
        for k, v in sorted(src_stats.items())
    ]

    pinned_ids = {p.thread_id for p in db.scalars(select(Pin)).all()}
    noise_ids = {n.thread_id for n in db.scalars(select(NoiseEntry)).all()}

    items = []
    filtered_count = 0
    mock_excluded_count = 0
    for t in threads:
        story = db.scalar(select(Story).where(Story.thread_id == t.id))
        is_pinned = t.id in pinned_ids
        if t.id in noise_ids and not is_pinned:
            filtered_count += 1
            continue  # 降噪过滤（钉住豁免，REQ-D4）
        if story is None:
            continue
        if is_noise_skip_story(story):
            continue  # 降噪门控跳过：不是分析结果，不进日报故事卡
        if not story_reportable(db, story):
            mock_excluded_count += 1
            continue  # mock 演示产物不得冒充正式分析（生产模式隔离）
        if story.status != "completed" and not is_pinned and story.status != "failed":
            continue
        items.append(build_story_item(db, story, t, weights, detail))

    items.sort(key=lambda x: x["sort_score"], reverse=True)
    items = items[:top_n]

    # 当日新增术语堆（创建时间落窗；§7.1 "当日新增"语义 = 首次提取入库）
    new_terms = db.scalars(select(Term)).all()
    term_items = [
        {"term": t.term, "brief": t.brief, "difficulty": t.difficulty,
         "status": t.status}
        for t in new_terms
        if t.created_at and start <= t.created_at.replace(tzinfo=timezone.utc) < end
    ][:15]

    # 降噪说明（REQ-B4：规则名透明）
    noise_rows = db.scalars(select(NoiseEntry)).all()
    window_noise_rows = []
    for n in noise_rows:
        t = db.get(Thread, n.thread_id)
        if not t:
            continue
        if not (start <= t.last_activity_at.replace(tzinfo=timezone.utc) < end):
            continue
        window_noise_rows.append(n)
    noise_items, noise_stats = noise_view(
        window_noise_rows,
        {n.thread_id: db.get(Thread, n.thread_id) for n in window_noise_rows})

    generation_run_id = str(uuid.uuid4())
    content = {
        "kind": "daily",
        "date": date,
        "window": {"start": start.isoformat(), "end": end.isoformat(),
                   "semantics": "utc_half_open"},  # AR-10 窗口定义入报告
        "output_detail": detail,
        "source_activity": source_activity,
        "stories": items,
        "filtered_out_count": filtered_count,
        "mock_excluded_count": mock_excluded_count,
        "new_terms": term_items,
        "noise_entries": noise_items,
        "noise_stats": noise_stats,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generation_run_id": generation_run_id,
    }

    report = db.scalar(select(Report).where(Report.kind == "daily",
                                            Report.period_key == date))
    if report is None:
        report = Report(kind="daily", period_key=date)
        db.add(report)
    report.content_json = json.dumps(content, ensure_ascii=False)
    report.generation_run_id = generation_run_id
    report.generated_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("daily report %s: %s stories, %s noise, run=%s",
                date, len(items), len(noise_items), generation_run_id[:8])
    return content
