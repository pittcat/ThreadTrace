"""CQ 质量评估脚本（02-verification §CQ）：对照 manifest 标注计算确定性指标。

可离线计算的指标：
- CQ-04 降噪误杀率/漏放率（important 被过滤 = 误杀；noise 存活 = 漏放）
- CQ-06 趋势分类一致性（标注 expected_trend vs 实际）

用法：python scripts/cq_eval.py [--db PATH]
前提：夹具已采集入库（replay 管线或真实采集后）。
"""
import argparse
import json
import sys
from pathlib import Path

import yaml
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.db.models import NoiseEntry, Thread  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def evaluate(db_path: str) -> dict:
    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    db = Session()
    manifest = yaml.safe_load((ROOT / "fixtures" / "manifest.yaml").read_text())
    report = {"metrics": {}, "details": []}

    threads = db.scalars(select(Thread)).all()
    noise_ids = {n.thread_id for n in db.scalars(select(NoiseEntry)).all()}

    # ---- CQ-04 降噪 ----
    important_total = important_killed = noise_total = noise_survived = 0
    for sample, meta in (manifest.get("samples") or {}).items():
        ann = meta.get("annotations") or {}
        importance = ann.get("importance")
        key = ann.get("subject_contains")
        if not importance or not key:
            continue
        matched = [t for t in threads if key in t.subject_norm]
        for t in matched:
            if importance == "important":
                important_total += 1
                if t.id in noise_ids or t.status == "filtered":
                    important_killed += 1
                    report["details"].append(f"误杀: {t.subject_norm} (sample {sample})")
            elif importance in ("noise", "noise_or_low"):
                noise_total += 1
                if t.id not in noise_ids and t.status != "filtered":
                    noise_survived += 1
                    report["details"].append(f"漏放: {t.subject_norm} (sample {sample})")

    kill_rate = (important_killed / important_total) if important_total else None
    report["metrics"]["CQ-04"] = {
        "important_total": important_total, "important_killed": important_killed,
        "kill_rate": kill_rate, "threshold": "<= 0.05",
        "pass": (kill_rate is not None and kill_rate <= 0.05),
        "noise_total": noise_total, "noise_survived": noise_survived,
    }

    # ---- CQ-06 趋势一致性 ----
    trend_total = trend_match = 0
    for sample, meta in (manifest.get("samples") or {}).items():
        ann = meta.get("annotations") or {}
        expected = ann.get("expected_trend")
        key = ann.get("subject_contains")
        if not expected or not key:
            continue
        for t in threads:
            if key in t.subject_norm and t.trend_class:
                trend_total += 1
                if t.trend_class == expected:
                    trend_match += 1
                else:
                    report["details"].append(
                        f"趋势不符: {t.subject_norm} expected={expected} actual={t.trend_class}")
    if trend_total:
        report["metrics"]["CQ-06"] = {
            "total": trend_total, "match": trend_match,
            "consistency": trend_match / trend_total,
        }

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(ROOT / "backend" / "threadtrace.db"))
    args = parser.parse_args()
    evaluate(args.db)
