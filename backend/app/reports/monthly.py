"""月报生成（WP-19，I-09 裁决 2026-12-03 纳入一期）。

月报的不可替代价值 = 二阶变化：周报告诉你"发生了什么"，
月报告诉你"正在发生的事情正在怎样变化"。八栏目全确定性实现：

1. 月度数字：体量/过滤比/分析成功率元统计
2. 趋势迁移矩阵：周内重放重建（AR-13 标注"重建值"），毕业/退烧/振荡三类重点
3. 落地聚类节奏：落地证据按 ISO 周分布——合并窗口节奏自然显形，不硬编码日历
4. 跟踪池月度弧线：钉住线程月内叙事（I-08 复核标注）
5. 降噪复盘：误杀嫌疑挂规则名，区分"过滤时即错"与"事后证据变化"（AR-13 纪律）
6. 术语成熟轨迹：月内新现且复现 ≥3 = 话语中确立的概念
7. 下月观察清单：高版本+维护者参与未落地 = 临近决策点；加速度上升线程
8. 月度精选 Top-N：全月"只读五条就读这些"
"""
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.provenance import story_reportable
from app.db.models import (NoiseEntry, Pin, PatchSeries, RawMessage, Report,
                           Story, Term, Thread, is_noise_skip_story)
from app.reports.daily import build_story_item
from app.scoring.engine import (classify_trend, detect_signals,
                                maintainer_emails)
from app.scoring.service import load_weights

logger = logging.getLogger(__name__)

MONTHLY_TOP_N = 8
OSCILLATION_MIN_TRANSITIONS = 2
TERM_MATURATION_MIN_OCCURRENCE = 3


def month_window(month_key: str) -> tuple[datetime, datetime]:
    """month_key 形如 2025-12。返回 [月初, 次月初) UTC 半开。"""
    start = datetime.strptime(month_key, "%Y-%m").replace(tzinfo=timezone.utc)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start, end


def iso_week_boundaries(start: datetime, end: datetime) -> list[datetime]:
    """月窗内的 ISO 周边界（周一 00:00Z），含月末终点。用于逐周重放。"""
    # 对齐到 start 之前或之后的第一个周一
    days_since_monday = start.weekday()
    first_monday = start - timedelta(days=days_since_monday)
    boundaries = []
    cur = first_monday
    while cur <= end:
        if cur > start:
            boundaries.append(cur)
        cur += timedelta(days=7)
    if not boundaries or boundaries[-1] < end:
        boundaries.append(end)
    return boundaries


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


# ---------------- 趋势重放引擎（AR-13：重建值标注） ----------------

def replay_trend_at(thread_msgs: list[dict], maintainer_set: set[str],
                    series_rows: list[PatchSeries], cutoff: datetime) -> str | None:
    """只用 sent_at < cutoff 的消息重放确定性趋势分类。

    重建偏差说明（AR-13）：按发送时间而非采集时间重放——周日晚发送周一采集的
    邮件会被归入上周，这是文档化并接受的方法论偏差，全部输出标注"重建值"。
    """
    msgs = [m for m in thread_msgs if aware(m["sent_at"]) < cutoff]
    if not msgs:
        return None
    signals = detect_signals(msgs, maintainer_set)
    versions = {s.version for s in series_rows if aware(s.sent_at) < cutoff}
    version_count = max(versions) if versions else 0
    participants = len({(m.get("sender_email") or "").lower() for m in msgs if m.get("sender_email")})
    last_activity = max(aware(m["sent_at"]) for m in msgs)
    stall_days = (cutoff - last_activity).total_seconds() / 86400.0
    trend, _reason = classify_trend(signals, version_count, len(msgs),
                                    participants, stall_days)
    return trend


