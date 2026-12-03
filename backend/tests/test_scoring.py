"""UT-04/UT-10/CQ-04/CQ-06 单元验证：限速、打分、降噪、趋势分类确定性。"""
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.collectors.ratelimit import HostRateLimiter
from app.scoring.engine import (classify_lifecycle, classify_noise, classify_trend,
                                detect_signals, embedded_relevance_weighted,
                                base_score, maintainer_emails, match_domain_tags)


# ---------- UT-04 限速 ----------
def test_rate_limiter_math():
    """令牌桶数学期望：0.05s 间隔（测试加速）下第 5 次完成时间 ≥ 0.19s。"""
    limiter = HostRateLimiter(min_interval=0.05)
    start = time.monotonic()
    for _ in range(5):
        limiter.wait("lore.kernel.org")
    elapsed = time.monotonic() - start
    assert elapsed >= 0.19
    assert len(limiter.wait_events) >= 3  # 等待记录存在（IT-06 证据面）


def test_rate_limiter_backoff_on_failure():
    limiter = HostRateLimiter(min_interval=2.0)
    limiter.note_failure("lore.kernel.org")  # 429 退避 ×4
    assert limiter.min_interval == 8.0
    limiter.note_success("lore.kernel.org")
    assert limiter.min_interval == 2.0


# ---------- UT-10 打分手算一致 ----------
def test_embedded_relevance_hand_computed():
    # 2 hits → strength 1.0；weight 8/10=0.8 贡献；归一化 /3 → 26.7
    score = embedded_relevance_weighted({"riscv": 2}, {"riscv": 8})
    assert score == pytest.approx(26.7, abs=0.1)
    # 权重变更即时反映：riscv 拉满 10 → 33.3
    score2 = embedded_relevance_weighted({"riscv": 2}, {"riscv": 10})
    assert score2 == pytest.approx(33.3, abs=0.1)
    assert score2 > score  # IT-07 方向断言的基础
    # 1 hit → strength 0.5
    assert embedded_relevance_weighted({"riscv": 1}, {"riscv": 8}) == pytest.approx(13.3, abs=0.1)
    # 无命中 → 0
    assert embedded_relevance_weighted({}, {"riscv": 10}) == 0.0
    # 封顶 100
    big = embedded_relevance_weighted({"riscv": 9, "ebpf": 9, "mm": 9, "sched": 9},
                                      {"riscv": 10, "ebpf": 10, "mm": 10, "sched": 10})
    assert big == 100.0


def test_base_score_rules():
    features = {"is_patch_series": True, "version_count": 3, "is_rfc": False,
                "maintainer_participation": True, "interest_tag_hits": ["riscv"],
                "trivial_cleanup": False, "message_count": 10}
    score, rules = base_score(features)
    # 2.0(patch) + 1.5(v3 capped) + 2.0(maintainer) + 0.5(tag) + 1.0(active) = 7.0
    assert score == 7.0
    assert "maintainer_participation:+2" in rules
    # 纯清理负分
    neg, _ = base_score({"trivial_cleanup": True})
    assert neg == -3.0


# ---------- REQ-B4 降噪规则名 ----------
def test_noise_rules_named():
    rule, _ = classify_noise("[PATCH] fix typo in comment", base=5.0)
    assert rule == "trivial_cleanup"
    rule, _ = classify_noise("linux-next: build warning resolved", base=5.0)
    assert rule == "linux_next_routine"
    rule, _ = classify_noise("[GIT PULL] riscv fixes", base=5.0)
    assert rule == "git_pull_routine"
    rule, _ = classify_noise("[PATCH] real feature work", base=0.2)
    assert rule == "below_threshold"
    rule, _ = classify_noise("[PATCH v3] bpf: verifier hardening", base=5.0)
    assert rule == ""  # 非噪声


# ---------- CQ-06/AR-04 趋势分类 ----------
def _signals(**kw):
    base = {"landed_evidence": False, "maintainer_positive": False,
            "maintainer_negative": False, "maintainer_participation": False,
            "test_accompanied": False}
    base.update(kw)
    return base


def test_trend_ar04_maintainer_negative_veto():
    """AR-04 命门：v7 58 封维护者冷淡/负向 → noisy，版本数不得压过否决信号。"""
    trend, reason = classify_trend(
        _signals(maintainer_negative=True, maintainer_participation=True),
        version_count=7, message_count=58, participant_count=12, stall_days=3)
    assert trend == "noisy"
    assert "否决" in reason


def test_trend_landing_needs_two_strong():
    trend, _ = classify_trend(
        _signals(landed_evidence=True, maintainer_positive=True),
        version_count=3, message_count=20, participant_count=6, stall_days=1)
    assert trend == "landing"
    # 只有单一强信号不够
    trend2, _ = classify_trend(
        _signals(maintainer_positive=True),
        version_count=3, message_count=20, participant_count=6, stall_days=1)
    assert trend2 != "landing"


def test_trend_hot_but_stalled_is_noisy():
    trend, _ = classify_trend(_signals(), version_count=2, message_count=20,
                              participant_count=8, stall_days=20)
    assert trend == "noisy"


def test_trend_exploring_default():
    trend, _ = classify_trend(_signals(maintainer_participation=True),
                              version_count=1, message_count=5, participant_count=3,
                              stall_days=2)
    assert trend == "exploring"


# ---------- AR-08 维护者身份只信配置 ----------
def test_maintainer_identity_from_config_not_guessed():
    msgs = [
        {"sender_email": "random-person@example.com",
         "body": "looks good to me, acked-by me", "sent_at": datetime.now(timezone.utc)},
    ]
    # 随机人说了 ack 类措辞——不在名单内，不得计为维护者表态
    signals = detect_signals(msgs, maintainer_emails("linux"))
    assert not signals["maintainer_positive"]
    msgs2 = [
        {"sender_email": "daniel@iogearbox.net",  # bpf 维护者（配置内）
         "body": "thanks, applied to bpf-next", "sent_at": datetime.now(timezone.utc)},
    ]
    signals2 = detect_signals(msgs2, maintainer_emails("linux"))
    assert signals2["maintainer_positive"]
    assert signals2["maintainer_participation"]


def test_lifecycle_full_enum_coverage():
    """REQ-C2：七态枚举全部可达。"""
    s = _signals()
    assert classify_lifecycle("[RFC PATCH] x", {**s, "landed_evidence": True}, 1, 5) == "merged"
    assert classify_lifecycle("x", _signals(maintainer_negative=True), 1, 40) == "rejected"
    assert classify_lifecycle("x", _signals(maintainer_negative=True), 1, 5) == "maintainer_block"
    assert classify_lifecycle("x", _signals(maintainer_positive=True), 1, 5) == "accepted"
    assert classify_lifecycle("x", _signals(), 1, 35) == "stalled"
    assert classify_lifecycle("[RFC] x", _signals(), 0, 2) == "rfc"
    assert classify_lifecycle("[PATCH v2] x", _signals(), 2, 2) == "vN_review"


def test_domain_tags_hit():
    hits = match_domain_tags("linux", "[PATCH] riscv: bpf jit nommu support")
    assert "riscv" in hits and "ebpf" in hits and "baremetal" in hits
