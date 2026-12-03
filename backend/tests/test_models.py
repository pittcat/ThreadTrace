"""UT-01/UT-02: 数据模型与去重/线程化基础。"""
from datetime import datetime, timezone

from app.db.models import RawMessage


def test_canonical_key_stable():
    at = datetime(2025, 12, 1, 10, 0, tzinfo=timezone.utc)
    k1 = RawMessage.make_canonical_key("[PATCH] foo", "a@b.com", at)
    k2 = RawMessage.make_canonical_key("[PATCH] foo", "a@b.com", at)
    assert k1 == k2 and len(k1) == 40


def test_canonical_key_case_insensitive_sender():
    at = datetime(2025, 12, 1, 10, 0, tzinfo=timezone.utc)
    k1 = RawMessage.make_canonical_key("subj", "A@b.com", at)
    k2 = RawMessage.make_canonical_key("subj", "a@b.com", at)
    assert k1 == k2


def test_canonical_key_6h_bucket_merges_nearby():
    a = datetime(2025, 12, 1, 10, 0, tzinfo=timezone.utc)
    b = datetime(2025, 12, 1, 11, 0, tzinfo=timezone.utc)  # 同 6h 桶
    assert RawMessage.make_canonical_key("s", "x@y", a) == RawMessage.make_canonical_key("s", "x@y", b)
