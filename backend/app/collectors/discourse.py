"""LLVM Discourse 采集适配器（WP-12，D-01 已确认）。

实测类目结构（2025-12）：
- #5 LLVM Project ≈ llvm-dev
- #6 Clang Frontend ≈ clang-dev
- lld 无独立类目 → 关键词搜索实现
API 均为公开只读 JSON，无需认证。
"""
import logging
import re
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urlparse

import httpx

from app.collectors.ratelimit import HostRateLimiter

logger = logging.getLogger(__name__)

BASE = "https://discourse.llvm.org"
UA = "ThreadTraceBot/0.1 (research; contact: operator)"

CATEGORY_MAP = {
    "llvm:project": 5,
    "llvm:clang-frontend": 6,
    "llvm:ir-opt": 61,
    "llvm:codegen": 51,
    "llvm:runtimes": 64,
}

TAG_RE = re.compile(r"<[^>]+>")


def html_to_text(html: str) -> str:
    text = TAG_RE.sub(" ", html or "")
    return re.sub(r"\s+", " ", unescape(text)).strip()


class DiscourseCollector:
    def __init__(self, category_id: int | None = None, search_query: str = "",
                 base: str = BASE, rate_limiter: HostRateLimiter | None = None,
                 client: httpx.Client | None = None):
        self.category_id = category_id
        self.search_query = search_query
        self.base = base.rstrip("/")
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.client = client or httpx.Client(
            headers={"User-Agent": UA}, timeout=30, follow_redirects=True)

    def _get(self, url: str, **params) -> dict:
        host = urlparse(url).netloc
        self.rate_limiter.wait(host)
        resp = self.client.get(url, params=params)
        resp.raise_for_status()
        return resp.json()

    def fetch_new_entries(self, since: datetime | None = None) -> list[dict]:
        """类目最新主题或关键词搜索。返回 [{message_id, link}]。"""
        entries = []
        if self.search_query:
            data = self._get(f"{self.base}/search.json", q=self.search_query)
            topics = data.get("topics", [])
        elif self.category_id:
            data = self._get(f"{self.base}/c/{self.category_id}.json")
            topics = data.get("topic_list", {}).get("topics", [])
        else:
            return []
        for topic in topics[:30]:
            tid = topic.get("id")
            if tid:
                entries.append({"message_id": f"discourse-topic-{tid}",
                                "link": f"{self.base}/t/{tid}", "topic_id": tid})
        return entries

    def fetch_topic(self, topic_id: int) -> list[dict]:
        """抓主题全部帖子，每帖归一为一条 raw dict（帖子≈邮件）。"""
        data = self._get(f"{self.base}/t/{topic_id}.json")
        posts = data.get("post_stream", {}).get("posts", [])
        title = data.get("title", "")
        raws = []
        for post in posts:
            pid = post.get("id")
            created = post.get("created_at", "")
            try:
                sent_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
            except ValueError:
                sent_at = datetime.now(timezone.utc)
            username = post.get("username", "")
            reply_to = post.get("reply_to_post_number")
            first_post_number = 1
            in_reply = ""
            if reply_to and reply_to != post.get("post_number"):
                in_reply = f"discourse-topic-{topic_id}-post-{reply_to}"
            elif post.get("post_number") != first_post_number:
                in_reply = f"discourse-topic-{topic_id}-post-1"
            raws.append({
                "message_id": f"discourse-topic-{topic_id}-post-{post.get('post_number', pid)}",
                "subject": title if post.get("post_number") == 1 else f"Re: {title}",
                "sender_email": f"{username}@discourse.llvm.org",
                "sender_name": post.get("name") or username,
                "sent_at": sent_at,
                "in_reply_to": in_reply,
                "refs": [in_reply] if in_reply else [],
                "body": html_to_text(post.get("cooked", "")),
                "source_url": f"{self.base}/t/{topic_id}/{post.get('post_number', 1)}",
            })
        return raws

    def fetch_raw(self, message_id: str) -> dict | None:
        """兼容 public_inbox 接口形态：topic 的首帖。"""
        m = re.match(r"discourse-topic-(\d+)$", message_id)
        if not m:
            return None
        raws = self.fetch_topic(int(m.group(1)))
        return raws[0] if raws else None
