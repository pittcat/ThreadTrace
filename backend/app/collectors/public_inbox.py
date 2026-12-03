"""lore.kernel.org / public-inbox 采集适配器（WP-05）。

实测约束（2025-12 探测，已写入计划）：
- 无 User-Agent → 403；必须带说明性 UA（UT-04 断言）。
- Atom 增量入口: https://lore.kernel.org/{list}/new.atom
- 原始邮件: 经 Message-ID 查 https://lore.kernel.org/{list}/{message-id}/raw
"""
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email import message_from_string
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from app.collectors.ratelimit import HostRateLimiter

logger = logging.getLogger(__name__)

DEFAULT_UA = "ThreadTraceBot/0.1 (research; contact: operator)"
ATOM_NS = "{http://www.w3.org/2005/Atom}"


class PublicInboxCollector:
    def __init__(self, list_name: str, base: str = "https://lore.kernel.org",
                 user_agent: str = DEFAULT_UA, rate_limiter: HostRateLimiter | None = None,
                 client: httpx.Client | None = None):
        self.list_name = list_name
        self.base = base.rstrip("/")
        self.user_agent = user_agent
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.client = client or httpx.Client(
            headers={"User-Agent": user_agent}, timeout=30, follow_redirects=True)

    def _get(self, url: str) -> httpx.Response:
        host = urlparse(url).netloc
        self.rate_limiter.wait(host)
        resp = self.client.get(url)
        resp.raise_for_status()
        return resp

    def fetch_new_entries(self, since: datetime | None = None) -> list[dict]:
        """拉取 Atom 增量，返回 [{message_id, link}]。"""
        url = f"{self.base}/{self.list_name}/new.atom"
        resp = self._get(url)
        root = ET.fromstring(resp.text)
        entries = []
        for entry in root.findall(f"{ATOM_NS}entry"):
            link_el = entry.find(f"{ATOM_NS}link")
            updated_el = entry.find(f"{ATOM_NS}updated")
            link = link_el.get("href", "") if link_el is not None else ""
            updated = updated_el.text if updated_el is not None else ""
            if since and updated:
                try:
                    ts = datetime.fromisoformat(updated.replace("Z", "+00:00"))
                    if ts < since:
                        continue
                except ValueError:
                    pass
            m = re.search(r"/([^/]+@[^/]+|[^/]+)/?$", link)
            entries.append({"message_id": m.group(1) if m else "", "link": link})
        return entries

    def fetch_search_entries(self, since: datetime, until: datetime | None = None) -> list[dict]:
        """日期范围回填（月级）：public-inbox 搜索 atom 输出 ?q=d:yyyyMMdd..yyyyMMdd&x=A。

        返回与 fetch_new_entries 同构 [{message_id, link}]。
        """
        until = until or datetime.now(timezone.utc)
        q = f"d:{since.strftime('%Y%m%d')}..{until.strftime('%Y%m%d')}"
        url = f"{self.base}/{self.list_name}/?q={q}&x=A"
        resp = self._get(url)
        root = ET.fromstring(resp.text)
        entries = []
        for entry in root.findall(f"{ATOM_NS}entry"):
            link_el = entry.find(f"{ATOM_NS}link")
            link = link_el.get("href", "") if link_el is not None else ""
            m = re.search(r"/([^/]+@[^/]+|[^/]+)/?$", link)
            if m:
                entries.append({"message_id": m.group(1), "link": link})
        logger.info("search backfill %s: %s entries for %s", self.list_name, len(entries), q)
        return entries

    def fetch_raw(self, message_id: str) -> dict | None:
        """按 Message-ID 抓原始邮件并解析为归一化前的 dict。"""
        url = f"{self.base}/{self.list_name}/{message_id}/raw"
        try:
            resp = self._get(url)
        except httpx.HTTPStatusError as exc:
            logger.warning("raw fetch failed %s: %s", message_id, exc.response.status_code)
            return None
        msg = message_from_string(resp.text)
        refs = [r.strip("<>") for r in (msg.get("References") or "").split()]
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
        return {
            "message_id": (msg.get("Message-ID") or "").strip("<>"),
            "subject": msg.get("Subject") or "",
            "sender_email": re.sub(r".*<(.+)>", r"\1", msg.get("From", "")).strip() or msg.get("From", ""),
            "sender_name": msg.get("From", "").split("<")[0].strip().strip('"'),
            "sent_at": sent_at,
            "in_reply_to": (msg.get("In-Reply-To") or "").strip("<>"),
            "refs": refs,
            "body": body,
            "source_url": f"{self.base}/{self.list_name}/{message_id}/",
        }
