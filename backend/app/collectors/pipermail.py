"""pipermail 月度 .txt.gz 归档采集适配器（2026-12 接入）。

适用列表：barebox / linux-mtd / buildroot / linux-arm-kernel（infradead/buildroot 系）。
实测格式（2026-11 barebox 抽样）：
- 按月一个 gzip mbox：https://<host>/pipermail/<list>/2026-November.txt.gz
- 标准 mbox：「From xxx  Date」分隔行 + 完整 RFC 头（Message-ID/References/In-Reply-To 齐全）
- 发件人地址反爬虫混淆：「s.hauer at pengutronix.de」，需去混淆为 @
- 当月文件含全月邮件：一次下载即覆盖增量窗口（远比逐封 HTML 礼貌）

设计：fetch_new_entries 解析窗口覆盖的月份文件并缓存全部消息；
fetch_raw 纯内存命中（collect_service 逐条回取零额外请求）。
"""
import gzip
import logging
import re
from datetime import datetime, timezone
from email import message_from_bytes
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from app.collectors.ratelimit import HostRateLimiter

logger = logging.getLogger(__name__)

DEFAULT_UA = "ThreadTraceBot/0.1 (research; contact: operator)"
MONTHS = ["January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December"]


def iter_mbox(blob: bytes):
    """标准 mbox 切分：分隔行 '^From sender date'；正文 '>From ' 转义还原。

    mailbox.mbox 只接受文件路径（3.12 实测），BytesIO 不可行——手动切分更直接。
    """
    parts = re.split(rb"(?m)^From [^\n]*\n", blob)
    for part in parts[1:]:  # 首段为空前导
        part = re.sub(rb"(?m)^>(?=From )", b"", part)
        if part.strip():
            yield message_from_bytes(part)


def deobfuscate(addr: str) -> str:
    """pipermail 反爬混淆还原：'user at host.tld' → 'user@host.tld'。"""
    return re.sub(r"\s+at\s+", "@", addr.strip())


class PipermailCollector:
    def __init__(self, list_name: str, base: str,
                 user_agent: str = DEFAULT_UA, rate_limiter: HostRateLimiter | None = None,
                 client: httpx.Client | None = None):
        self.list_name = list_name
        self.base = base.rstrip("/")
        self.user_agent = user_agent
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.client = client or httpx.Client(
            headers={"User-Agent": user_agent}, timeout=60, follow_redirects=True)
        self._cache: dict[str, dict] = {}

    def _get(self, url: str) -> httpx.Response:
        host = urlparse(url).netloc
        self.rate_limiter.wait(host)
        resp = self.client.get(url)
        resp.raise_for_status()
        return resp

    def _month_keys(self, since: datetime) -> list[str]:
        """窗口覆盖的月份键（当年月 + 上一个月，兜底跨月）。"""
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

    def _parse_month(self, month_key: str, since: datetime) -> int:
        url = f"{self.base}/pipermail/{self.list_name}/{month_key}.txt.gz"
        try:
            resp = self._get(url)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.info("pipermail %s %s: 404（该月无归档或未开始）", self.list_name, month_key)
                return 0
            raise
        try:
            blob = gzip.decompress(resp.content)
        except gzip.BadGzipFile:
            logger.warning("pipermail %s %s: 非 gzip 内容，跳过", self.list_name, month_key)
            return 0
        count = 0
        for msg in iter_mbox(blob):
            mid = (msg.get("Message-ID") or "").strip().strip("<>")
            if not mid:
                continue
            try:
                sent_at = parsedate_to_datetime(msg.get("Date", ""))
                if sent_at.tzinfo is None:
                    sent_at = sent_at.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
            if since and sent_at < since:
                continue
            payload = msg.get_payload(decode=True)
            if payload is None:
                body = msg.get_payload() if isinstance(msg.get_payload(), str) else ""
            else:
                charset = msg.get_content_charset() or "utf-8"
                body = payload.decode(charset, errors="replace")
            from_raw = msg.get("From", "")
            # pipermail 混淆格式：'alice at example.com (Alice)'；尖括号格式兜底兼容
            if "<" in from_raw:
                sender_email = re.sub(r".*<(.+)>", r"\1", from_raw).strip()
                sender_name = re.sub(r"<.+>", "", from_raw).strip().strip('"')
            else:
                sender_email = re.sub(r"\s*\([^)]*\)\s*$", "", from_raw).strip()
                mname = re.search(r"\(([^)]*)\)\s*$", from_raw)
                sender_name = mname.group(1).strip() if mname else ""
            self._cache[mid] = {
                "message_id": mid,
                "subject": msg.get("Subject") or "",
                "sender_email": deobfuscate(sender_email),
                "sender_name": sender_name,
                "sent_at": sent_at,
                "in_reply_to": (msg.get("In-Reply-To") or "").strip().strip("<>"),
                "refs": [r.strip("<>") for r in (msg.get("References") or "").split()],
                "body": body,
                # pipermail 无稳定逐封 permalink 推断——用月度归档页回查
                "source_url": f"{self.base}/pipermail/{self.list_name}/{month_key}.html",
            }
            count += 1
        logger.info("pipermail %s %s: %s 条入缓存（窗口内）", self.list_name, month_key, count)
        return count

    def fetch_new_entries(self, since: datetime | None = None) -> list[dict]:
        """解析窗口覆盖月份文件，返回 [{message_id, link}]（正文经 fetch_raw 缓存命中）。"""
        since = since or datetime.now(timezone.utc).replace(day=1, hour=0, minute=0)
        for key in self._month_keys(since):
            try:
                self._parse_month(key, since)
            except Exception:
                logger.exception("pipermail %s %s 解析失败", self.list_name, key)
        return [{"message_id": mid, "link": ""} for mid in self._cache]

    def fetch_raw(self, message_id: str) -> dict | None:
        return self._cache.get(message_id)
