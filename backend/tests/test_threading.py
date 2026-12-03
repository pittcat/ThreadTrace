"""UT-02: 线程化与补丁版本（含 AR-01/AR-03 对抗断言）。"""
import os
os.environ.setdefault("TT_DB_PATH", ":memory:")

import pytest
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.db.models import PatchSeries, RawMessage, Thread
from app.pipeline.threading import resolve_thread, upsert_patch_series


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def make_msg(mid, subject, in_reply_to="", refs=None, minutes=0, sender="a@b.c"):
    at = datetime(2025, 12, 1, 9, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes)
    m = RawMessage(
        community="linux", message_id=mid,
        canonical_key=RawMessage.make_canonical_key(subject.lower(), sender, at),
        subject_norm=subject.lower(), subject_raw=subject,
        sender_email=sender, sent_at=at, in_reply_to=in_reply_to,
        refs_json=str(refs or []).replace("'", '"'), body_raw="x", body_text="x",
    )
    return m


def test_reply_attaches_to_parent_thread(db):
    root = make_msg("<m1@x>", "[PATCH] add foo driver")
    db.add(root); db.flush()
    t1 = resolve_thread(db, root)
    reply = make_msg("<m2@x>", "Re: [PATCH] add foo driver", in_reply_to="<m1@x>", minutes=5)
    db.add(reply); db.flush()
    t2 = resolve_thread(db, reply)
    assert t1.id == t2.id
    assert t2.message_count == 2


def test_ar01_same_subject_different_threads_not_merged(db):
    """同主题、无引用关系的两封根邮件必须分属两个线程。"""
    a = make_msg("<a1@x>", "[PATCH] net: fix race", sender="dev1@x.com")
    b = make_msg("<b1@y>", "[PATCH] net: fix race", minutes=30, sender="dev2@y.com")
    db.add_all([a, b]); db.flush()
    ta = resolve_thread(db, a)
    tb = resolve_thread(db, b)
    assert ta.id != tb.id


def test_patch_version_and_index(db):
    msg = make_msg("<p1@x>", "[PATCH v3 2/5] sched: rework")
    db.add(msg); db.flush()
    resolve_thread(db, msg)
    series = upsert_patch_series(db, msg)
    assert series.version == 3 and series.patch_index == 2 and series.patch_total == 5
    assert series.subject_base == "sched: rework"


def test_non_patch_returns_none(db):
    msg = make_msg("<n1@x>", "linux-next: build failure")
    db.add(msg); db.flush()
    resolve_thread(db, msg)
    assert upsert_patch_series(db, msg) is None
