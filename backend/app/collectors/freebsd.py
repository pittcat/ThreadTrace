"""FreeBSD 列表归档采集适配器（2026-12 接入，freebsd-arm 实测）。

当前归档系统（lists.freebsd.org/archives/，非历史 pipermail）：
- 月索引：https://…/freebsd-arm/2026-November/ —— <a href="006185.html"> 条目链接
- 原始文本：https://…/freebsd-arm/2026-November/006185.txt —— 完整 RFC 邮件
  （含 Message-ID/References/In-Reply-To，线程头齐全——HTML 渲染页反而没有）

设计同 pipermail：fetch_new_entries 解析月索引；
fetch_raw 按编号抓 .txt 原始邮件解析（每封一次请求，带限速）。
"""
import logging
import re
import xml.etree.ElementTree  # noqa: F401 占位防误删
from datetime import datetime, timezone
from email import message_from_bytes
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urlparse

import httpx

from app.collectors.ratelimit import HostRateLimiter

logger = logging.getLogger(__name__)

DEFAULT_UA = "ThreadTraceBot/0.1 (research; contact: operator)"
MONTHS = ["January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December"]


class FreeBsdCollector:
    def __init__(self, list_name: str = "freebsd-arm", base: str = "https://lists.freebsd.org",
                 user_agent: str = DEFAULT_UA, rate_limiter: HostRateLimiter | None = None,
                 client: httpx.Client | None = None):
        self.list_name = list_name
        self.base = base.rstrip("/")
        self.user_agent = user_agent
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.client = client or httpx.Client(
            headers={"User-Agent": user_agent}, timeout=30, follow_redirects=True)
        # 条目缓存：message_number → (month_key, html link)
        self._entries: dict[str, tuple[str, str]] = {}

    def _get(self, url: str) -> httpx.Response:
        host = urlparse(url).netloc
        self.rate_limiter.wait(host)
        resp = self.client.get(url)
        resp.raise_for_status()
        return resp

    def _month_keys(self, since: datetime) -> list[str]:
        now = datetime.now(timezone.utc)
        keys = set()
        cur = since.replace(day=1)
        while cur <= now:
            keys.add(f"{cur.year}-{MONTHS[cur.month - 1]}")
            if cur.month == 12:
                cur = cur.replace(year=cur.year + 1, month=1)
            else:
                cur = cur.replace(month=cur.month + 1)
        return sorted(keys)

    def fetch_new_entries(self, since: datetime | None = None) -> list[dict]:
        """解析月索引 HTML，返回 [{message_id=编号, link, sent_hint}]。"""
        since = since or datetime.now(timezone.utc).replace(day=1, hour=0, minute=0)
        entries = []
        for key in self._month_keys(since):
            url = f"{self.base}/archives/{self.list_name}/{key}/"
            try:
                resp = self._get(url)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    continue
                raise
            for num, subject in re.findall(
                    r'<a href="(\d+)\.html">([^<]+)</a>', resp.text):
                self._entries[num] = (key, subject.strip())
                entries.append({"message_id": num,
                                "link": f"{url}{num}.html"})
        logger.info("freebsd %s: 索引条目 %s", self.list_name, len(entries))
        return entries

    def fetch_raw(self, message_id: str) -> dict | None:
        """message_id 此处为归档编号；抓 .txt 原始邮件解析。"""
        if message_id not in self._entries:
            return None
        key, _subject = self._entries[message_id]
        url = f"{self.base}/archives/{self.list_name}/{key}/{message_id}.txt"
        try:
            resp = self._get(url)
        except httpx.HTTPStatusError as exc:
            logger.warning("freebsd raw fetch failed %s: %s", message_id, exc.response.status_code)
            return None
        msg = message_from_bytes(resp.content)
        mid = (msg.get("Message-ID") or "").strip().strip("<>")
        if not mid:
            # 原始头缺 Message-ID 时用归档编号兜底（保证可入库归组）
            mid = f"freebsd-{self.list_name}-{key}-{message_id}@archive.local"
        try:
            sent_at = parsedate_to_datetime(msg.get("Date", ""))
            if sent_at.tzinfo is None:
                sent_at = sent_at.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            sent_at = datetime.now(timezone.utc)
        payload = msg.get_payload(decode=True)
        if payload is None:
            body = msg.get_payload() if isinstance(msg.get_payload(), str) else ""
        else:
            charset = msg.get_content_charset() or "utf-8"
            body = payload.decode(charset, errors="replace")
        from_raw = unescape(msg.get("From", ""))
        sender_email = re.sub(r".*<(.+)>", r"\1", from_raw).strip() or from_raw
        sender_name = re.sub(r"<.+>", "", from_raw).strip().strip('"')
        return {
            "message_id": mid,
            "subject": msg.get("Subject") or _subject,
            "sender_email": sender_email,
            "sender_name": sender_name,
            "sent_at": sent_at,
            "in_reply_to": (msg.get("In-Reply-To") or "").strip().strip("<>"),
            "refs": [r.strip("<>") for r in (msg.get("References") or "").split()],
            "body": body,
            "source_url": f"{self.base}/archives/{self.list_name}/{key}/{message_id}.html",
        }
