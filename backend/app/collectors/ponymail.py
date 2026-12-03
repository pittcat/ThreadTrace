"""Apache PonyMail (lists.apache.org) 采集适配器（二期：NuttX）。

实测约束（2026-12 探测，接入确认见变更说明）：
- 发现入口: {base}/api/stats.lua?list={list}&domain={domain}&d=lte={N}d&header=false
  返回 JSON，emails[] 含线程头但 body 截断 203 字符——仅作索引。
- 正文入口: {base}/api/email.lua?id={ponymail mid} —— 完整 body + references 链。
- message-id 为真实 RFC 头，线程化走标准 References/In-Reply-To 链（无降级）。
- 发件人邮箱被 PonyMail 部分遮蔽（je...@gmail.com）：对去重/线程无影响（稳定），
  但维护者精确匹配受限（AR-08 只信 maintainers.yaml，本就无 NuttX 条目）。
"""
import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

from app.collectors.ratelimit import HostRateLimiter

logger = logging.getLogger(__name__)

DEFAULT_UA = "ThreadTraceBot/0.1 (research; contact: operator)"


class PonyMailCollector:
    def __init__(self, list_spec: str, base: str = "https://lists.apache.org",
                 user_agent: str = DEFAULT_UA, rate_limiter: HostRateLimiter | None = None,
                 client: httpx.Client | None = None):
        # list_spec 形如 "dev@nuttx.apache.org"
        self.list_name, _, self.domain = list_spec.partition("@")
        self.base = base.rstrip("/")
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.client = client or httpx.Client(
            headers={"User-Agent": user_agent}, timeout=30, follow_redirects=True)

    def _get_json(self, url: str, **params) -> dict:
        host = urlparse(url).netloc
        self.rate_limiter.wait(host)
        resp = self.client.get(url, params=params)
        resp.raise_for_status()
        return resp.json()

    def fetch_new_entries(self, since: datetime | None = None) -> list[dict]:
        """stats.lua 索引发现。返回 [{message_id(ponymail mid), link}]。"""
        days = 7
        if since:
            days = max(1, (datetime.now(timezone.utc) - since).days + 1)
        data = self._get_json(
            f"{self.base}/api/stats.lua",
            list=self.list_name, domain=self.domain,
            d=f"lte={days}d", header="false")
        entries = []
        since_ts = since.timestamp() if since else 0
        for em in data.get("emails", []):
            mid = em.get("mid")
            epoch = em.get("epoch") or 0
            if not mid or epoch < since_ts:
                continue
            entries.append({"message_id": mid,
                            "link": f"{self.base}/thread/{mid}"})
        logger.info("ponymail %s@%s: %s entries in %sd window",
                    self.list_name, self.domain, len(entries), days)
        return entries

    def fetch_raw(self, message_id: str) -> dict | None:
        """email.lua 抓完整邮件并归一化为 raw dict。message_id 为 ponymail mid。"""
        try:
            data = self._get_json(f"{self.base}/api/email.lua", id=message_id)
        except httpx.HTTPStatusError as exc:
            logger.warning("ponymail email fetch failed %s: %s", message_id,
                           exc.response.status_code)
            return None
        if not data.get("message-id"):
            return None
        refs = re.findall(r"<([^>]+)>", data.get("references") or "")
        irt = re.findall(r"<([^>]+)>", data.get("in-reply-to") or "")
        try:
            sent_at = datetime.fromtimestamp(int(data.get("epoch") or 0),
                                             tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            sent_at = datetime.now(timezone.utc)
        from_raw = data.get("from") or ""
        email_match = re.search(r"<([^>]+)>", from_raw)
        sender_email = email_match.group(1) if email_match else from_raw.strip()
        sender_name = from_raw.split("<")[0].strip().strip('"')
        permalinks = data.get("permalinks")
        link = permalinks[0] if isinstance(permalinks, list) and permalinks \
            else f"{self.base}/thread/{message_id}"
        return {
            "message_id": (data["message-id"] or "").strip().strip("<>"),
            "subject": data.get("subject") or "",
            "sender_email": sender_email,
            "sender_name": sender_name,
            "sent_at": sent_at,
            "in_reply_to": irt[0] if irt else "",
            "refs": refs,
            "body": data.get("body") or "",
            "source_url": link,
        }
