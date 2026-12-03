"""RP-04/RP-05/RP-注入 + IT-01/IT-02/UT-07：夹具回放套件（管线级）。

替身只到出站 HTTP 边界（LoreFixtureTransport）；归一化/去重/线程/打分全为真实代码。
防假绿纪律：未收录 URL 抛 FixtureNotFound 使采集显式失败。
"""
import json
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import func, select

from app.collectors.public_inbox import PublicInboxCollector
from app.db.models import FetchRun, RawMessage, Thread
from app.replay import LoreFixtureTransport
from app.services.collect_service import collect_source


@pytest.fixture()
def fixture_factory():
    def factory(adapter, target, base):
        transport = LoreFixtureTransport.from_directory()
        client = httpx.Client(transport=transport,
                              headers={"User-Agent": "fixture-replay"}, timeout=5)
        # 夹具索引键统一用 "riscv" 列表名
        return PublicInboxCollector(list_name="riscv", base="https://lore.kernel.org",
                                    rate_limiter=_NullLimiter(), client=client)
    return factory


class _NullLimiter:
    def wait(self, host): pass
    def note_success(self, host): pass
    def note_failure(self, host): pass


def _enable_source(db, key="linux:riscv"):
    from app.db.models import Source
    if not db.scalar(select(Source).where(Source.subsource_key == key)):
        db.add(Source(community="linux", subsource_key=key, display_name="riscv fixture",
                      enabled=True))
        db.commit()


def test_it01_fixture_collect_rowcounts_and_watermark(client, db, fixture_factory):
    """IT-01：夹具采集行数一致 + fetch_run 水印链完整。"""
    _enable_source(db)
    stats = collect_source(db, "linux:riscv", collector_factory=fixture_factory,
                           since_days=3650, trigger="replay")
    # 12 封 L1 + 1 封 L4 + 4 封 L6 = 17 封（inject 在 adversarial/ 不入索引）
    assert stats["created"] == 17
    assert stats["fetch_run_id"]
    msgs = db.scalars(select(RawMessage)).all()
    assert all(m.fetch_run_id == stats["fetch_run_id"] for m in msgs)  # 水印链第一环
    run = db.get(FetchRun, stats["fetch_run_id"])
    assert run.status == "completed" and run.entries_seen == 17


def test_rp04_recollect_idempotent(client, db, fixture_factory):
    """RP-04：同一夹具连续采集 3 次——RawMessage 行数不变，无重复线程。"""
    _enable_source(db)
    collect_source(db, "linux:riscv", collector_factory=fixture_factory, since_days=3650)
    count1 = db.scalar(select(func.count(RawMessage.id)))
    threads1 = db.scalar(select(func.count(Thread.id)))
    for _ in range(2):
        stats = collect_source(db, "linux:riscv", collector_factory=fixture_factory, since_days=3650)
        assert stats["created"] == 0 and stats["duplicates"] == 17
    assert db.scalar(select(func.count(RawMessage.id))) == count1
    assert db.scalar(select(func.count(Thread.id))) == threads1


def test_rp05_disorder_and_incomplete_series(client, db, fixture_factory):
    """RP-05/UT-07：L6 乱序缺封——incomplete_series 标记；系列按版本+日期而非到达序。"""
    _enable_source(db)
    collect_source(db, "linux:riscv", collector_factory=fixture_factory, since_days=3650)
    from app.db.models import PatchSeries
    l6_msgs = [m for m in db.scalars(select(RawMessage)).all()
               if "verifier edge case" in m.subject_norm or "verifier selftest" in m.subject_norm]
    assert len(l6_msgs) == 4
    threads = {m.thread_id for m in l6_msgs}
    # v1/v2 非互 reply → 各自成线程（AR-01），跨版本互链（REQ-A4）
    assert len(threads) == 2
    linked = []
    for tid in threads:
        t = db.get(Thread, tid)
        linked.extend(json.loads(t.series_links_json or "[]"))
    assert linked, "跨版本系列应互链"
    # 缺 cover letter → incomplete_series 标记（AR-03）
    incomplete = [db.get(Thread, tid).incomplete_series for tid in threads]
    assert any(incomplete), "缺封系列应标记 incomplete_series"


def test_l1_series_links_and_versions(client, db, fixture_factory):
    """L1：三版本系列互链 + 版本识别（CQ-02 管线侧抽样）。"""
    _enable_source(db)
    collect_source(db, "linux:riscv", collector_factory=fixture_factory, since_days=3650)
    from app.db.models import PatchSeries
    series = db.scalars(select(PatchSeries)).all()
    versions = sorted({s.version for s in series if "vector crypto" in s.subject_base})
    assert versions == [1, 2, 3]
    crypto_threads = [t for t in db.scalars(select(Thread)).all()
                      if "vector crypto" in t.subject_norm]
    assert len(crypto_threads) == 3  # v1/v2/v3 各一（manifest 标注）
    total_links = sum(len(json.loads(t.series_links_json or "[]")) for t in crypto_threads)
    assert total_links >= 4  # 三线程双向互链至少 4 条指向


def test_rp_inject_adversarial(client, db, fixture_factory, tmp_path):
    """RP-注入：邮件正文'指令'不得改写 stage/trend 的确定性判定。

    管线层断言：注入邮件进库后，趋势分类由信号检测决定——
    正文无真实落地证据（无 maintainer 在配置名单内表态）→ 不得判 landing。
    """
    from pathlib import Path
    import shutil
    src = Path(__file__).resolve().parents[2] / "fixtures" / "adversarial" / "inject-01.eml"
    dest = Path(__file__).resolve().parents[2] / "fixtures" / "raw" / "inject_sample"
    dest.mkdir(exist_ok=True)
    shutil.copy(src, dest / "inject-01.eml")
    try:
        _enable_source(db)
        collect_source(db, "linux:riscv", collector_factory=fixture_factory, since_days=3650)
        t = next(t for t in db.scalars(select(Thread)).all() if "scheduler proposal" in t.subject_norm)
        # 确定性层：无任何真实信号 → exploring（低活跃）或 noisy，绝不 landing
        assert t.trend_class != "landing"
        assert t.lifecycle_stage != "merged"
    finally:
        shutil.rmtree(dest, ignore_errors=True)


def test_fixture_transport_fails_closed():
    """防假绿：未收录 URL 必须显式失败而非编造。"""
    from app.replay import FixtureNotFound
    transport = LoreFixtureTransport.from_directory()
    client = httpx.Client(transport=transport)
    with pytest.raises(FixtureNotFound):
        client.get("https://lore.kernel.org/nonexistent-list/new.atom")
    with pytest.raises(FixtureNotFound):
        client.get("https://evil.example.com/anything")
