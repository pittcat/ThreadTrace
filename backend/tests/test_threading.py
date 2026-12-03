"""UT-02: 线程化与补丁版本（含 AR-01/AR-03 对抗断言）。"""
import os
os.environ.setdefault("TT_DB_PATH", ":memory:")

import pytest
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.db.models import PatchSeries, RawMessage, Thread
from app.pipeline.threading import (mark_incomplete_series, resolve_thread,
                                    upsert_patch_series)


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def make_msg(mid, subject, in_reply_to="", refs=None, minutes=0, sender="a@b.c",
             norm=None):
    at = datetime(2025, 12, 1, 9, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes)
    norm = norm or subject.lower()
    m = RawMessage(
        community="linux", message_id=mid,
        canonical_key=RawMessage.make_canonical_key(norm, sender, at),
        subject_norm=norm, subject_raw=subject,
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


def _ingest_patch_message(db, msg):
    db.add(msg)
    db.flush()
    thread = resolve_thread(db, msg)
    upsert_patch_series(db, msg)
    return thread


def test_ar03_cover_with_distinct_patch_subjects_not_incomplete(db):
    """封面标题与单补丁标题不同是常态；同一 x/y 系列不得误报缺封。"""
    cover = make_msg("<c@x>", "[PATCH v5 0/2] Add support for MIPS P8700")
    p1 = make_msg("<p1@x>", "[PATCH v5 1/2] dt-bindings: riscv: cpus: add mips,p8700",
                  in_reply_to="<c@x>", refs=["<c@x>"], minutes=1)
    p2 = make_msg("<p2@x>", "[PATCH v5 2/2] riscv: dts: mips: add Boston board",
                  in_reply_to="<c@x>", refs=["<c@x>"], minutes=2)
    thread = _ingest_patch_message(db, cover)
    _ingest_patch_message(db, p1)
    _ingest_patch_message(db, p2)
    mark_incomplete_series(db)
    assert not db.get(Thread, thread.id).incomplete_series


def test_ar03_incomplete_flag_recomputed_when_missing_patch_arrives(db):
    cover = make_msg("<c2@x>", "[PATCH v2 0/2] bpf: fix verifier edge case")
    p1 = make_msg("<v2p1@x>", "[PATCH v2 1/2] bpf: fix verifier edge case",
                  in_reply_to="<c2@x>", refs=["<c2@x>"], minutes=1)
    thread = _ingest_patch_message(db, cover)
    _ingest_patch_message(db, p1)
    mark_incomplete_series(db)
    assert db.get(Thread, thread.id).incomplete_series

    p2 = make_msg("<v2p2@x>", "[PATCH v2 2/2] bpf: verifier selftest",
                  in_reply_to="<c2@x>", refs=["<c2@x>"], minutes=2)
    _ingest_patch_message(db, p2)
    mark_incomplete_series(db)
    assert not db.get(Thread, thread.id).incomplete_series


def test_headerless_reply_merges_into_recent_subject_thread(db):
    """无头回复回落（groups.io RSS 源）：Re: 主题无引用链时并入同主题线程。"""
    root = make_msg("groupsio-devel-100", "CoAP Server on non-IP networks",
                     norm="coap server on non-ip networks")
    db.add(root); db.flush()
    t_root = resolve_thread(db, root)
    # RSS 采集的回复：无任何线程头，只有 Re: 主题
    reply = make_msg("groupsio-devel-101", "Re: CoAP Server on non-IP networks",
                     in_reply_to="", refs=[], minutes=30, sender="c@d.e",
                     norm="coap server on non-ip networks")
    db.add(reply); db.flush()
    t_reply = resolve_thread(db, reply)
    assert t_reply.id == t_root.id
    assert t_root.message_count == 2


def test_headerless_non_reply_never_merges(db):
    """AR-01 防线：非回复形态的无头消息必须自立线程，不得按主题合并。"""
    first = make_msg("groupsio-devel-200", "Nominations now open")
    db.add(first); db.flush()
    t_first = resolve_thread(db, first)
    # 同主题但非 Re: 形态（如周期性议程邮件）——不合并
    second = make_msg("groupsio-devel-201", "Nominations now open",
                      in_reply_to="", refs=[], minutes=40, sender="c@d.e")
    db.add(second); db.flush()
    t_second = resolve_thread(db, second)
    assert t_second.id != t_first.id


def test_headerless_reply_stale_thread_not_merged(db):
    """90 天窗口外的同主题老线程不吸纳新回复（防僵尸主题误并）。"""
    from datetime import timedelta as td
    root = make_msg("groupsio-devel-300", "Re: recurring topic", norm="recurring topic")
    db.add(root); db.flush()
    t_root = resolve_thread(db, root)
    # 人为老化线程活动时间
    t_root.last_activity_at = t_root.last_activity_at - td(days=120)
    db.flush()
    reply = make_msg("groupsio-devel-301", "Re: recurring topic",
                     in_reply_to="", refs=[], minutes=50, sender="c@d.e",
                     norm="recurring topic")
    db.add(reply); db.flush()
    t_reply = resolve_thread(db, reply)
    assert t_reply.id != t_root.id


def test_headered_reply_unaffected_by_fallback(db):
    """有引用头的回复走标准链，不触发无头回落——即使指向不存在的父id也不误并。"""
    root = make_msg("<real1@x>", "threading model discussion",
                     norm="threading model discussion")
    db.add(root); db.flush()
    t_root = resolve_thread(db, root)
    # 有 In-Reply-To 但父消息不在库中：不能并入同主题线程（保持 AR-01 严格语义）
    orphan = make_msg("<real2@x>", "Re: threading model discussion",
                      in_reply_to="<nonexistent@x>", refs=["<nonexistent@x>"], minutes=20,
                      sender="c@d.e", norm="threading model discussion")
    db.add(orphan); db.flush()
    t_orphan = resolve_thread(db, orphan)
    assert t_orphan.id != t_root.id
