"""groups.io 邮件列表 RSS 采集适配器（二期：Zephyr / RISC-V 生态）。

实测约束（2026-12 探测，接入确认见变更说明）：
- RSS 入口: {base}/g/{group}/rss —— 公开只读，无需认证。
- 窗口仅最近 20 条：适合 6h 增量采集，**不支持回填**（无历史分页）。
- 无 Message-ID / In-Reply-To 线程头：message_id 由归档链接 /message/{N} 合成，
  线程归属靠 ①批次内同主题链合成 ②pipeline 无头回复回落（threading.py）。
- description 为双重转义 HTML 邮件正文，需二次反转义后剥标签。
- 日历噪音：标题以 "Event:" 开头的自动提醒非讨论内容，过滤（§0.3 源私有规则）。
"""
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urlparse

import httpx

from app.collectors.discourse import html_to_text
from app.collectors.ratelimit import HostRateLimiter

logger = logging.getLogger(__name__)

DEFAULT_UA = "ThreadTraceBot/0.1 (research; contact: operator)"
MSG_LINK_RE = re.compile(r"/g/[^/]+/message/(\d+)")
EVENT_RE = re.compile(r"^\s*event:", re.IGNORECASE)
REPLY_RE = re.compile(r"^\s*re:\s*", re.IGNORECASE)
PATCH_TAG_RE = re.compile(r"^\s*(re:\s*)*\[[^\]]+\]\s*", re.IGNORECASE)


def subject_key(title: str) -> str:
    """批次内主题链匹配套件：去 Re:/[tag] 前缀 + 压缩空白（与 pipeline normalize 近似）。"""
    s = title.strip()
    prev = None
    while prev != s:
        prev = s
        s = REPLY_RE.sub("", s)
        s = PATCH_TAG_RE.sub("", s).strip()
    return re.sub(r"\s+", " ", s).lower()


class GroupsIoCollector:
    def __init__(self, group: str, base: str,
                 user_agent: str = DEFAULT_UA, rate_limiter: HostRateLimiter | None = None,
                 client: httpx.Client | None = None):
        self.group = group
        self.base = base.rstrip("/")
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.client = client or httpx.Client(
            headers={"User-Agent": user_agent}, timeout=30, follow_redirects=True)
        self._cache: dict[str, dict] = {}

    def _get(self, url: str) -> httpx.Response:
        host = urlparse(url).netloc
        self.rate_limiter.wait(host)
        resp = self.client.get(url)
        resp.raise_for_status()
        return resp

    def _parse_feed(self) -> list[dict]:
        """拉取并解析 RSS，返回按时间正序的 raw dict 列表（已过滤日历噪音）。"""
        url = f"{self.base}/g/{self.group}/rss"
        resp = self._get(url)
        root = ET.fromstring(resp.text)
        raws = []
        for item in root.iter("item"):
            def text_of(tag: str) -> str:
                el = item.find(tag)
                return (el.text or "").strip() if el is not None else ""

            title = text_of("title")
            if EVENT_RE.match(title):
                continue  # 日历提醒噪音
            link = text_of("link")
            m = MSG_LINK_RE.search(link)
            if not m:
                continue
            msgnum = m.group(1)
            try:
                sent_at = parsedate_to_datetime(text_of("pubDate"))
                if sent_at.tzinfo is None:
                    sent_at = sent_at.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                sent_at = datetime.now(timezone.utc)
            # description 双重转义：XML 层解一次，HTML 实体再解一次
            body_html = unescape(text_of("description"))
            author = text_of("author")
            email_match = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", author)
            sender_email = email_match.group(0) if email_match else \
                author or f"unknown@groupsio.{self.group}"
            sender_name = re.sub(r"[\w.+-]+@[\w.-]+", "", author).strip(' "()<>') or sender_email
            raws.append({
                "message_id": f"groupsio-{self.group}-{msgnum}",
                "subject": title,
                "sender_email": sender_email.strip(),
                "sender_name": sender_name,
                "sent_at": sent_at,
                "in_reply_to": "",   # 由批次内主题链填充（无则留空，pipeline 回落）
                "refs": [],
                "body": html_to_text(body_html),
                "source_url": link,
                "_msgnum": int(msgnum),
            })
        raws.sort(key=lambda r: r["_msgnum"])
        # 批次内主题链合成：回复挂到批次内最近同主题消息
        latest_by_subject: dict[str, str] = {}
        for raw in raws:
            key = subject_key(raw["subject"])
            if REPLY_RE.match(raw["subject"]) and key in latest_by_subject:
                raw["in_reply_to"] = latest_by_subject[key]
                raw["refs"] = [latest_by_subject[key]]
            latest_by_subject[key] = raw["message_id"]
        return raws

    def fetch_new_entries(self, since: datetime | None = None) -> list[dict]:
        """RSS 增量。缓存全量解析结果供 fetch_raw 取用（RSS 本身已含正文）。"""
        raws = self._parse_feed()
        entries = []
        for raw in raws:
            self._cache[raw["message_id"]] = raw
            if since and raw["sent_at"] < since:
                continue
            entries.append({"message_id": raw["message_id"], "link": raw["source_url"]})
        return entries

    def fetch_raw(self, message_id: str) -> dict | None:
        raw = self._cache.get(message_id)
        if raw is None:
            logger.warning("groupsio %s: %s not in current feed window", self.group, message_id)
            return None
        return {k: v for k, v in raw.items() if not k.startswith("_")}