def compute_migration_matrix(db: Session, active: list[Thread],
                             boundaries: list[datetime]) -> dict:
    """逐周重放全部活跃线程的趋势分类，生成迁移矩阵。

    输出：每线程的周序列 + 迁移事件；毕业/退烧/振荡三类重点清单。
    """
    all_series = db.scalars(select(PatchSeries)).all()
    series_by_thread: dict[int, list[PatchSeries]] = {}
    for s in all_series:
        series_by_thread.setdefault(s.thread_id, []).append(s)

    maintainer_cache: dict[str, set[str]] = {}
    sequences = []
    graduated, cooled, oscillating = [], [], []
    transition_counts: dict[str, int] = {}

    for t in active:
        if t.community not in maintainer_cache:
            maintainer_cache[t.community] = maintainer_emails(t.community)
        msgs = [{"sender_email": m.sender_email, "body": m.body_text or m.body_raw,
                 "sent_at": m.sent_at, "in_reply_to": m.in_reply_to}
                for m in db.scalars(select(RawMessage).where(
                    RawMessage.thread_id == t.id).order_by(RawMessage.sent_at)).all()]
        if not msgs:
            continue
        series_rows = series_by_thread.get(t.id, [])
        seq: list[dict] = []
        for boundary in boundaries:
            trend = replay_trend_at(msgs, maintainer_cache[t.community],
                                    series_rows, boundary)
            if trend is not None:
                seq.append({"at": boundary.isoformat(), "trend": trend})
        if len(seq) < 2:
            continue

        transitions = []
        for i in range(1, len(seq)):
            if seq[i]["trend"] != seq[i - 1]["trend"]:
                key = f"{seq[i - 1]['trend']}->{seq[i]['trend']}"
                transition_counts[key] = transition_counts.get(key, 0) + 1
                transitions.append({"at": seq[i]["at"], "from": seq[i - 1]["trend"],
                                    "to": seq[i]["trend"]})
        entry = {
            "thread_id": t.id, "subject": t.subject_norm,
            "community": t.community,
            "sequence": [{"at": s["at"], "trend": s["trend"]} for s in seq],
            "transitions": transitions,
            "reconstructed": True,  # AR-13：全部标注重建值
        }
        sequences.append(entry)
        first_trend, last_trend = seq[0]["trend"], seq[-1]["trend"]
        if len(transitions) >= OSCILLATION_MIN_TRANSITIONS:
            oscillating.append(entry)
        elif last_trend == "landing" and first_trend != "landing":
            graduated.append(entry)
        elif last_trend == "noisy" and first_trend in ("landing", "exploring"):
            cooled.append(entry)

    return {
        "transition_counts": transition_counts,
        "graduated": graduated,      # 本月毕业：非落地 → 落地且月末保持
        "cooled": cooled,            # 本月退烧：落地/探索 → 热闹但落地弱
        "oscillating": oscillating,  # 振荡：≥2 次迁移——证据混杂的高价值信号
        "sequences": sequences,
        "methodology": "按消息 sent_at 逐周重放确定性分类重建（AR-13：重建值，非当时实见）",
    }


# ---------------- 降噪复盘（CQ-04 仪表盘） ----------------

def noise_retrospective(db: Session, start: datetime, end: datetime) -> list[dict]:
    """月初被过滤、月内却显重要迹象的线程——误杀嫌疑，挂规则名。

    AR-13 纪律：区分两类——
    - wrong_at_filter_time：重要性证据在过滤决定之前已存在（过滤时即错）
    - evidence_evolved：证据在过滤之后才出现（事后变化，原决定或正确）
    """
    entries = db.scalars(select(NoiseEntry)).all()
    suspects = []
    for n in entries:
        t = db.get(Thread, n.thread_id)
        if not t:
            continue
        msgs = db.scalars(select(RawMessage).where(
            RawMessage.thread_id == t.id).order_by(RawMessage.sent_at)).all()
        if not msgs:
            continue
        maintainers = maintainer_emails(t.community)
        month_msgs = [m for m in msgs if start <= aware(m.sent_at) < end]
        if not month_msgs:
            continue

        evidence = []
        wrong_at_filter_time = False
        filter_at = aware(n.created_at)
        for m in month_msgs:
            body = (m.body_text or m.body_raw or "")[:4000]
            sender = (m.sender_email or "").lower()
            from app.scoring.engine import (LANDED_RE, MAINTAINER_POSITIVE_RE)
            hit = None
            if sender in maintainers and MAINTAINER_POSITIVE_RE.search(body):
                hit = "维护者正向表态"
            elif LANDED_RE.search(body):
                hit = "落地证据措辞"
            if hit:
                evidence.append({
                    "at": aware(m.sent_at).isoformat(), "kind": hit,
                    "message_id": m.message_id,
                })
                if aware(m.sent_at) < filter_at:
                    wrong_at_filter_time = True
        growth = len(month_msgs) >= 5
        if evidence or growth:
            suspects.append({
                "thread_id": t.id, "subject": t.subject_norm,
                "community": t.community,
                "rule_name": n.rule_name,  # REQ-B4：必须挂规则名
                "classification": "wrong_at_filter_time" if wrong_at_filter_time else "evidence_evolved",
                "evidence": evidence[:5],
                "message_growth": len(month_msgs),
                "reconstructed": True,
            })
    suspects.sort(key=lambda s: (s["classification"] != "wrong_at_filter_time",
                                 -len(s["evidence"])))
    return suspects


# ---------------- 下月观察清单 ----------------

