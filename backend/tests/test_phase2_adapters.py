"""二期源适配器离线测试：groups.io RSS（Zephyr/RISC-V）+ PonyMail（NuttX）。

夹具内联，不触网（替身纪律：URL 未命中必须显式失败）。
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.collectors.groupsio import GroupsIoCollector, subject_key
from app.collectors.ponymail import PonyMailCollector

# ---------- groups.io RSS 夹具 ----------

RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Zephyr Development</title>
<item>
  <title>Event: Zephyr: Arch WG Meeting (updated)</title>
  <link>https://lists.zephyrproject.org/g/devel/message/10380</link>
  <pubDate>Mon, 01 Dec 2026 08:00:00 -0800</pubDate>
  <author>calendar@lists.zephyrproject.org</author>
  <description>&lt;div&gt;calendar reminder&lt;/div&gt;</description>
</item>
<item>
  <title>CoAP Server on non-IP networks</title>
  <link>https://lists.zephyrproject.org/g/devel/message/10388</link>
  <pubDate>Tue, 02 Dec 2026 06:00:00 -0800</pubDate>
  <author>alice@example.com (Alice)</author>
  <description>&lt;div&gt;Hello all,&amp;#39; we use CoAP server&lt;/div&gt;</description>
</item>
<item>
  <title>Re: CoAP Server on non-IP networks</title>
  <link>https://lists.zephyrproject.org/g/devel/message/10390</link>
  <pubDate>Wed, 02 Dec 2026 09:09:00 -0800</pubDate>
  <author>bob@example.com</author>
  <description>&lt;div&gt;&amp;gt; we use CoAP server&lt;br&gt;yes upstream first&lt;/div&gt;</description>
</item>
</channel></rss>"""


class FakeResp:
    def __init__(self, text="", payload=None):
        self.text = text
        self._payload = payload
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeClient:
    """URL 白名单替身：未命中显式失败（防假绿）。"""

    def __init__(self, routes):
        self.routes = routes

    def get(self, url, params=None, **kw):
        for prefix, resp in self.routes.items():
            if url.startswith(prefix):
                return resp
        raise AssertionError(f"unmocked URL hit: {url}")


def make_rss_client():
    return FakeClient({
        "https://lists.zephyrproject.org/g/devel/rss": FakeResp(text=RSS_SAMPLE),
    })


def test_groupsio_entries_filter_calendar_spam():
    c = GroupsIoCollector(group="devel", base="https://lists.zephyrproject.org",
                          client=make_rss_client())
    entries = c.fetch_new_entries()
    # Event: 日历噪音被过滤，剩 2 条真实讨论
    assert len(entries) == 2
    assert entries[0]["message_id"] == "groupsio-devel-10388"


def test_groupsio_raw_threading_and_body():
    c = GroupsIoCollector(group="devel", base="https://lists.zephyrproject.org",
                          client=make_rss_client())
    entries = c.fetch_new_entries()
    root = c.fetch_raw(entries[0]["message_id"])
    reply = c.fetch_raw(entries[1]["message_id"])
    assert root is not None and reply is not None
    # 批次内主题链合成：回复挂到根消息
    assert reply["in_reply_to"] == root["message_id"]
    assert root["in_reply_to"] == ""
    # HTML 双重转义剥离后正文可读
    assert "we use CoAP server" in root["body"]
    assert "<" not in root["body"]
    # 作者邮箱解析
    assert root["sender_email"] == "alice@example.com"
    # 合成 id 稳定（跨采集去重的前提）
    assert root["message_id"] == "groupsio-devel-10388"
    assert root["source_url"].endswith("/message/10388")


def test_groupsio_since_filter():
    c = GroupsIoCollector(group="devel", base="https://lists.zephyrproject.org",
                          client=make_rss_client())
    # 10388 = 14:00 UTC、10390 = 17:09 UTC（-0800 换算）；窗口切在两者之间
    since = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)
    entries = c.fetch_new_entries(since=since)
    assert len(entries) == 1  # 仅 10390 在窗口内
    assert entries[0]["message_id"] == "groupsio-devel-10390"


def test_groupsio_fetch_raw_miss_returns_none():
    c = GroupsIoCollector(group="devel", base="https://lists.zephyrproject.org",
                          client=make_rss_client())
    c.fetch_new_entries()
    assert c.fetch_raw("groupsio-devel-99999") is None


def test_subject_key_strips_prefixes():
    assert subject_key("Re: [PATCH v2 1/3] foo bar") == "foo bar"
    assert subject_key("CoAP Server") == "coap server"


# ---------- PonyMail 夹具 ----------

STATS_JSON = {
    "hits": 2,
    "emails": [
        {"mid": "hash111", "epoch": 1796000000, "subject": "uname arch change",
         "message-id": "<m1@x>", "body": "truncated..."},
        {"mid": "hash222", "epoch": 1796100000, "subject": "Re: uname arch change",
         "message-id": "<m2@x>", "body": "truncated..."},
        {"mid": "hash_old", "epoch": 1000000000, "subject": "ancient",
         "message-id": "<m0@x>", "body": "truncated..."},
    ],
}

EMAIL_JSON = {
    "message-id": "<CA+realid@mail.gmail.com>",
    "subject": "Re: uname arch change arm64->aarch64",
    "from": "Alin Jerpelea <je...@gmail.com>",
    "epoch": 1796100000,
    "references": "<root@x> <parent@x>",
    "in-reply-to": "<parent@x>",
    "body": "full body here, not truncated",
    "permalinks": ["https://lists.apache.org/thread/hash222"],
}


def make_ponymail_client():
    return FakeClient({
        "https://lists.apache.org/api/stats.lua": FakeResp(payload=STATS_JSON),
        "https://lists.apache.org/api/email.lua": FakeResp(payload=EMAIL_JSON),
    })


def test_ponymail_entries_since_filter():
    c = PonyMailCollector(list_spec="dev@nuttx.apache.org",
                          client=make_ponymail_client())
    since = datetime.fromtimestamp(1796050000, tz=timezone.utc)
    entries = c.fetch_new_entries(since=since)
    # hash222 在窗口内；hash111 边界前、hash_old 远古被过滤
    assert [e["message_id"] for e in entries] == ["hash222"]


def test_ponymail_fetch_raw_full_message():
    c = PonyMailCollector(list_spec="dev@nuttx.apache.org",
                          client=make_ponymail_client())
    raw = c.fetch_raw("hash222")
    assert raw is not None
    # 真实 RFC message-id 提取（去尖括号）
    assert raw["message_id"] == "CA+realid@mail.gmail.com"
    # references 链完整——线程化走标准链（无降级）
    assert raw["refs"] == ["root@x", "parent@x"]
    assert raw["in_reply_to"] == "parent@x"
    # 完整正文而非 stats 截断版
    assert raw["body"] == "full body here, not truncated"
    assert raw["sender_email"] == "je...@gmail.com"
    assert raw["sender_name"] == "Alin Jerpelea"
    assert raw["source_url"] == "https://lists.apache.org/thread/hash222"


def test_ponymail_fetch_raw_missing_returns_none():
    c = PonyMailCollector(list_spec="dev@nuttx.apache.org",
                          client=FakeClient({
                              "https://lists.apache.org/api/email.lua":
                                  FakeResp(payload={"error": "not found"}),
                          }))
    assert c.fetch_raw("nonexistent") is None
