"""Ghidra Decompiler GitHub Issues 采集适配器（2026-12 接入）。

入口（实测匿名可用，无需 Token）：
  GET https://api.github.com/repos/NationalSecurityAgency/ghidra/issues
      ?labels=Feature: Decompiler&per_page=20&state=all
- 反编译器专题：类型恢复/控制流还原/伪代码输出——"反编译"方向的唯一公开讨论面
- issue = 线程根，comments = 回复（合成 References 链，管线原线程化逻辑直接适用）

速率纪律：匿名配额 60 req/h。每周期成本 = 1(列表) + 评论拉取数；
评论只对 comments>0 的 issue 拉取且每周期封顶 10 次——4 周期/天 ≈ ≤44 req，留有余量。
"""
import logging
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from app.collectors.ratelimit import HostRateLimiter

logger = logging.getLogger(__name__)

DEFAULT_UA = "ThreadTraceBot/0.1 (research; contact: operator)"
REPO = "NationalSecurityAgency/ghidra"
LABEL = "Feature: Decompiler"
MAX_COMMENT_FETCHES = 10  # 每周期评论拉取上限（匿名配额保护）
MAX_COMMENTS_PER_ISSUE = 20


class GhidraIssuesCollector:
    def __init__(self, list_name: str = "decompiler", base: str = "https://api.github.com",
                 user_agent: str = DEFAULT_UA, rate_limiter: HostRateLimiter | None = None,
                 client: httpx.Client | None = None):
        self.list_name = list_name
        self.base = base.rstrip("/")
        self.user_agent = user_agent
        self.rate_limiter = rate_limiter or HostRateLimiter()
        self.client = client or httpx.Client(
            headers={"User-Agent": user_agent,
                     "Accept": "application/vnd.github+json"},
            timeout=30, follow_redirects=True)
        self._issues: dict[int, dict] = {}

    def _get(self, url: str, params: dict | None = None) -> httpx.Response:
        host = urlparse(url).netloc
        self.rate_limiter.wait(host)
        resp = self.client.get(url, params=params)
        resp.raise_for_status()
        return resp

    @staticmethod
    def _ts(iso: str) -> datetime:
        return datetime.fromisoformat(iso.replace("Z", "+00:00"))

    def fetch_new_entries(self, since: datetime | None = None) -> list[dict]:
        """返回 [{message_id=issue:<n>, issue_number, link}]，按 updated_at 过滤。"""
        resp = self._get(f"{self.base}/repos/{REPO}/issues",
                         params={"labels": LABEL, "per_page": 20, "state": "all"})
        issues = resp.json()
        remaining = resp.headers.get("X-RateLimit-Remaining")
        if remaining is not None and int(remaining) < 10:
            logger.warning("ghidra: github 匿名配额仅剩 %s——本周期可能拉不全评论", remaining)
        entries = []
        for it in issues:
            if "pull_request" in it:  # PR 不算讨论帖
                continue
            if since and self._ts(it["updated_at"]) < since:
                continue
            num = it["number"]
            self._issues[num] = it
            entries.append({"message_id": f"issue:{num}", "issue_number": num,
                            "link": it["html_url"]})
        logger.info("ghidra: %s issues 窗口内", len(entries))
        return entries

    def fetch_thread(self, issue_number: int, comment_budget: list[int] | None = None) -> list[dict]:
        """issue + comments → 归一化消息列表（根 + References 链）。

        comment_budget: 单元素列表作计数器——跨 issue 共享本周期评论拉取配额。
        """
        it = self._issues.get(issue_number)
        if not it:
            return []
        num = issue_number
        root_mid = f"ghidra-{num}@github.com"
        user = it.get("user") or {}
        body = (it.get("body") or "")[:8000]
        state_note = f"\n\n[issue 状态: {it.get('state')}]" if it.get("state") == "closed" else ""
        raws = [{
            "message_id": root_mid,
            "subject": it.get("title") or "",
            "sender_email": f"{user.get('login', 'unknown')}@users.noreply.github.com",
            "sender_name": user.get("login", "unknown"),
            "sent_at": self._ts(it["created_at"]),
            "in_reply_to": "",
            "refs": [],
            "body": body + state_note,
            "source_url": it.get("html_url", ""),
        }]
        # 评论：有则拉，受周期配额约束
        want = it.get("comments", 0) > 0
        budget_ok = comment_budget is None or comment_budget[0] < MAX_COMMENT_FETCHES
        if want and budget_ok:
            if comment_budget is not None:
                comment_budget[0] += 1
            try:
                resp = self._get(it["comments_url"], params={"per_page": MAX_COMMENTS_PER_ISSUE})
                comments = resp.json()
            except Exception:
                logger.exception("ghidra: comments fetch failed for #%s", num)
                comments = []
            prev_mid = root_mid
            for c in comments[:MAX_COMMENTS_PER_ISSUE]:
                cu = c.get("user") or {}
                cmid = f"ghidra-{num}-c{c['id']}@github.com"
                raws.append({
                    "message_id": cmid,
                    "subject": f"Re: {it.get('title') or ''}",
                    "sender_email": f"{cu.get('login', 'unknown')}@users.noreply.github.com",
                    "sender_name": cu.get("login", "unknown"),
                    "sent_at": self._ts(c["created_at"]),
                    "in_reply_to": prev_mid,
                    "refs": [root_mid],
                    "body": (c.get("body") or "")[:8000],
                    "source_url": c.get("html_url", ""),
                })
                prev_mid = cmid
        return raws

    def fetch_raw(self, message_id: str) -> dict | None:
        """契约兜底：只取根（评论需走 fetch_thread）。"""
        num = int(message_id.split(":", 1)[1]) if ":" in message_id else 0
        raws = self.fetch_thread(num, comment_budget=[MAX_COMMENT_FETCHES])
        return raws[0] if raws else None
