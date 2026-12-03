"""UT-13: Discourse 适配器（夹具驱动，离线）。"""
from datetime import datetime, timezone

from app.collectors.discourse import DiscourseCollector, html_to_text


class FakeClient:
    def __init__(self, payload):
        self.payload = payload

    def get(self, url, params=None, **kw):
        class R:
            status_code = 200
            def raise_for_status(self): pass
            def json(inner): return self.payload
        return R()


TOPIC_JSON = {
    "title": "RFC: vector predication for embedded RISC-V",
    "post_stream": {"posts": [
        {"id": 11, "post_number": 1, "username": "alice", "name": "Alice",
         "created_at": "2025-11-28T10:00:00Z", "cooked": "<p>proposal body</p>"},
        {"id": 12, "post_number": 2, "username": "bob", "name": "Bob",
         "created_at": "2025-11-28T11:00:00Z", "cooked": "<p>concerns about code size</p>",
         "reply_to_post_number": 1},
    ]},
}


def test_html_to_text():
    assert html_to_text("<p>hello <b>world</b></p>") == "hello world"


def test_fetch_topic_normalizes_posts():
    c = DiscourseCollector(client=FakeClient(TOPIC_JSON))
    raws = c.fetch_topic(42)
    assert len(raws) == 2
    first, second = raws
    assert first["subject"] == "RFC: vector predication for embedded RISC-V"
    assert first["in_reply_to"] == ""
    assert second["in_reply_to"] == "discourse-topic-42-post-1"  # 回复链保留
    assert second["body"] == "concerns about code size"
    assert "discourse.llvm.org" in second["sender_email"]
    assert first["source_url"].endswith("/t/42/1")
