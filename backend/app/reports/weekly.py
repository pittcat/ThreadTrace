"""周报生成（WP-17，§7.2 结构）。

结构契约：全景概览/重点技术故事(深度)/术语更新/趋势三分+嵌入式借鉴小结/长线跟踪池。

纪律：
- 窗口 = ISO 周（周一至下周一，UTC 半开，AR-10）。
- 趋势分类以确定性层为准（CQ-06 评估对象）；模型判断只在故事内体现。
- 嵌入式借鉴小结 = 抽取式汇编（忠实性优先于文采，CQ-05 纪律延伸）：
  摘取各趋势分区头部故事的 embedded_significance 原文段，provenance 随附。
- 长线跟踪池（I-08）：钉住主题不受打分过滤影响始终进池；
  跨周时间线为"模型重建，需复核"标注（CQ-07 抽查对象）。
"""
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.provenance import story_reportable
from app.db.models import (NoiseEntry, Pin, RawMessage, Report, Source,
                           Story, Term, Thread)
from app.reports.daily import build_story_item
from app.scoring.service import load_weights

logger = logging.getLogger(__name__)

DEEP_STORY_LIMIT = 8


def week_window(week_key: str) -> tuple[datetime, datetime]:
    """week_key 形如 2025-W49。返回 [周一00:00Z, 下周一00:00Z)。"""
    year, week = week_key.split("-W")
    start = datetime.strptime(f"{year}-W{int(week)}-1", "%G-W%V-%u").replace(tzinfo=timezone.utc)
    return start, start + timedelta(days=7)


def thread_in_window(t: Thread, start: datetime, end: datetime) -> bool:
    last = t.last_activity_at.replace(tzinfo=timezone.utc) if t.last_activity_at.tzinfo is None else t.last_activity_at
    first = t.started_at.replace(tzinfo=timezone.utc) if t.started_at.tzinfo is None else t.started_at
    # 与窗口有交集即算活跃（跨周长线不被切碎，§7.2(5) 意图）
    return first < end and last >= start


def select_with_source_diversity(items: list[dict], thread_sources: dict[int, set],
                                 enabled_sources: set[str], limit: int) -> list[dict]:
    """源多样性保底（用户裁决 2026-12）：每个启用源在本周有合格故事时保底 1 席。

    动机：纯分数排序结构性偏爱长热帖（内核大线程），小社区高质量短线程
    （nuttx/zephyr 等）永远挤不进 Top-N——但它们是用户显式启用的关注源。
    保底后剩余席位仍按分数填满；目标规模 = max(limit, 保底数)。
    diversity_pick 标记入报告（透明纪律：读者能分辨保底席位与分数席位）。
    """
    selected: dict[int, dict] = {}
    guaranteed: set[int] = set()
    for src in sorted(enabled_sources):
        for item in items:  # items 已按 sort_score 降序
            if item["thread_id"] in selected:
                continue
            if src in thread_sources.get(item["thread_id"], set()):
                selected[item["thread_id"]] = item
                guaranteed.add(item["thread_id"])
                break
    target = max(limit, len(guaranteed))
    for item in items:
        if len(selected) >= target:
            break
        if item["thread_id"] not in selected:
            selected[item["thread_id"]] = item
    out = list(selected.values())
    for it in out:
        if it["thread_id"] in guaranteed:
            it["diversity_pick"] = True
    out.sort(key=lambda x: x["sort_score"], reverse=True)
    return out


