"""演示数据灌注：夹具采集 + 日期平移到最近窗口。

夹具原始日期固定在 2025-11（确定性要求）；演示时平移使最新活动≈现在，
保证日报/周报/月报窗口内有活跃数据。平移只改 sent_at/派生时间戳，
不改内容——演示库与夹具库语义一致。
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.db.models import PatchSeries, RawMessage, Source, Thread
from app.replay import LoreFixtureTransport
from app.collectors.public_inbox import PublicInboxCollector
from app.services.collect_service import collect_source

DB = sys.argv[1] if len(sys.argv) > 1 else "backend/threadtrace.db"


class NL:
    def wait(self, h): pass
    def note_success(self, h): pass
    def note_failure(self, h): pass


def factory(adapter, target, base):
    return PublicInboxCollector(
        list_name="riscv",
        client=httpx.Client(transport=LoreFixtureTransport.from_directory()),
        rate_limiter=NL())


engine = create_engine(f"sqlite:///{DB}", connect_args={"check_same_thread": False})
Base.metadata.create_all(engine)
db = sessionmaker(bind=engine)()

if not db.scalar(select(Source).where(Source.subsource_key == "linux:riscv")):
    db.add(Source(community="linux", subsource_key="linux:riscv", display_name="RISC-V", enabled=True))
    db.commit()

stats = collect_source(db, "linux:riscv", collector_factory=factory, since_days=3650)
print(f"collect: {stats['created']} created")

# 日期平移：最新 sent_at → 现在，保持相对间距
msgs = db.scalars(select(RawMessage)).all()
if msgs:
    def aware(dt):
        return dt if dt.tzinfo is None else dt.replace(tzinfo=None)
    latest = max(aware(m.sent_at) for m in msgs)
    delta = datetime.utcnow() - latest - timedelta(hours=2)
    for m in msgs:
        m.sent_at = aware(m.sent_at) + delta
    for t in db.scalars(select(Thread)).all():
        t.started_at = aware(t.started_at) + delta
        t.last_activity_at = aware(t.last_activity_at) + delta
    for s in db.scalars(select(PatchSeries)).all():
        s.sent_at = aware(s.sent_at) + delta
    db.commit()
    print(f"dates shifted by {delta.days}d {delta.seconds//3600}h")

# 重算（平移后 stall_days 等时效字段需刷新）
from app.scoring.service import rescore_threads
rescore_threads(db)
print("rescored")

# 生成报告（全确定性，无需 LLM）
from app.reports.daily import generate_daily
from app.reports.weekly import generate_weekly
from app.reports.monthly import generate_monthly
now = datetime.now(timezone.utc)
generate_daily(db, now.strftime("%Y-%m-%d"))
iso = now.isocalendar()
generate_weekly(db, f"{iso[0]}-W{iso[1]:02d}")
generate_monthly(db, now.strftime("%Y-%m"))
print("reports generated: daily/weekly/monthly")
db.close()
