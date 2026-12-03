"""历史报告读取时的 mock 隔离。

报告是生成时快照。即使新生成器已经过滤 mock story，旧数据库里仍可能保存
污染快照；读取端必须再次隔离，避免历史 mock 内容重新出现在页面上。
"""
import copy

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.provenance import mock_mode_enabled, story_is_mock_derived
from app.db.models import Story, Thread


def sanitize_report_content(db: Session, content: dict) -> dict:
    """返回剔除/中和 mock 分析产物后的报告快照。

    - 删除承载故事段落的列表项（daily.stories、weekly.deep_stories、monthly.selection、
      trend takeaways 等）。
    - 钉住跟踪项本身不是分析段落，不删除；但清空由 mock 重建的 lifecycle，并把标题
      回退为线程主题，避免把 mock 标题当正式结果展示。
    """
    if mock_mode_enabled():
        return content

    out = copy.deepcopy(content)
    by_id: dict[int, Story | None] = {}
    by_thread: dict[int, Story | None] = {}

    def story_by_id(story_id) -> Story | None:
        try:
            sid = int(story_id)
        except (TypeError, ValueError):
            return None
        if sid not in by_id:
            by_id[sid] = db.get(Story, sid)
        return by_id[sid]

    def story_by_thread(thread_id) -> Story | None:
        try:
            tid = int(thread_id)
        except (TypeError, ValueError):
            return None
        if tid not in by_thread:
            by_thread[tid] = db.scalar(select(Story).where(Story.thread_id == tid))
        return by_thread[tid]

    def item_story(item: dict) -> Story | None:
        if item.get("story_id"):
            return story_by_id(item.get("story_id"))
        if item.get("thread_id"):
            return story_by_thread(item.get("thread_id"))
        return None

    def mock_item(item) -> bool:
        if not isinstance(item, dict):
            return False
        story = item_story(item)
        return bool(story and story_is_mock_derived(db, story))

    removed = 0

    def filter_items(items):
        nonlocal removed
        kept = []
        for item in items or []:
            if mock_item(item):
                removed += 1
            else:
                kept.append(item)
        return kept

    if isinstance(out.get("stories"), list):
        out["stories"] = filter_items(out["stories"])
    if isinstance(out.get("deep_stories"), list):
        out["deep_stories"] = filter_items(out["deep_stories"])
    if isinstance(out.get("selection"), list):
        out["selection"] = filter_items(out["selection"])

    trend = out.get("trend_analysis")
    if isinstance(trend, dict):
        for group in trend.values():
            if not isinstance(group, dict):
                continue
            if isinstance(group.get("threads"), list):
                group["threads"] = filter_items(group["threads"])
            if isinstance(group.get("takeaways"), list):
                group["takeaways"] = filter_items(group["takeaways"])

    neutralized = 0
    for key in ("tracking_pool", "tracking_arcs"):
        items = out.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not mock_item(item):
                continue
            neutralized += 1
            thread = db.get(Thread, item.get("thread_id")) if item.get("thread_id") else None
            if thread:
                item["title"] = thread.subject_norm
            if "lifecycle" in item:
                item["lifecycle"] = []
            month_arc = item.get("month_arc")
            if isinstance(month_arc, dict):
                month_arc["lifecycle"] = []
                month_arc["reconstruction_note"] = ""
            item["analysis_quarantined"] = True

    if removed:
        out["mock_excluded_count"] = int(out.get("mock_excluded_count") or 0) + removed
    if neutralized:
        out["mock_tracking_quarantined_count"] = (
            int(out.get("mock_tracking_quarantined_count") or 0) + neutralized)
    return out