def generate_weekly(db: Session, week_key: str) -> dict:
    start, end = week_window(week_key)
    weights = load_weights(db)

    all_threads = db.scalars(select(Thread)).all()
    active = [t for t in all_threads if thread_in_window(t, start, end)]

    noise_ids = {n.thread_id for n in db.scalars(select(NoiseEntry)).all()}
    pinned = db.scalars(select(Pin)).all()
    pinned_ids = {p.thread_id for p in pinned}

    stories_by_thread: dict[int, Story] = {}
    for t in active:
        s = db.scalar(select(Story).where(Story.thread_id == t.id))
        if s is not None:
            stories_by_thread[t.id] = s

    # ---------- 1. 全景概览 ----------
    def direction_stats(community: str) -> dict:
        tags: dict[str, int] = {}
        count = 0
        for t in active:
            if t.community != community:
                continue
            count += 1
            for tag in json.loads(t.domain_tags_json or "[]"):
                tags[tag] = tags.get(tag, 0) + 1
        hot = sorted(tags.items(), key=lambda kv: -kv[1])[:5]
        return {"thread_count": count, "hot_directions": [{"tag": k, "threads": v} for k, v in hot]}

    linux_overview = direction_stats("linux")
    llvm_overview = direction_stats("llvm")
    # 横向对比：两社区共同关注的标签族
    linux_tags = {d["tag"] for d in linux_overview["hot_directions"]}
    llvm_tags = {d["tag"] for d in llvm_overview["hot_directions"]}
    shared_family = sorted((linux_tags & llvm_tags) | (
        {"riscv"} & linux_tags & ({"riscv-backend"} | llvm_tags)))
    cross_notes = []
    if {"riscv"} & linux_tags and {"riscv-backend"} & llvm_tags:
        cross_notes.append("RISC-V 同时出现在内核与 LLVM 热点——指令集生态在两侧同步推进")
    if {"linker"} & linux_tags and {"linker"} & llvm_tags:
        cross_notes.append("链接器议题跨社区呼应")
    if not cross_notes:
        cross_notes.append("本周两社区热点方向未出现明显交叉")

    # ---------- 2. 重点技术故事 ----------
    mock_excluded_count = sum(
        1 for t in active
        if t.id in stories_by_thread
        and stories_by_thread[t.id].status == "completed"
        and not story_reportable(db, stories_by_thread[t.id])
    )
    completed = [(t, stories_by_thread[t.id]) for t in active
                 if t.id in stories_by_thread
                 and stories_by_thread[t.id].status == "completed"
                 and story_reportable(db, stories_by_thread[t.id])
                 and t.id not in noise_ids]
    items = [build_story_item(db, s, t, weights, "standard") for t, s in completed]

    # 线程→源归属（跨列表合并线程可属多源；source_ids 记在消息上）
    active_ids = {t.id for t in active}
    thread_sources: dict[int, set] = {}
    for sij, tid in db.query(RawMessage.source_ids_json, RawMessage.thread_id).filter(
            RawMessage.thread_id.in_(active_ids)):
        if tid:
            thread_sources.setdefault(tid, set()).update(json.loads(sij or "[]"))
    enabled_sources = {s.subsource_key for s in db.scalars(select(Source).where(Source.enabled == True))}  # noqa: E712

    selected_items = select_with_source_diversity(items, thread_sources, enabled_sources, DEEP_STORY_LIMIT)
    items.sort(key=lambda x: x["sort_score"], reverse=True)
    deep_stories = []
    for item in selected_items:
        story = stories_by_thread[item["thread_id"]]
        deep_stories.append({
            **item,
            "pain_point": story.pain_point,
            "solution": story.solution,
            "positions": json.loads(story.positions_json or "[]"),
            "embedded_significance": story.embedded_significance,
            "lifecycle": json.loads(story.lifecycle_json or "[]"),
        })

    # ---------- 3. 术语更新 ----------
    terms = db.scalars(select(Term)).all()
    new_terms = [
        {"term": t.term, "brief": t.brief, "difficulty": t.difficulty, "status": t.status,
         "linux_view": t.linux_view, "llvm_view": t.llvm_view, "embedded_view": t.embedded_view}
        for t in terms
        if t.created_at and start <= t.created_at.replace(tzinfo=timezone.utc) < end
    ]
    updated_terms = [
        {"term": t.term, "brief": t.brief, "occurrence_count": t.occurrence_count,
         "note": "本周出现新用法" if t.occurrence_count > 2 else "持续出现"}
        for t in terms
        if t.created_at and t.created_at.replace(tzinfo=timezone.utc) < start
        and t.updated_at and start <= t.updated_at.replace(tzinfo=timezone.utc) < end
    ]

    # ---------- 4. 趋势三分 + 嵌入式借鉴 ----------
    trend_groups: dict[str, list] = {"landing": [], "exploring": [], "noisy": []}
    for item in items:
        cls = item["trend_class"] if item["trend_class"] in trend_groups else "exploring"
        trend_groups[cls].append(item)

    def takeaways(cls: str) -> list[dict]:
        """抽取式借鉴汇编：摘原文段 + provenance，不做无证据再创作（CQ-05 纪律）。"""
        out = []
        for item in trend_groups[cls][:3]:
            story = stories_by_thread.get(item["thread_id"])
            if story and story.embedded_significance:
                refs = json.loads(story.message_refs_json or "[]")
                emb_refs = []
                for r in refs:
                    if r.get("field") == "embedded_significance":
                        emb_refs = r.get("message_ids", [])
                out.append({
                    "thread_id": item["thread_id"], "title": item["title"],
                    "excerpt": story.embedded_significance[:400],
                    "evidence_ids": emb_refs,
                })
        return out

    trend_analysis = {
        "landing": {"threads": trend_groups["landing"], "takeaways": takeaways("landing"),
                    "guidance": "强落地趋势——对固件、工具链、动态加载有参考价值，重点盯"},
        "exploring": {"threads": trend_groups["exploring"], "takeaways": takeaways("exploring"),
                      "guidance": "探索性方向——有原型有硬障碍，启发方案设计但不能当成定型标准"},
        "noisy": {"threads": trend_groups["noisy"], "takeaways": takeaways("noisy"),
                  "guidance": "热闹但落地弱——上游脑洞沙龙，知道就行，不必当成短期现实方向"},
    }

    # ---------- 5. 长线跟踪池（REQ-D4/I-08） ----------
    tracking = []
    for pin in pinned:
        t = db.get(Thread, pin.thread_id)
        if not t:
            continue
        story = stories_by_thread.get(t.id) or db.scalar(
            select(Story).where(Story.thread_id == t.id))
        if story and not story_reportable(db, story):
            story = None  # 钉住条目保留，但 mock 分析字段不作为正式内容使用
        lifecycle = json.loads(story.lifecycle_json or "[]") if story else []
        tracking.append({
            "thread_id": t.id,
            "title": (story.title if story and story.title else t.subject_norm),
            "pinned_at": pin.created_at.isoformat(),
            "note": pin.note,
            "current_stage": t.lifecycle_stage,
            "trend_class": t.trend_class,
            "last_activity_at": t.last_activity_at.isoformat(),
            "active_this_week": thread_in_window(t, start, end),
            "lifecycle": lifecycle,
            "timeline_reconstruction": "模型重建，需复核" if lifecycle else "",  # I-08/CQ-07 标注
        })

    generation_run_id = str(uuid.uuid4())
    content = {
        "kind": "weekly",
        "week": week_key,
        "window": {"start": start.isoformat(), "end": end.isoformat(),
                   "semantics": "utc_half_open"},
        "overview": {
            "linux": linux_overview,
            "llvm": llvm_overview,
            "cross_notes": cross_notes,
        },
        "deep_stories": deep_stories,
        "mock_excluded_count": mock_excluded_count,
        "terms": {"new": new_terms, "updated": updated_terms},
        "trend_analysis": trend_analysis,
        "tracking_pool": tracking,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generation_run_id": generation_run_id,
    }

    report = db.scalar(select(Report).where(Report.kind == "weekly",
                                            Report.period_key == week_key))
    if report is None:
        report = Report(kind="weekly", period_key=week_key)
        db.add(report)
    report.content_json = json.dumps(content, ensure_ascii=False)
    report.generation_run_id = generation_run_id
    report.generated_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("weekly report %s: %s deep stories, %s tracked, run=%s",
                week_key, len(deep_stories), len(tracking), generation_run_id[:8])
    return content
