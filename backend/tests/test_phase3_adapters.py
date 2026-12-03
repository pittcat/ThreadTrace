"""三期源适配器离线测试：pipermail mbox / freebsd html+txt / ghidra issues。

夹具内联，不触网（替身纪律：URL 未命中必须显式失败）。
"""
import gzip
from datetime import datetime, timedelta, timezone

from app.collectors.freebsd import FreeBsdCollector
from app.collectors.ghidra import GhidraIssuesCollector
from app.collectors.pipermail import PipermailCollector, deobfuscate, iter_mbox

# ---------- pipermail 夹具 ----------

MBOX_SAMPLE = b"""From alice at example.com  Mon Dec  1 10:00:00 2026
From: alice at example.com (Alice)
Date: Mon, 01 Dec 2026 10:00:00 +0100
Subject: [PATCH] mtd: spi-nor: add flash support
Message-ID: <patch-1@example.com>

hello patch body line one
>From the body escaped line

--
2.47.3

From bob at example.com  Mon Dec  1 12:00:00 2026
From: bob at example.com (Bob)
Date: Mon, 01 Dec 2026 12:00:00 +0100
Subject: Re: [PATCH] mtd: spi-nor: add flash support
In-Reply-To: <patch-1@example.com>
References: <patch-1@example.com>
Message-ID: <reply-1@example.com>

looks good to me
"""


def make_mbox_gz(payload: bytes = MBOX_SAMPLE) -> bytes:
    return gzip.compress(payload)


class FakeResp:
    def __init__(self, text="", content=b"", payload=None):
        self.text = text
        self.content = content
        self._payload = payload
        self.status_code = 200
        self.headers = {}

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


def test_iter_mbox_splits_and_unescapes():
    msgs = list(iter_mbox(MBOX_SAMPLE))
    assert len(msgs) == 2
    # ">From" 转义行还原为 "From"
    body = msgs[0].get_payload()
    assert "From the body escaped line" in body
    assert ">From the body" not in body


def test_pipermail_threading_headers_and_deobfuscation():
    c = PipermailCollector(list_name="linux-mtd", base="https://lists.infradead.org",
                           client=FakeClient({
                               "https://lists.infradead.org/pipermail/linux-mtd/":
                                   FakeResp(content=make_mbox_gz()),
                           }))
    since = datetime.now(timezone.utc) - timedelta(days=7)
    entries = c.fetch_new_entries(since=since)
    assert len(entries) == 2
    root = c.fetch_raw("patch-1@example.com")
    reply = c.fetch_raw("reply-1@example.com")
    assert root is not None and reply is not None
    # 地址去混淆
    assert root["sender_email"] == "alice@example.com"
    assert root["sender_name"] == "Alice"
    # 线程头保真
    assert reply["in_reply_to"] == "patch-1@example.com"
    assert "patch-1@example.com" in reply["refs"]


def test_deobfuscate():
    assert deobfuscate("s.hauer at pengutronix.de") == "s.hauer@pengutronix.de"


# ---------- freebsd 夹具 ----------

FREEBSD_INDEX = """<html><body>
<a href="006181.html">Re: Raspberry Pi 3 no video output</a>
<a href="006185.html">Raspberry Pi 5 16gb - available for testing</a>
</body></html>"""

FREEBSD_TXT = b"""From nobody Fri Nov 06 00:32:22 2026
Message-ID: <rpi5-test@proton.me>
Date: Fri, 06 Nov 2026 00:32:22 +0000
From: noah <noah.34234@proton.me>
Subject: Raspberry Pi 5 16gb - available for testing

Hi, I have a raspberry pi 5 16gb ram.
"""


def make_freebsd_client():
    return FakeClient({
        "https://lists.freebsd.org/archives/freebsd-arm/202":
            FakeResp(text=FREEBSD_INDEX),
    })


def test_freebsd_index_parse():
    c = FreeBsdCollector(client=make_freebsd_client())
    entries = c.fetch_new_entries()
    nums = {e["message_id"] for e in entries}
    assert nums == {"006181", "006185"}


def test_freebsd_raw_fetch():
    class C(FakeClient):
        def get(self, url, params=None, **kw):
            if url.endswith(".txt"):
                return FakeResp(content=FREEBSD_TXT)
            return super().get(url, params, **kw)

    c = FreeBsdCollector(client=C({
        "https://lists.freebsd.org/archives/freebsd-arm/202":
            FakeResp(text=FREEBSD_INDEX),
    }))
    entries = c.fetch_new_entries()
    raw = c.fetch_raw(entries[0]["message_id"])
    assert raw is not None
    assert raw["message_id"] == "rpi5-test@proton.me"
    assert raw["sender_email"] == "noah.34234@proton.me"
    assert "raspberry pi 5" in raw["body"].lower()
    assert raw["source_url"].endswith(".html")


# ---------- ghidra 夹具 ----------

GHIDRA_ISSUES = [
    {
        "number": 10379, "title": "Decompiler: compare pointed-to size",
        "state": "open", "comments": 1,
        "created_at": "2026-12-02T12:54:53Z", "updated_at": "2026-12-02T17:55:59Z",
        "user": {"login": "ThreadCrash"}, "body": "decompiler loses type info",
        "html_url": "https://github.com/NationalSecurityAgency/ghidra/issues/10379",
        "comments_url": "https://api.github.com/x/comments",
    },
    {
        "number": 9000, "title": "Old issue outside window",
        "state": "open", "comments": 0,
        "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-01T00:00:00Z",
        "user": {"login": "someone"}, "body": "old",
        "html_url": "https://github.com/x/9000",
        "comments_url": "https://api.github.com/x/c9000",
    },
]

GHIDRA_COMMENTS = [
    {"id": 555, "created_at": "2026-12-02T15:00:00Z",
     "user": {"login": "maintainer"}, "body": "confirmed, looking into it",
     "html_url": "https://github.com/x#comment-555"},
]


def make_ghidra_client():
    class C(FakeClient):
        def get(self, url, params=None, **kw):
            if "comments" in url:
                return FakeResp(payload=GHIDRA_COMMENTS)
            if "/issues" in url:
                return FakeResp(payload=GHIDRA_ISSUES)
            raise AssertionError(f"unmocked URL hit: {url}")
    return C({})


def test_ghidra_entries_window_filter():
    c = GhidraIssuesCollector(client=make_ghidra_client())
    since = datetime.now(timezone.utc) - timedelta(days=7)
    entries = c.fetch_new_entries(since=since)
    # 老 issue（11/01 更新）被窗口过滤
    assert len(entries) == 1
    assert entries[0]["issue_number"] == 10379


def test_ghidra_thread_structure():
    c = GhidraIssuesCollector(client=make_ghidra_client())
    since = datetime.now(timezone.utc) - timedelta(days=7)
    entries = c.fetch_new_entries(since=since)
    raws = c.fetch_thread(entries[0]["issue_number"], comment_budget=[0])
    assert len(raws) == 2  # root + 1 comment
    root, comment = raws
    assert root["in_reply_to"] == ""
    assert comment["in_reply_to"] == root["message_id"]
    assert root["message_id"] in comment["refs"]
    assert root["sender_email"] == "ThreadCrash@users.noreply.github.com"
    assert "decompiler" in root["body"]
    assert comment["sender_name"] == "maintainer"
