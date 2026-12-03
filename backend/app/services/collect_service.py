"""采集编排（WP-05/WP-06/WP-13 接线）：源配置 → 适配器 → 入库管线 → 系列互链 → 打分。

可注入 collector_factory 实现离线回放（RP 系列替身边界 = 出站 HTTP 层）。
水印链第一环：每次采集落 FetchRun，RawMessage.fetch_run_id 回指（E2E-01 §1.5）。
AR-09：适配器默认使用进程级共享限速器——同 host 多子源聚合速率受限。
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.collectors.ratelimit import shared as shared_limiter
from app.db.models import FetchRun, RawMessage, Source, Thread
from app.pipeline.ingest import ingest_batch
from app.pipeline.threading import post_ingest_linkage
from app.scoring.service import rescore_threads  # noqa: F401 —— 兼容旧导入路径

logger = logging.getLogger(__name__)

# 子源 → (适配器类型, 列表/类目, 基础URL)。源私有规则边界（§0.3）
SUBSOURCE_MAP = {
    "linux:bpf": ("public_inbox", "bpf", "https://lore.kernel.org"),
    "linux:riscv": ("public_inbox", "linux-riscv", "https://lore.kernel.org"),
    "linux:mm": ("public_inbox", "linux-mm", "https://lore.kernel.org"),
    "linux:sched": ("public_inbox", "linux-rt-users", "https://lore.kernel.org"),
    "linux:baremetal": ("public_inbox", "linux-embedded", "https://lore.kernel.org"),
    # Discourse：target 为类目 id 或 search: 前缀关键词（lld 无独立类目，实测）
    "llvm:project": ("discourse", "5", "https://discourse.llvm.org"),
    "llvm:clang-frontend": ("discourse", "6", "https://discourse.llvm.org"),
    "llvm:backend": ("discourse", "search:lld OR linker OR codegen", "https://discourse.llvm.org"),
    # 二期源（2026-12 接入，上游入口已实测确认）：
    # QEMU  wiki 确认 qemu-devel 归档于 lore public-inbox；U-Boot 同站镜像 lists.denx.de
    "linux:qemu": ("public_inbox", "qemu-devel", "https://lore.kernel.org"),
    "linux:uboot": ("public_inbox", "u-boot", "https://lore.kernel.org"),
    # Zephyr/RISC-V 生态为 groups.io 托管：RSS 窗口 20 条，无线程头（降级线程化）
    "linux:zephyr": ("groupsio", "devel", "https://lists.zephyrproject.org"),
    # RISC-V 需求指定的 sw-dev@groups.riscv.org 已迁移 Google Groups（无机器可读 feed），
    # 取上游当前公开入口 apps-tools-software HC（软件生态协调组，groups.io 公开归档）
    "linux:riscv-eco": ("groupsio", "apps-tools-software", "https://lists.riscv.org"),
    # NuttX 为 Apache PonyMail：stats.lua 索引 + email.lua 正文，真实 RFC 线程头
    "linux:nuttx": ("ponymail", "dev@nuttx.apache.org", "https://lists.apache.org"),
    # 三期源（2026-12 接入，上游入口均已实测匿名可读）：
    # pipermail 月度 txt.gz mbox（infradead/buildroot 系）——完整 RFC 线程头
    "linux:barebox": ("pipermail", "barebox", "https://lists.infradead.org"),
    "linux:mtd": ("pipermail", "linux-mtd", "https://lists.infradead.org"),
    "linux:buildroot": ("pipermail", "buildroot", "https://lists.buildroot.org"),
    "linux:arm-kernel": ("pipermail", "linux-arm-kernel", "https://lists.infradead.org"),
    # sourceware public-inbox（与 lore 同构适配器直复用）+ lore devicetree
    "linux:binutils": ("public_inbox", "binutils", "https://inbox.sourceware.org"),
    "linux:gdb": ("public_inbox", "gdb-patches", "https://inbox.sourceware.org"),
    # devicetree@vger 未镜像于 lore（404 实测）；上游当前公开入口为 devicetree-spec
    # （Core Devicetree binding discussions——绑定/硬件描述核心列表，200 实测）
    "linux:devicetree": ("public_inbox", "devicetree-spec", "https://lore.kernel.org"),
    # FreeBSD 归档（HTML 索引 + .txt 原始邮件，完整线程头）
    "bsd:freebsd-arm": ("freebsd", "freebsd-arm", "https://lists.freebsd.org"),
    # Ghidra 反编译器 GitHub Issues（匿名 API，合成 References 链）
    "tooling:ghidra": ("ghidra", "decompiler", "https://api.github.com"),
}


def default_collector_factory(adapter: str, target: str, base: str):
    if adapter == "public_inbox":
        from app.collectors.public_inbox import PublicInboxCollector
        return PublicInboxCollector(list_name=target, base=base,
                                    rate_limiter=shared_limiter())
    if adapter == "discourse":
        from app.collectors.discourse import DiscourseCollector
        if target.startswith("search:"):
            return DiscourseCollector(search_query=target[len("search:"):], base=base,
                                      rate_limiter=shared_limiter())
        return DiscourseCollector(category_id=int(target), base=base,
                                  rate_limiter=shared_limiter())
    if adapter == "groupsio":
        from app.collectors.groupsio import GroupsIoCollector
        return GroupsIoCollector(group=target, base=base,
                                 rate_limiter=shared_limiter())
    if adapter == "ponymail":
        from app.collectors.ponymail import PonyMailCollector
        return PonyMailCollector(list_spec=target, base=base,
                                 rate_limiter=shared_limiter())
    if adapter == "pipermail":
        from app.collectors.pipermail import PipermailCollector
        return PipermailCollector(list_name=target, base=base,
                                  rate_limiter=shared_limiter())
    if adapter == "freebsd":
        from app.collectors.freebsd import FreeBsdCollector
        return FreeBsdCollector(list_name=target, base=base,
                                rate_limiter=shared_limiter())
    if adapter == "ghidra":
        from app.collectors.ghidra import GhidraIssuesCollector
        return GhidraIssuesCollector(list_name=target, base=base,
                                     rate_limiter=shared_limiter())
    raise ValueError(f"unknown adapter {adapter}")


def collect_source(db: Session, subsource_key: str,
                   collector_factory=None, since_days: int = 7,
                   trigger: str = "manual") -> dict:
    """采集单个子源。每次运行落 FetchRun 水印（含失败行，IT-06 证据）。"""
    src = db.scalar(select(Source).where(Source.subsource_key == subsource_key))
    if not src:
        raise ValueError(f"source {subsource_key} not configured")
    if not src.enabled:
        raise ValueError(f"source {subsource_key} disabled")
    mapping = SUBSOURCE_MAP.get(subsource_key)
    if not mapping:
        raise ValueError(f"no adapter mapping for {subsource_key}")
    adapter, target, base = mapping
    factory = collector_factory or default_collector_factory
    collector = factory(adapter, target, base)

    run = FetchRun(source_key=subsource_key, trigger=trigger, status="running")
    db.add(run)
    db.flush()

    try:
        since = datetime.now(timezone.utc) - timedelta(days=since_days)
        entries = collector.fetch_new_entries(since=since)
        raws = []
        for entry in entries[:40]:  # 单次采集上限，礼貌访问
            if adapter == "discourse":
                # 主题=线程，一次抓全帖（线程结构完整，优于逐帖增量）
                topic_id = entry.get("topic_id")
                if topic_id:
                    raws.extend(collector.fetch_topic(topic_id))
                continue
            if adapter == "ghidra":
                # issue+comments 一次展开（评论拉取共享周期配额）
                num = entry.get("issue_number")
                if num:
                    raws.extend(collector.fetch_thread(num, comment_budget=[0]))
                continue
            mid = entry.get("message_id")
            if not mid:
                continue
            raw = collector.fetch_raw(mid)
            if raw:
                raws.append(raw)
        stats = ingest_batch(db, src.community, raws, subsource_key,
                             fetch_run_id=run.id)
        linkage = post_ingest_linkage(db)
        rescore_threads(db)
        run.status = "completed"
        run.entries_seen = len(entries)
        run.created = stats["created"]
        run.duplicates = stats["duplicates"]
        run.finished_at = datetime.now(timezone.utc)
        db.commit()
        logger.info("collect %s: %s linkage=%s", subsource_key, stats, linkage)
        return {"source": subsource_key, "entries": len(entries),
                "fetch_run_id": run.id, **stats, **linkage}
    except Exception as exc:
        run.status = "failed"
        run.error = str(exc)[:500]  # 采集错误不含密钥（无 LLM 参与），但仍截断防膨胀
        run.finished_at = datetime.now(timezone.utc)
        db.commit()
        logger.warning("collect %s failed: %s", subsource_key, exc)
        raise


def backfill_source(db: Session, subsource_key: str, days: int = 30,
                    collector_factory=None, per_message_limit: int = 300) -> dict:
    """回填采集（月级数据爬取）：搜索 atom 入口 + 限速逐封抓取 + 同管线入库。"""
    src = db.scalar(select(Source).where(Source.subsource_key == subsource_key))
    if not src:
        raise ValueError(f"source {subsource_key} not configured")
    mapping = SUBSOURCE_MAP.get(subsource_key)
    if not mapping:
        raise ValueError(f"no adapter mapping for {subsource_key}")
    adapter, target, base = mapping
    if adapter != "public_inbox":
        raise ValueError("backfill only implemented for public_inbox sources")
    factory = collector_factory or default_collector_factory
    collector = factory(adapter, target, base)

    run = FetchRun(source_key=subsource_key, trigger=f"backfill-{days}d", status="running")
    db.add(run)
    db.flush()
    try:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        entries = collector.fetch_search_entries(since=since)
        raws = []
        for entry in entries[:per_message_limit]:
            mid = entry.get("message_id")
            if not mid:
                continue
            raw = collector.fetch_raw(mid)
            if raw:
                raws.append(raw)
        stats = ingest_batch(db, src.community, raws, subsource_key, fetch_run_id=run.id)
        linkage = post_ingest_linkage(db)
        rescore_threads(db)
        run.status = "completed"
        run.entries_seen = len(entries)
        run.created = stats["created"]
        run.duplicates = stats["duplicates"]
        run.finished_at = datetime.now(timezone.utc)
        db.commit()
        logger.info("backfill %s: %s", subsource_key, stats)
        return {"source": subsource_key, "entries": len(entries), **stats, **linkage}
    except Exception as exc:
        run.status = "failed"
        run.error = str(exc)[:500]
        run.finished_at = datetime.now(timezone.utc)
        db.commit()
        raise


def collect_all_enabled(db: Session, trigger: str = "schedule",
                        since_days: int = 7) -> list[dict]:
    """子源全开定时采集（WP-13）。单源失败不阻断其他源（IT-06 不崩溃断言）。"""
    sources = db.scalars(select(Source).where(Source.enabled.is_(True))).all()
    results = []
    for src in sources:
        if src.subsource_key not in SUBSOURCE_MAP:
            continue  # 二期源无适配器（I-07）
        try:
            results.append(collect_source(db, src.subsource_key,
                                          since_days=since_days, trigger=trigger))
        except Exception as exc:
            results.append({"source": src.subsource_key, "error": str(exc)[:200]})
    return results
