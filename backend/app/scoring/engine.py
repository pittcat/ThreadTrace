"""打分与降噪引擎（WP-11 完整版，§2.4 契约）。

分层：
1. 基础分（REQ-B1）：补丁迭代/RFC/维护者参与/兴趣标签为正，纯清理为负——规则表可配置。
2. 嵌入式相关性（REQ-B2）：独立维度，权重表（标签→0-10）用户可调，点积归一到 0-100。
3. 落地信号（I-03 简化版）：版本数/测试伴随/维护者表态/进 next 主干/停滞天数
   → 趋势分类 landing|exploring|noisy（AR-04：维护者负向/冷淡为否决性信号）。
4. 降噪（REQ-B4）：低于阈值进 noise_entries，每条必须记录命中规则名。

确定性优先：本层全部规则无 LLM 参与，CQ-04/CQ-06 直接可测。
"""
import re
from datetime import datetime, timezone

import yaml
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

# ---------------- 配置加载 ----------------

def load_domains() -> dict:
    path = CONFIG_DIR / "domains.yaml"
    return yaml.safe_load(path.read_text()) if path.exists() else {}


def load_maintainers() -> dict:
    path = CONFIG_DIR / "maintainers.yaml"
    return yaml.safe_load(path.read_text()) if path.exists() else {}


def maintainer_emails(community: str, source_keys: list[str] | None = None) -> set[str]:
    """社区级维护者并集。源级列表存在时优先，空表回落并集（AR-08 机制）。"""
    table = load_maintainers() or {}
    emails: set[str] = set()
    keys = source_keys or [k for k in table if k.startswith(f"{community}:")]
    for key in keys:
        emails.update(e.lower() for e in (table.get(key) or []))
    if not emails:  # 该源未配名单时回落社区并集，仍强于模型猜
        for key, vals in table.items():
            if key.startswith(f"{community}:"):
                emails.update(e.lower() for e in (vals or []))
    return emails


# ---------------- 领域标签 ----------------

def match_domain_tags(community: str, text: str) -> dict[str, int]:
    """返回 {tag: hit_count}。hit_count 用于相关性强度计算。"""
    domains = (load_domains() or {}).get(community, {})
    low = text.lower()
    hits: dict[str, int] = {}
    for tag, keywords in domains.items():
        count = sum(low.count(kw.lower()) for kw in keywords)
        if count:
            hits[tag] = count
    return hits


# ---------------- 嵌入式相关性（REQ-B2） ----------------

DEFAULT_TAG_WEIGHT = 5
RELEVANCE_FULL_TAGS = 3  # 3 个满分标签即视为完全相关（归一化分母）


def embedded_relevance_weighted(tag_hits: dict[str, int], weights: dict[str, float]) -> float:
    """点积归一到 0-100。

    strength[tag] = min(1, hits/2)；单标签贡献 = weight/10 × strength；
    总分 = 100 × Σ贡献 / RELEVANCE_FULL_TAGS，封顶 100。公式确定性，UT-10 手算一致。
    """
    if not tag_hits:
        return 0.0
    acc = 0.0
    for tag, hits in tag_hits.items():
        w = float(weights.get(tag, DEFAULT_TAG_WEIGHT)) / 10.0
        strength = min(1.0, hits / 2.0)
        acc += w * strength
    return round(min(100.0, 100.0 * acc / RELEVANCE_FULL_TAGS), 1)


def embedded_relevance(subject: str, body: str, community: str = "linux",
                       weights: dict[str, float] | None = None) -> float:
    """兼容旧签名：无权重表时用默认权重。"""
    hits = match_domain_tags(community, f"{subject}\n{body[:2000]}")
    return embedded_relevance_weighted(hits, weights or {})


# ---------------- 补丁系列标记识别（AR-01 前缀陷阱） ----------------
#
# AR-01 的主题归一化会剥掉 [PATCH v2 2/4] / [RFC ...] / [PULL 0/3] 前缀，
# 所以"是不是补丁系列"这类判定必须读原始主题（RawMessage.subject_raw）。
# 用归一化主题判定 → 真实补丁系列基础分归零 → below_threshold → 被降噪误杀（CQ-04）。

PATCH_SERIES_RE = re.compile(r"\[patch\b", re.IGNORECASE)
# [PULL 0/3] / [PULL for-11.2 0/4] —— 内核/模拟器式的补丁系列投递；
# 必须带序号才算系列（"[PULL REQUEST]" 之类不是补丁投递）。
PULL_SERIES_RE = re.compile(r"\[pull\b[^\]]*\d+/\d+", re.IGNORECASE)
RFC_SERIES_RE = re.compile(r"\[rfc\b", re.IGNORECASE)
SERIES_VERSION_RE = re.compile(r"\[(?:patch|rfc)[^\]]*?v(\d+)", re.IGNORECASE)


