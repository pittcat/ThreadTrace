"""线程化与补丁版本识别（WP-06）。

AR-01: 同主题不同线程不得合并——线程键 = (community, subject_norm, root_message_id)。
AR-03: 补丁乱序到达容忍——thread 归属靠 References/In-Reply-To 链 + 主题基准确认。
"""
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import PatchSeries, RawMessage, Thread
from app.pipeline.normalize import (normalize_subject, parse_patch_index,
                                    parse_patch_version, strip_patch_prefix)

logger = logging.getLogger(__name__)


def resolve_thread(db: Session, msg: RawMessage) -> Thread:
    """把消息挂到线程。优先 References/In-Reply-To 链；根消息自建线程。"""
    refs = json.loads(msg.refs_json or "[]")
    # 沿引用链找已落库的祖先
    for ref_id in refs + ([msg.in_reply_to] if msg.in_reply_to else []):
        if not ref_id:
            continue
        parent = db.scalar(select(RawMessage).where(RawMessage.message_id == ref_id))
        if parent and parent.thread_id:
            thread = db.get(Thread, parent.thread_id)
            if thread:
                return _attach(db, thread, msg)
    # 同 subject_norm 的既有线程：仅当消息显式回复了该线程内某封邮件才合并（AR-01 防线）
    candidates = db.scalars(
        select(Thread).where(
            Thread.community == msg.community,
            Thread.subject_norm == msg.subject_norm,
        )
    ).all()
    if candidates and msg.in_reply_to:
        for t in candidates:
            in_thread = db.scalar(
                select(RawMessage).where(
                    RawMessage.thread_id == t.id,
                    RawMessage.message_id == msg.in_reply_to,
                )
            )
            if in_thread:
                return _attach(db, thread=t, msg=msg)
    # 无头回复回落（二期 groups.io RSS 源无 References/In-Reply-To 头）：
    # 主题形如回复且无任何引用链时并入同主题最近活跃线程（90 天窗口）。
    # 有头邮件永不进入此分支——AR-01 防线不受影响；无线程头源的信息上限
    # 就是主题，误并风险是降级采集的固有代价（线程爆炸比误并更糟）。
    if candidates and not msg.in_reply_to and not refs \
            and msg.subject_raw.strip().lower().startswith("re:"):
        best = max(candidates,
                   key=lambda t: (t.last_activity_at or t.started_at))  # type: ignore[arg-type]
        activity = (best.last_activity_at or best.started_at)
        age = msg.sent_at - activity.replace(tzinfo=msg.sent_at.tzinfo)
        if age.days <= 90:
            return _attach(db, best, msg)
    # 新线程
    thread = Thread(
        community=msg.community,
        subject_norm=msg.subject_norm,
        root_message_id=msg.message_id,
        started_at=msg.sent_at,
        last_activity_at=msg.sent_at,
        message_count=0,
    )
    db.add(thread)
    db.flush()
    return _attach(db, thread, msg)


def _attach(db: Session, thread: Thread, msg: RawMessage) -> Thread:
    msg.thread_id = thread.id
    thread.message_count += 1
    if msg.sent_at > thread.last_activity_at.replace(tzinfo=msg.sent_at.tzinfo):
        thread.last_activity_at = msg.sent_at
    return thread


def upsert_patch_series(db: Session, msg: RawMessage) -> PatchSeries | None:
    """识别补丁系列与版本。非补丁邮件返回 None。乱序到达安全：唯一键约束去重。

    AR-03 复查修正：Re: 回复是评审意见而非补丁投递（否则同线程同版本
    同序号会撞唯一键）；同 (thread, base, version, index) 的重复投递幂等跳过。
    """
    stripped = msg.subject_raw.strip().lower()
    if stripped.startswith("re:"):
        return None
    if "[patch" not in stripped and "[rfc" not in stripped:
        return None
    base = strip_patch_prefix(msg.subject_raw)
    version = parse_patch_version(msg.subject_raw)
    idx, total = parse_patch_index(msg.subject_raw)
    existing = db.scalar(
        select(PatchSeries).where(PatchSeries.message_id == msg.message_id)
    )
    if existing:
        return existing
    duplicate = db.scalar(
        select(PatchSeries).where(
            PatchSeries.thread_id == msg.thread_id,
            PatchSeries.subject_base == base,
            PatchSeries.version == version,
            PatchSeries.patch_index == idx,
        )
    )
    if duplicate:
        return duplicate
    series = PatchSeries(
        thread_id=msg.thread_id,
        subject_base=base,
        version=version,
        patch_index=idx,
        patch_total=total,
        message_id=msg.message_id,
        sent_at=msg.sent_at,
    )
    db.add(series)
    db.flush()
    return series