def build_watchlist(db: Session, active: list[Thread], start: datetime, end: datetime) -> list[dict]:
    """临近决策点 + 加速度上升线程。确定性规则，理由必录。"""
    watch = []
    half = start + (end - start) / 2
    all_series = db.scalars(select(PatchSeries)).all()
    series_by_thread: dict[int, list[PatchSeries]] = {}
    for s in all_series:
        series_by_thread.setdefault(s.thread_id, []).append(s)

    for t in active:
        msgs = db.scalars(select(RawMessage).where(
            RawMessage.thread_id == t.id).order_by(RawMessage.sent_at)).all()
        reasons = []
        series_rows = series_by_thread.get(t.id, [])
        versions = {s.version for s in series_rows}
        signals = detect_signals(
            [{"sender_email": m.sender_email, "body": m.body_text or m.body_raw,
              "sent_at": m.sent_at, "in_reply_to": m.in_reply_to} for m in msgs],
            maintainer_emails(t.community))
        if (len(versions) >= 2 and signals["maintainer_positive"]
                and not signals["landed_evidence"]):
            reasons.append(f"已迭代 v{max(versions)} 且维护者正向但未落地——临近合并决策点")
        early = [m for m in msgs if aware(m.sent_at) < half]
        late = [m for m in msgs if aware(m.sent_at) >= half]
        if len(early) >= 2 and len(late) >= len(early) * 2 and len(late) >= 4:
            reasons.append(f"讨论加速度上升（前半月 {len(early)} → 后半月 {len(late)} 封）")
        if signals["maintainer_negative"] and t.lifecycle_stage == "maintainer_block":
            reasons.append("维护者提出硬约束——下月观察作者是否调整思路")
        if reasons:
            watch.append({
                "thread_id": t.id, "subject": t.subject_norm,
                "community": t.community, "reasons": reasons,
                "trend_class": t.trend_class, "lifecycle_stage": t.lifecycle_stage,
            })
    return watch


# ---------------- 主生成入口 ----------------