def detect_series_markers(subjects: list[str]) -> dict:
    """从原始主题列表判定补丁系列/RFC 标记与系列版本号。

    返回 {"is_patch_series", "is_rfc", "max_version"}。subjects 为原始主题
    （未归一化）列表；主题归一化会剥掉前缀，用归一化主题判定必然漏判。
    """
    is_patch = False
    is_rfc = False
    max_version = 0
    for raw in subjects:
        if not raw:
            continue
        if PATCH_SERIES_RE.search(raw) or PULL_SERIES_RE.search(raw):
            is_patch = True
        if RFC_SERIES_RE.search(raw):
            is_rfc = True
        m = SERIES_VERSION_RE.search(raw)
        if m:
            max_version = max(max_version, int(m.group(1)))
    return {"is_patch_series": is_patch, "is_rfc": is_rfc, "max_version": max_version}


# ---------------- 基础分（REQ-B1） ----------------

def base_score(features: dict) -> tuple[float, list[str]]:
    """基础打分。features 键见 score_thread_features。返回 (分数, 命中规则名列表)。"""
    score = 0.0
    rules: list[str] = []
    if features.get("is_patch_series"):
        score += 2.0
        rules.append("patch_series:+2")
    if features.get("version_count", 0) >= 2:
        score += min(features["version_count"], 5) * 0.5
        rules.append(f"multi_version:+{min(features['version_count'], 5) * 0.5}")
    if features.get("is_rfc"):
        score += 1.5
        rules.append("rfc_discussion:+1.5")
    if features.get("maintainer_participation"):
        score += 2.0
        rules.append("maintainer_participation:+2")
    if features.get("interest_tag_hits"):
        score += min(len(features["interest_tag_hits"]), 4) * 0.5
        rules.append("interest_tags:+")
    if features.get("trivial_cleanup"):
        score -= 3.0
        rules.append("trivial_cleanup:-3")
    if features.get("message_count", 0) >= 8:
        score += 1.0
        rules.append("active_discussion:+1")
    return round(score, 2), rules


# ---------------- 噪声规则（REQ-B4：每条必须带规则名） ----------------

TRIVIAL_CLEANUP_RE = re.compile(
    r"\b(typo|spelling|fix typo|checkpatch|coding style|whitespace|"
    r"comment fix|fix comment|documentation fix only)\b", re.I)
SPAM_RE = re.compile(r"\bspam\b|\bunsubscribe\b", re.I)
LINUX_NEXT_ROUTINE_RE = re.compile(r"linux-next:.*(build|merge|manual)", re.I)
GIT_PULL_RE = re.compile(r"^\[git pull\]", re.I)

NOISE_RULES = [
    # (rule_name, 判定函数特征键或正则, 说明)
    ("trivial_cleanup", "subject_trivial", "拼写/注释/风格类琐碎补丁"),
    ("spam_or_unsubscribe", "spam", "垃圾/退订噪声"),
    ("linux_next_routine", "linux_next", "linux-next 例行构建/合并报告"),
    ("git_pull_routine", "git_pull", "例行 pull request（信息量低）"),
    ("below_threshold", "low_base", "基础分低于阈值"),
]

NOISE_THRESHOLD = 0.5
MIN_BASE_SCORE = 0.5


def classify_noise(subject: str, base: float, threshold: float = NOISE_THRESHOLD,
                   min_base: float = MIN_BASE_SCORE) -> tuple[str, str]:
    """返回 (rule_name, detail)；空 rule_name = 非噪声。

    规则有序，先命中先记录——REQ-B4 降噪透明：日报渲染 rule_name。
    """
    if TRIVIAL_CLEANUP_RE.search(subject):
        return "trivial_cleanup", f"主题命中琐碎清理模式: {subject[:80]}"
    if SPAM_RE.search(subject):
        return "spam_or_unsubscribe", "spam/unsubscribe 关键词"
    if LINUX_NEXT_ROUTINE_RE.search(subject):
        return "linux_next_routine", "linux-next 例行报告"
    if GIT_PULL_RE.search(subject.strip()):
        return "git_pull_routine", "例行 pull request"
    if base < min_base:
        return "below_threshold", f"基础分 {base} < {min_base}"
    return "", ""


# ---------------- 落地信号与趋势分类（I-03/AR-04） ----------------

LANDED_RE = re.compile(
    r"\b(applied|merged|pushed to|queued|pulled by|in linux-next|in mainline)\b", re.I)
MAINTAINER_POSITIVE_RE = re.compile(
    r"\b(acked-by|acked by|reviewed-by|looks good|lgtm|queued|applied|"
    r"will apply|i've applied|thanks, applied)\b", re.I)
MAINTAINER_NEGATIVE_RE = re.compile(
    r"\b(nack|nacked|not convinced|please don't|i don't think this|"
    r"rejected|cannot accept|won't take|fundamentally wrong)\b", re.I)
TEST_SIGNAL_RE = re.compile(
    r"\b(selftests?|kunit|tools/testing|test case|testsuite|adds? tests?)\b", re.I)


