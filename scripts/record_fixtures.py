"""真实夹具录制脚本（WP-01 预留，02-verification §夹具）。

从 lore.kernel.org 录制真实线程样本：
  python scripts/record_fixtures.py --list riscv --sample l7_real --max-messages 20 \
      --subject-filter "vector"

流程：抓 new.atom → 过滤/选 entry → 逐封抓 raw 存 fixtures/raw/<sample>/
→ 生成 manifest 条目骨架（标注留空待人工填写——标注即 ground truth，必须人工）。

礼貌纪律：共享限速器（2s 间隔）；失败即停不 hammer。
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import yaml  # noqa: E402

from app.collectors.public_inbox import PublicInboxCollector  # noqa: E402
from app.collectors.ratelimit import shared  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", required=True, help="lore 列表名（如 riscv）")
    parser.add_argument("--sample", required=True, help="样本 id（目录名）")
    parser.add_argument("--max-messages", type=int, default=20)
    parser.add_argument("--subject-filter", default="", help="只录主题含此串的线程")
    parser.add_argument("--since-days", type=int, default=30)
    args = parser.parse_args()

    out_dir = ROOT / "fixtures" / "raw" / args.sample
    out_dir.mkdir(parents=True, exist_ok=True)

    collector = PublicInboxCollector(list_name=args.list, rate_limiter=shared())
    from datetime import datetime, timedelta, timezone
    since = datetime.now(timezone.utc) - timedelta(days=args.since_days)
    entries = collector.fetch_new_entries(since=since)
    print(f"atom entries: {len(entries)}")

    recorded = 0
    import httpx
    for entry in entries:
        if recorded >= args.max_messages:
            break
        mid = entry.get("message_id")
        if not mid:
            continue
        try:
            resp = collector._get(f"{collector.base}/{args.list}/{mid}/raw")
        except httpx.HTTPStatusError as exc:
            print(f"skip {mid}: {exc.response.status_code}")
            continue
        text = resp.text
        if args.subject_filter and args.subject_filter.lower() not in text.lower():
            continue
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in mid)[:80]
        (out_dir / f"{safe}.eml").write_text(text)
        recorded += 1
        print(f"recorded {mid}")

    manifest_path = ROOT / "fixtures" / "manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text()) if manifest_path.exists() else {"version": 1, "samples": {}}
    if args.sample not in manifest["samples"]:
        manifest["samples"][args.sample] = {
            "list": args.list,
            "source_url": f"https://lore.kernel.org/{args.list}/",
            "fetched": datetime.now(timezone.utc).date().isoformat(),
            "annotations": {
                "expected_threads": None, "importance": None,
                "_todo": "人工填写标注——expected_trend/subject_contains/versions 等",
            },
        }
        manifest_path.write_text(yaml.dump(manifest, allow_unicode=True, sort_keys=False))
    print(f"done: {recorded} messages → {out_dir}")


if __name__ == "__main__":
    main()
