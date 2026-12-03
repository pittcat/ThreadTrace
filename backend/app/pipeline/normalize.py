"""归一化（WP-06 一部分）：主题规范化、引用剥离、签名剥离。

规则边界：通用逻辑在此；源私有规则进 sources.config_json。
"""
import re

PATCH_PREFIX_RE = re.compile(
    r"^\s*(re:\s*)*\[(?:patch|rfc)?[^\]]*\]\s*", re.IGNORECASE)
QUOTE_LINE_RE = re.compile(r"^>+\s?", re.MULTILINE)
SIGNATURE_RE = re.compile(r"^--\s*$", re.MULTILINE)
ON_WROTE_RE = re.compile(r"^On .+ wrote:.*$", re.MULTILINE)


def normalize_subject(subject: str) -> str:
    """去掉 Re:/[PATCH vN m/n] 等前缀，压缩空白。AR-01 注意：只去前缀不去内容差异。"""
    s = subject.strip()
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"^\s*re:\s*", "", s, flags=re.IGNORECASE)
        s = PATCH_PREFIX_RE.sub("", s).strip()
    return re.sub(r"\s+", " ", s).lower()


def strip_patch_prefix(subject: str) -> str:
    """提取补丁基准主题（保留大小写，用于 PatchSeries.subject_base）。"""
    s = subject.strip()
    prev = None
    while prev != s:
        prev = s
        s = PATCH_PREFIX_RE.sub("", s).strip()
    return re.sub(r"\s+", " ", s)


PATCH_TAG_RE = re.compile(r"\[(?:patch|rfc)[^\]]*v(\d+)[^\]]*?\](?:\s*)", re.IGNORECASE)
PATCH_INDEX_RE = re.compile(r"\[(?:patch|rfc)[^\]]*?(\d+)/(\d+)[^\]]*\]", re.IGNORECASE)


def parse_patch_version(subject: str) -> int:
    m = PATCH_TAG_RE.search(subject)
    return int(m.group(1)) if m else 1


def parse_patch_index(subject: str) -> tuple[int, int]:
    """返回 (patch_index, patch_total)；无序号返回 (0, 0)。"""
    m = PATCH_INDEX_RE.search(subject)
    if m:
        return int(m.group(1)), int(m.group(2))
    return (0, 0)


def strip_quotes_and_signature(body: str) -> str:
    """剥离引用行与签名块，得到正文。保留原始于 body_raw。"""
    text = SIGNATURE_RE.split(body, maxsplit=1)[0]
    lines = []
    for line in text.splitlines():
        if QUOTE_LINE_RE.match(line):
            continue
        if ON_WROTE_RE.match(line):
            continue
        lines.append(line)
    return "\n".join(lines).strip()