def detect_signals(messages: list[dict], maintainer_set: set[str]) -> dict:
    """从线程消息提取落地信号。

    messages: [{sender_email, body, sent_at, in_reply_to?}]
    维护者表态只统计名单内发送者（AR-08）。
    落地证据身份规则（AR-05 硬化，2025-12）：仅当满足任一条件才计数——
      a) 发送者在维护者名单内（本人宣告）；
      b) 消息是回复（in_reply_to 非空，覆盖机器人 applied 通知的常态形态）。
    根帖自我宣称"merged/applied"不计——注入对抗面封堵（RP-注入 捕获的真实漏洞）。
    """
    signals = {
        "landed_evidence": False,
        "maintainer_positive": False,
        "maintainer_negative": False,
        "maintainer_participation": False,
        "test_accompanied": False,
    }
    for msg in messages:
        body = (msg.get("body") or "")[:4000]
        sender = (msg.get("sender_email") or "").lower()
        is_maintainer = bool(sender) and sender in maintainer_set
        is_reply = bool((msg.get("in_reply_to") or "").strip())
        if LANDED_RE.search(body) and (is_maintainer or is_reply):
            signals["landed_evidence"] = True
        if TEST_SIGNAL_RE.search(body):
            signals["test_accompanied"] = True
        if is_maintainer:
            signals["maintainer_participation"] = True
            if MAINTAINER_POSITIVE_RE.search(body):
                signals["maintainer_positive"] = True
            if MAINTAINER_NEGATIVE_RE.search(body):
                signals["maintainer_negative"] = True
    return signals


def classify_trend(signals: dict, version_count: int, message_count: int,
                   participant_count: int, stall_days: float) -> tuple[str, str]:
    """趋势三分（§2.4）。返回 (trend_class, reason)。

    AR-04 否决序：维护者负向/冷淡压过版本数与热度——高讨论量 + 负向/停滞 = noisy。
    """
    strong = 0
    strong_rules: list[str] = []
    if signals.get("landed_evidence"):
        strong += 1
        strong_rules.append("进 next/主干或 applied 证据")
    if signals.get("maintainer_positive"):
        strong += 1
        strong_rules.append("维护者正向表态")
    if signals.get("test_accompanied") and version_count >= 2:
        strong += 1
        strong_rules.append("多轮迭代伴随测试改动")

    negative = signals.get("maintainer_negative", False)
    hot = message_count >= 15 and participant_count >= 5
    stalled = stall_days >= 14

    # 否决性信号优先（AR-04 命门）
    if negative and not signals.get("landed_evidence"):
        return "noisy", "维护者负向表态且无落地证据（否决性信号）"
    if strong >= 2 and not negative:
        return "landing", "强落地信号 ≥2: " + "、".join(strong_rules)
    if hot and (stalled or not signals.get("maintainer_participation")):
        reason = "讨论量高但" + ("代码停滞超 14 天" if stalled else "维护者冷淡")
        return "noisy", reason
    return "exploring", "有实质迭代但硬障碍未决或证据不足"


# ---------------- 生命周期阶段初判（REQ-C2） ----------------

def classify_lifecycle(subject: str, signals: dict, version_count: int,
                       stall_days: float, is_rfc: bool | None = None) -> str:
    """确定性初判；LLM 分析可修正但必须在枚举内（CQ-02）。

    优先级：merged > rejected > maintainer_block > accepted > stalled > rfc > vN_review。

    is_rfc 可由调用方直接给出——AR-01 的主题归一化会剥掉 "[RFC ...]" 前缀，
    用归一化主题判断会让 RFC 阶段永远不可达。
    """
    if is_rfc is None:
        is_rfc = bool(re.search(r"\[rfc", subject, re.I))
    if signals.get("landed_evidence"):
        return "merged"
    if signals.get("maintainer_negative") and stall_days >= 30:
        return "rejected"
    if signals.get("maintainer_negative"):
        return "maintainer_block"
    if signals.get("maintainer_positive"):
        return "accepted"
    if stall_days >= 30:
        return "stalled"
    if is_rfc:
        return "rfc"
    return "vN_review"


# ---------------- 汇总：线程特征提取 ----------------

def score_thread_features(messages: list[dict], subject: str,
                          maintainer_set: set[str],
                          interest_tags: list[str] | None = None) -> dict:
    """从消息集合提取打分特征。供 rescore 与单测复用。"""
    signals = detect_signals(messages, maintainer_set)
    markers = detect_series_markers([msg.get("subject") or subject for msg in messages])
    is_patch = markers["is_patch_series"] or markers["is_rfc"]
    combined = "\n".join((m.get("body") or "")[:1000] for m in messages)
    tag_hits = match_domain_tags("linux", f"{subject}\n{combined}")  # community 由调用方覆盖
    return {
        "is_patch_series": is_patch,
        "is_rfc": bool(re.search(r"\[rfc", subject, re.I)),
        "version_count": markers["max_version"] or 1,
        "maintainer_participation": signals["maintainer_participation"],
        "interest_tag_hits": list(tag_hits),
        "trivial_cleanup": bool(TRIVIAL_CLEANUP_RE.search(subject)),
        "message_count": len(messages),
        "signals": signals,
        "tag_hits": tag_hits,
    }