def rebuild_thread_stats(db: Session, thread: Thread) -> None:
    """重算参与人数等统计。"""
    senders = db.scalars(
        select(RawMessage.sender_email).where(RawMessage.thread_id == thread.id).distinct()
    ).all()
    thread.participant_count = len([s for s in senders if s])


# ---------------- 跨版本系列关联与缺封检测（REQ-A4/AR-03，§2.3 规则 3/4） ----------------

def token_jaccard(a: str, b: str) -> float:
    ta = set(a.lower().split())
    tb = set(b.lower().split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


SERIES_LINK_SIMILARITY = 0.8  # §2.3 建议值，CQ-02 用夹具校准


def compute_series_links(db: Session) -> int:
    """跨版本系列关联：同社区、base_subject 相似度 ≥ 阈值、作者集合有交集。

    双向写入 series_links_json（线程 id 互链）。返回新建立的链接数。
    CQ-02 评估锚点：版本链精确率/召回率。
    """
    threads = db.scalars(select(Thread)).all()
    series_rows = db.scalars(select(PatchSeries)).all()
    by_thread: dict[int, list[PatchSeries]] = {}
    for s in series_rows:
        by_thread.setdefault(s.thread_id, []).append(s)

    def authors_of(thread_id: int) -> set[str]:
        return {r[0].lower() for r in
                db.execute(select(RawMessage.sender_email).where(
                    RawMessage.thread_id == thread_id).distinct()).all() if r[0]}

    links_added = 0
    thread_list = [t for t in threads if t.id in by_thread]
    for i, t1 in enumerate(thread_list):
        bases1 = {s.subject_base.lower() for s in by_thread[t1.id]}
        for t2 in thread_list[i + 1:]:
            if t1.community != t2.community:
                continue
            bases2 = {s.subject_base.lower() for s in by_thread[t2.id]}
            similar = any(
                b1 == b2 or token_jaccard(b1, b2) >= SERIES_LINK_SIMILARITY
                for b1 in bases1 for b2 in bases2
            )
            if not similar:
                continue
            if not (authors_of(t1.id) & authors_of(t2.id)):
                continue  # 作者无交集不互链（AR-01 防线延伸）
            for a, b in ((t1, t2), (t2, t1)):
                links = set(json.loads(a.series_links_json or "[]"))
                if b.id not in links:
                    links.add(b.id)
                    a.series_links_json = json.dumps(sorted(links))
                    links_added += 1
    db.flush()
    return links_added


def mark_incomplete_series(db: Session) -> int:
    """缺封检测（AR-03）：x/y 系列缺 cover（0）或任一编号 → incomplete_series。

    系列归属不能按 subject_base 分组：cover 常是总标题，单补丁是各自子标题
    （例如 "Add support for X" vs "dt-bindings: ..."），按标题拆组会把完整
    系列误报为缺 cover。这里按 (thread, version, patch_total) 重算完整编号
    集合，并在补齐后清除旧标记。返回新标记线程数。
    """
    series_rows = db.scalars(select(PatchSeries)).all()
    groups: dict[tuple, list[PatchSeries]] = {}
    for s in series_rows:
        groups.setdefault((s.thread_id, s.version, s.patch_total), []).append(s)

    incomplete_by_thread: dict[int, bool] = {}
    for (thread_id, _ver, total), rows in groups.items():
        incomplete_by_thread.setdefault(thread_id, False)
        if not total:
            continue  # 无 x/y 序号的单补丁无法推断系列完整性
        indexes = {r.patch_index for r in rows}
        missing = set(range(total + 1)) - indexes
        if missing:
            incomplete_by_thread[thread_id] = True

    marked = 0
    for thread_id, incomplete in incomplete_by_thread.items():
        thread = db.get(Thread, thread_id)
        if not thread or thread.incomplete_series == incomplete:
            continue
        thread.incomplete_series = incomplete
        if incomplete:
            marked += 1
    db.flush()
    return marked


def post_ingest_linkage(db: Session) -> dict:
    """入库后处理：系列互链 + 缺封标记。collect_service 在 rescore 前调用。"""
    links = compute_series_links(db)
    incomplete = mark_incomplete_series(db)
    db.commit()
    return {"series_links": links, "incomplete_marked": incomplete}
