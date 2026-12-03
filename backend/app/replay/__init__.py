"""夹具回放传输层（RP-01..06 替身边界，docs/plans/04 §2）。

设计：替身只覆盖出站 HTTP 边界。对 lore.kernel.org 的传输是"夹具感知"的：
- /{list}/new.atom ← 由夹具索引动态生成（entry 顺序/updated 取自 manifest）
- /{list}/{message-id}/raw ← fixtures/raw/<sample>/ 下的 .eml 原文
- 未收录 URL → 抛错（防"假绿"：未命中即失败纪律）

真实录制（scripts/record_fixtures.py）与合成夹具共用同一布局。
"""
import hashlib
import logging
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx

logger = logging.getLogger(__name__)

FIXTURES_ROOT = Path(__file__).resolve().parents[3] / "fixtures"


class FixtureNotFound(Exception):
    """请求的 URL 不在夹具中——按纪律必须显式失败。"""


class LoreFixtureTransport(httpx.BaseTransport):
    """lore 夹具传输：从 fixtures/raw/<sample>/ 的 .eml 文件服务。

    samples: {list_name: [(message_id, eml_path, updated_iso), ...]}
    """

    def __init__(self, index: dict[str, list[tuple[str, Path, str]]]):
        self.index = index
        self.requests: list[str] = []  # 请求审计（测试断言用）

    @classmethod
    def from_directory(cls, root: Path | None = None,
                       list_map: dict[str, str] | None = None) -> "LoreFixtureTransport":
        """扫描 fixtures/raw/<sample>/*.eml 构建索引。

        列表归属优先级：显式 list_map > manifest.yaml 的 list 标注 > 目录名。
        多个样本可共用同一列表（如 L1/L4/L6 都属 riscv）——索引合并。
        """
        root = root or FIXTURES_ROOT / "raw"
        manifest_lists: dict[str, str] = {}
        manifest_path = (root or FIXTURES_ROOT).parent / "manifest.yaml"
        if manifest_path.exists():
            import yaml
            data = yaml.safe_load(manifest_path.read_text()) or {}
            for sample, meta in (data.get("samples") or {}).items():
                if meta.get("list"):
                    manifest_lists[sample] = meta["list"]
        index: dict[str, list[tuple[str, Path, str]]] = {}
        for sample_dir in sorted(root.iterdir()) if root.exists() else []:
            if not sample_dir.is_dir():
                continue
            list_name = ((list_map or {}).get(sample_dir.name)
                         or manifest_lists.get(sample_dir.name)
                         or sample_dir.name)
            entries = index.setdefault(list_name, [])
            for eml in sorted(sample_dir.glob("*.eml")):
                mid, updated = _parse_eml_identity(eml)
                entries.append((mid, eml, updated))
        return cls(index)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        parsed = urlparse(url)
        parts = [p for p in parsed.path.split("/") if p]
        if parsed.netloc != "lore.kernel.org" or not parts:
            raise FixtureNotFound(f"URL not in fixtures: {url}")

        list_name = parts[0]
        if list_name not in self.index:
            raise FixtureNotFound(f"list not in fixtures: {list_name}")
        entries = self.index.get(list_name, [])

        if len(parts) == 2 and parts[1] == "new.atom":
            return httpx.Response(200, text=_render_atom(list_name, entries),
                                  headers={"content-type": "application/atom+xml"})

        if len(parts) >= 2 and parts[-1] == "raw":
            mid = unquote(parts[-2]) if len(parts) >= 3 else unquote(parts[1])
            norm = mid.strip("<>")
            for entry_mid, eml_path, _ in entries:
                if entry_mid == norm:
                    return httpx.Response(200, text=eml_path.read_text(),
                                          headers={"content-type": "text/plain"})
            raise FixtureNotFound(f"raw not in fixtures: {mid}")

        raise FixtureNotFound(f"URL not in fixtures: {url}")


def _parse_eml_identity(eml_path: Path) -> tuple[str, str]:
    """从 .eml 提取 (message_id 去 brackets, date_iso8601)——只读头部。"""
    from email.utils import parsedate_to_datetime
    mid, date = "", ""
    with open(eml_path) as f:
        for line in f:
            if line.lower().startswith("message-id:"):
                mid = line.split(":", 1)[1].strip().strip("<>")
            elif line.lower().startswith("date:"):
                raw = line.split(":", 1)[1].strip()
                try:
                    date = parsedate_to_datetime(raw).isoformat()
                except (TypeError, ValueError):
                    date = raw
            elif not line.strip():
                break
    return mid, date or "2025-01-01T00:00:00Z"


def _render_atom(list_name: str, entries: list[tuple[str, Path, str]]) -> str:
    items = []
    from urllib.parse import quote
    for mid, _p, updated in entries:
        # safe='@'：采集器正则按字面 @ 提取 message-id；brackets 已在索引时剥除
        link = f"https://lore.kernel.org/{list_name}/{quote(mid, safe='@')}/"
        items.append(f"""  <entry>
    <title>fixture</title>
    <link href="{link}"/>
    <id>{mid}</id>
    <updated>{updated}</updated>
  </entry>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>fixture feed {list_name}</title>
{chr(10).join(items)}
</feed>"""


class RecordedLLM:
    """LLM 录制替身：按 prompt 哈希匹配 fixtures/llm/<hash>.json，未命中即失败。

    与真实 LLMClient 同接口（call(system, user, effort) → result-like）。
    """

    def __init__(self, fixture_dir: Path | None = None, record: bool = False,
                 real_client=None):
        self.fixture_dir = fixture_dir or FIXTURES_ROOT / "llm"
        self.record = record
        self.real_client = real_client
        self.endpoint_fingerprint = "recorded-llm"

    @staticmethod
    def key(system: str, user: str, effort: str) -> str:
        return hashlib.sha256(f"{effort}|{system}|{user}".encode()).hexdigest()[:24]

    def call(self, system: str, user: str, effort: str = "low"):
        import json as _json
        from app.analysis.llm_client import CallResult
        key = self.key(system, user, effort)
        path = self.fixture_dir / f"{key}.json"
        if path.exists():
            data = _json.loads(path.read_text())
            return CallResult(status="ok", content=data["content"],
                             thinking_tokens=data.get("thinking_tokens", 0),
                             output_tokens=data.get("output_tokens", 0),
                             stop_reason=data.get("stop_reason", "end_turn"),
                             request_id=data.get("request_id", f"rec-{key}"))
        if self.record and self.real_client is not None:
            result = self.real_client.call(system, user, effort=effort)
            if result.ok:
                self.fixture_dir.mkdir(parents=True, exist_ok=True)
                path.write_text(_json.dumps({
                    "content": result.content,
                    "thinking_tokens": result.thinking_tokens,
                    "output_tokens": result.output_tokens,
                    "stop_reason": result.stop_reason,
                    "request_id": result.request_id,
                    "system": system[:200], "user": user[:200],  # 录制索引（人工核对用）
                }, ensure_ascii=False, indent=2))
            return result
        # 未命中即失败——绝不编造（防假绿纪律）
        return CallResult(status="error", error_class="fixture_miss", content="")
