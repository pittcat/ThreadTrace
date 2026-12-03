"""入库管线（WP-06）：归一化 → 去重(AR-02) → 线程化 → 补丁系列。"""
import json
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import RawMessage
from app.pipeline.normalize import (normalize_subject,
                                    strip_quotes_and_signature)
from app.pipeline.threading import resolve_thread, upsert_patch_series

logger = logging.getLogger(__name__)


def ingest_message(db: Session, community: str, raw: dict, source_key: str,
                   fetch_run_id: int | None = None) -> tuple[RawMessage | None, bool]:
    """返回 (message, created)。created=False 表示去重命中（AR-02）。"""
    subject_norm = normalize_subject(raw["subject"])
    canonical = RawMessage.make_canonical_key(subject_norm, raw["sender_email"], raw["sent_at"])
    mid = raw.get("message_id", "")

    existing = db.scalar(select(RawMessage).where(RawMessage.message_id == mid)) if mid else None
    if existing is None:
        existing = db.scalar(select(RawMessage).where(RawMessage.canonical_key == canonical))
    if existing is not None:
        # 跨列表重复投递：合并 source_ids，不重复入库
        sources = json.loads(existing.source_ids_json or "[]")
        if source_key not in sources:
            sources.append(source_key)
            existing.source_ids_json = json.dumps(sources)
            db.flush()
        return existing, False

    msg = RawMessage(
        community=community,
        message_id=mid,
        canonical_key=canonical,
        subject_norm=subject_norm,
        subject_raw=raw["subject"],
        sender_email=raw["sender_email"],
        sender_name=raw.get("sender_name", ""),
        sent_at=raw["sent_at"],
        in_reply_to=raw.get("in_reply_to", ""),
        refs_json=json.dumps(raw.get("refs", [])),
        body_raw=raw.get("body", ""),
        body_text=strip_quotes_and_signature(raw.get("body", "")),
        source_url=raw.get("source_url", ""),
        source_ids_json=json.dumps([source_key]),
        fetch_run_id=fetch_run_id,
    )
    db.add(msg)
    db.flush()
    resolve_thread(db, msg)
    upsert_patch_series(db, msg)
    return msg, True


def ingest_batch(db: Session, community: str, raws: list[dict], source_key: str,
                 fetch_run_id: int | None = None) -> dict:
    """批量入库，按时间正序缓解乱序（AR-03 仍须安全）。"""
    raws_sorted = sorted(raws, key=lambda r: r.get("sent_at") or 0)
    created = dup = 0
    for raw in raws_sorted:
        _, was_created = ingest_message(db, community, raw, source_key, fetch_run_id)
        if was_created:
            created += 1
        else:
            dup += 1
    db.commit()
    return {"created": created, "duplicates": dup, "total": len(raws)}