def generate_monthly(db: Session, month_key: str) -> dict:
    start, end = month_window(month_key)
    weights = load_weights(db)
    boundaries = iso_week_boundaries(start, end)

    all_threads = db.scalars(select(Thread)).all()
    active = [t for t in all_threads
              if aware(t.started_at) < end and aware(t.last_activity_at) >= start]

    noise_ids = {n.thread_id for n in db.scalars(select(NoiseEntry)).all()}
    pinned = db.scalars(select(Pin)).all()

    stories_by_thread: dict[int, Story] = {}
    for t in active:
        s = db.scalar(select(Story).where(Story.thread_id == t.id))
        if s is not None:
            stories_by_thread[t.id] = s

    # ---------- 1. 月度数字 ----------
    month_msgs = db.scalars(select(RawMessage).where(
        RawMessage.sent_at >= start, RawMessage.sent_at < end)).all()
    mock_excluded_count = sum(
        1 for s in stories_by_thread.values()
        if s.status == "completed" and not story_reportable(db, s)
    )
    completed = sum(
        1 for s in stories_by_thread.values()
        if s.status == "completed" and story_reportable(db, s)
    )
    # 降噪门控跳过不是分析失败——不能计入失败数（否则成功率被跳过量拉低）
    failed = sum(1 for s in stories_by_thread.values()
                 if s.status == "failed" and not is_noise_skip_story(s))
    skipped = sum(1 for s in stories_by_thread.values() if is_noise_skip_story(s))
    terms = db.scalars(select(Term)).all()
    new_terms_month = [t for t in terms
                       if t.created_at and start <= aware(t.created_at) < end]
    numbers = {
        "threads_active": len(active),
        "messages_collected": len(month_msgs),
        "stories_completed": completed,
        "stories_failed": failed,
        "stories_noise_skipped": skipped,
        "stories_mock_excluded": mock_excluded_count,
        "analysis_success_rate": round(completed / max(completed + failed, 1) * 100, 1),
        "noise_filtered": len([t for t in active if t.id in noise_ids]),
        "noise_ratio": round(len([t for t in active if t.id in noise_ids]) / max(len(active), 1) * 100, 1),
        "terms_new": len(new_terms_month),
        "terms_reviewed_total": len([t for t in terms if t.status == "reviewed"]),
        "pins_total": len(pinned),
    }

    # ---------- 2. 趋势迁移矩阵 ----------
    migration = compute_migration_matrix(db, active, boundaries)

    # ---------- 3. 落地聚类节奏 ----------
    from app.scoring.engine import LANDED_RE
    landing_clusters: dict[str, int] = {}
    for t in active:
        msgs = db.scalars(select(RawMessage).where(
            RawMessage.thread_id == t.id).order_by(RawMessage.sent_at)).all()
        for m in msgs:
            if not (start <= aware(m.sent_at) < end):
                continue
            body = (m.body_text or m.body_raw or "")[:4000]
            if LANDED_RE.search(body):
                iso = aware(m.sent_at).isocalendar()
                week_key = f"{iso[0]}-W{iso[1]:02d}"
                landing_clusters[week_key] = landing_clusters.get(week_key, 0) + 1
                break  # 每线程只记首次落地证据
    landing_rhythm = {
        "by_week": sorted([{"week": k, "first_landing_threads": v}
                           for k, v in landing_clusters.items()], key=lambda x: x["week"]),
        "note": "落地证据的周分布——合并窗口节奏自然显形；未硬编码发布日历（防腐数据纪律）",
    }

    # ---------- 4. 跟踪池月度弧线 ----------
    tracking = []
    for pin in pinned:
        t = db.get(Thread, pin.thread_id)
        if not t:
            continue
        story = stories_by_thread.get(t.id) or db.scalar(
            select(Story).where(Story.thread_id == t.id))
        if story and not story_reportable(db, story):
            story = None  # 钉住条目保留，但 mock 分析字段不作为正式内容使用
        seq_entry = next((s for s in migration["sequences"] if s["thread_id"] == t.id), None)
        lifecycle = json.loads(story.lifecycle_json or "[]") if story else []
        msgs = db.scalars(select(RawMessage).where(RawMessage.thread_id == t.id)).all()
        versions = sorted({s.version for s in db.scalars(
            select(PatchSeries).where(PatchSeries.thread_id == t.id)).all()})
        tracking.append({
            "thread_id": t.id,
            "title": (story.title if story and story.title else t.subject_norm),
            "pinned_at": pin.created_at.isoformat(),
            "current_stage": t.lifecycle_stage,
            "month_arc": {
                "trend_sequence": seq_entry["sequence"] if seq_entry else [],
                "transitions": seq_entry["transitions"] if seq_entry else [],
                "versions_seen": versions,
                "message_count": len(msgs),
                "lifecycle": lifecycle,
                "reconstruction_note": "模型重建，需复核" if lifecycle else "",  # I-08/CQ-07
            },
            "active_this_month": bool(seq_entry),
        })

    # ---------- 5. 降噪复盘 ----------
    retro = noise_retrospective(db, start, end)

    # ---------- 6. 术语成熟轨迹 ----------
    maturing = [
        {"term": t.term, "brief": t.brief, "occurrence_count": t.occurrence_count,
         "status": t.status, "difficulty": t.difficulty,
         "first_seen_month": aware(t.created_at).strftime("%Y-%m") if t.created_at else ""}
        for t in terms
        if t.created_at and start <= aware(t.created_at) < end
        and t.occurrence_count >= TERM_MATURATION_MIN_OCCURRENCE
    ]
    maturing.sort(key=lambda x: -x["occurrence_count"])
    term_note = ("复现 ≥%d 次的月内新词 = 正在社区话语中确立的概念；"
                 "跨社区桥接术语检测留待后续版本（需术语-线程关联建模）" % TERM_MATURATION_MIN_OCCURRENCE)

    # ---------- 7. 下月观察清单 ----------
    watchlist = build_watchlist(db, active, start, end)

    # ---------- 8. 月度精选 ----------
    items = []
    for t in active:
        story = stories_by_thread.get(t.id)
        if (story and story.status == "completed" and story_reportable(db, story)
                and t.id not in noise_ids):
            items.append(build_story_item(db, story, t, weights, "standard"))
    items.sort(key=lambda x: x["sort_score"], reverse=True)
    selection = items[:MONTHLY_TOP_N]

    generation_run_id = str(uuid.uuid4())
    content = {
        "kind": "monthly",
        "month": month_key,
        "window": {"start": start.isoformat(), "end": end.isoformat(),
                   "semantics": "utc_half_open"},
        "numbers": numbers,
        "mock_excluded_count": mock_excluded_count,
        "migration_matrix": migration,
        "landing_rhythm": landing_rhythm,
        "tracking_arcs": tracking,
        "noise_retrospective": retro,
        "term_maturation": {"maturing": maturing, "note": term_note,
                            "new_total": len(new_terms_month)},
        "watchlist": watchlist,
        "selection": selection,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generation_run_id": generation_run_id,
    }

    report = db.scalar(select(Report).where(Report.kind == "monthly",
                                            Report.period_key == month_key))
    if report is None:
        report = Report(kind="monthly", period_key=month_key)
        db.add(report)
    report.content_json = json.dumps(content, ensure_ascii=False)
    report.generation_run_id = generation_run_id
    report.generated_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("monthly report %s: %s active, %s graduated, %s suspects, run=%s",
                month_key, len(active), len(migration["graduated"]),
                len(retro), generation_run_id[:8])
    return content
