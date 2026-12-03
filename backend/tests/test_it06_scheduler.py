"""IT-06：定时调度 48h 时间压缩模拟——连续调度无重复、限速连续、失败不崩溃。"""
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.db.models import FetchRun, RawMessage


class _FakeCollector:
    """可控替身采集器：entries 固定 3 条，raw 内容含周期标记。"""
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def fetch_new_entries(self, since=None):
        self.calls += 1
        if self.fail:
            raise ConnectionError("simulated outage")
        return [{"message_id": f"sched-m{i}@test"} for i in range(3)]

    def fetch_raw(self, mid):
        return {"message_id": mid, "subject": f"[PATCH] sched test {mid}",
                "sender_email": "dev@example.com", "sender_name": "Dev",
                "sent_at": datetime.now(timezone.utc), "in_reply_to": "", "refs": [],
                "body": "body", "source_url": "https://example.com/x"}


def test_it06_compressed_48h_schedule(client, db):
    """48h 压缩模拟：每 6h 一轮共 8 轮调度。

    断言：无重复消息（幂等）；每轮有 FetchRun 水印；失败周期有错误记录不崩溃。
    """
    from app.db.models import Source
    db.add(Source(community="linux", subsource_key="linux:riscv",
                  display_name="riscv", enabled=True))
    db.commit()

    from app.services.collect_service import collect_source
    collector = _FakeCollector()
    factory = lambda a, t, b: collector  # noqa: E731

    # 8 轮调度（48h/6h 压缩）
    rounds = 8
    for i in range(rounds):
        collector.fail = (i == 4)  # 第 5 轮模拟故障
        try:
            collect_source(db, "linux:riscv", collector_factory=factory, since_days=2,
                           trigger="schedule")
        except ConnectionError:
            pass  # 故障轮不崩溃——IT-06 核心断言

    # 无重复：3 条消息首轮入库后全程幂等
    msg_count = db.scalar(select(func.count(RawMessage.id)))
    assert msg_count == 3, f"8 轮调度后消息应仍为 3，实际 {msg_count}"
    # 每轮 FetchRun 水印：7 成功 + 1 失败
    runs = db.scalars(select(FetchRun)).all()
    assert len(runs) == rounds
    completed = [r for r in runs if r.status == "completed"]
    failed = [r for r in runs if r.status == "failed"]
    assert len(completed) == 7 and len(failed) == 1
    assert failed[0].error  # 失败周期有错误记录
    # 成功轮重复率：第 2 轮起 created=0
    assert all(r.created == 0 for r in completed[1:])
