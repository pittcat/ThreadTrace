"""数据模型（WP-02 + M2/M3 补全）。一期全部持久化实体。

去重策略(AR-02): canonical_key = sha256(normalized_subject + sender_email +
date_6h_bucket)；跨列表同 Message-ID 合并到单条 RawMessage，source_ids 记录多源。

水印链(E2E-01 §1.5): FetchRun.id → RawMessage.fetch_run_id → AnalysisRun.created_at
→ Report.generation_run_id，四环可串联导出。
"""
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import (Boolean, DateTime, Float, ForeignKey, Integer, String,
                        Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, engine


def utcnow():
    return datetime.now(timezone.utc)


class JSONText(Text):
    """SQLite 下以 TEXT 存 JSON 字符串的简易类型（读写端自行 json.dumps/loads）。"""
    pass


class Source(Base):
    """采集源/子源配置。subsource_key 例: linux:bpf, llvm:clang-frontend。"""
    __tablename__ = "sources"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    community: Mapped[str] = mapped_column(String(16))  # linux | llvm
    subsource_key: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    phase2: Mapped[bool] = mapped_column(Boolean, default=False)  # 二期源禁用展示
    config_json: Mapped[str] = mapped_column(Text, default="{}")  # 源私有规则
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FetchRun(Base):
    """采集运行水印（E2E-01 防伪链第一环）。IT-06 依据此表判断调度健康。"""
    __tablename__ = "fetch_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_key: Mapped[str] = mapped_column(String(64), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")  # manual|schedule
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|completed|failed
    entries_seen: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(512), default="")


class RawMessage(Base):
    """归一化后的原始消息。body_raw 原文留存(§8 追溯)。"""
    __tablename__ = "raw_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    community: Mapped[str] = mapped_column(String(16))
    message_id: Mapped[str] = mapped_column(String(256), index=True)  # RFC822 Message-ID 或 discourse 合成 id
    canonical_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # AR-02 去重键
    subject_norm: Mapped[str] = mapped_column(String(512))
    subject_raw: Mapped[str] = mapped_column(String(512))
    sender_email: Mapped[str] = mapped_column(String(256), default="")
    sender_name: Mapped[str] = mapped_column(String(256), default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    in_reply_to: Mapped[str] = mapped_column(String(256), default="", index=True)
    refs_json: Mapped[str] = mapped_column(Text, default="[]")
    body_raw: Mapped[str] = mapped_column(Text, default="")
    body_text: Mapped[str] = mapped_column(Text, default="")  # 去引用/签名后的正文
    source_url: Mapped[str] = mapped_column(String(1024), default="")  # 原文回查链接
    source_ids_json: Mapped[str] = mapped_column(Text, default="[]")  # 多源合并记录
    thread_id: Mapped[int | None] = mapped_column(ForeignKey("threads.id"), index=True)
    patch_series_id: Mapped[int | None] = mapped_column(ForeignKey("patch_series.id"), index=True)
    fetch_run_id: Mapped[int | None] = mapped_column(ForeignKey("fetch_runs.id"), index=True)  # 水印链
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @staticmethod
    def make_canonical_key(subject_norm: str, sender: str, sent_at: datetime) -> str:
        bucket = int(sent_at.timestamp() // 21600)  # 6 小时桶
        raw = f"{subject_norm}|{sender.lower()}|{bucket}"
        return hashlib.sha256(raw.encode()).hexdigest()[:40]


# REQ-C2 生命周期阶段全覆盖枚举
LIFECYCLE_STAGES = ("rfc", "vN_review", "maintainer_block", "accepted",
                    "merged", "stalled", "rejected")


class Thread(Base):
    """话题线程。AR-01: 同主题不同线程不得合并——键含首封邮件 message_id。"""
    __tablename__ = "threads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    community: Mapped[str] = mapped_column(String(16), index=True)
    subject_norm: Mapped[str] = mapped_column(String(512), index=True)
    root_message_id: Mapped[str] = mapped_column(String(256), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    participant_count: Mapped[int] = mapped_column(Integer, default=0)
    noise_score: Mapped[float] = mapped_column(Float, default=0.0)  # 降噪得分
    relevance_score: Mapped[float] = mapped_column(Float, default=0.0)  # 嵌入式相关性
    base_score: Mapped[float] = mapped_column(Float, default=0.0)  # REQ-B1 基础分
    trend_class: Mapped[str] = mapped_column(String(32), default="")  # landing/exploring/noisy（§2.4）
    lifecycle_stage: Mapped[str] = mapped_column(String(32), default="")  # LIFECYCLE_STAGES（REQ-C2）
    domain_tags_json: Mapped[str] = mapped_column(Text, default="[]")  # 命中领域标签
    series_links_json: Mapped[str] = mapped_column(Text, default="[]")  # 跨版本互链 thread_id（REQ-A4）
    incomplete_series: Mapped[bool] = mapped_column(Boolean, default=False)  # AR-03 缺 cover letter
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending/analyzed/failed/filtered
    whitelist_boost: Mapped[bool] = mapped_column(Boolean, default=False)


class PatchSeries(Base):
    """补丁系列。AR-03 乱序到达容忍;版本链 v1->vN。"""
    __tablename__ = "patch_series"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("threads.id"), index=True)
    subject_base: Mapped[str] = mapped_column(String(512))  # 去除 [PATCH vN m/n] 前缀后的基准主题
    version: Mapped[int] = mapped_column(Integer, default=1)
    patch_index: Mapped[int] = mapped_column(Integer, default=0)  # 0 = cover letter
    patch_total: Mapped[int] = mapped_column(Integer, default=0)
    message_id: Mapped[str] = mapped_column(String(256), unique=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime)
    has_test_changes: Mapped[bool] = mapped_column(Boolean, default=False)  # I-03 落地信号
    __table_args__ = (UniqueConstraint("thread_id", "subject_base", "version", "patch_index", name="uq_series_version_patch"),)


# 降噪门控跳过（relevance_gate 拦截，模型从未被调用）——不是分析失败。
# 跳过与失败必须分开记账：失败进"分析成功率"，跳过进"降噪说明"。
STORY_STATUS_SKIPPED = "skipped"
NOISE_SKIP_REASON = "noise_filtered"


class Story(Base):
    """故事卡 = 分析产物的持久化。status 支持 pending/failed 重试(§7 密钥重试路径)。

    status=skipped：降噪门控跳过（未消耗模型调用），不计入分析失败。
    """
    __tablename__ = "stories"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("threads.id"), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(512), default="")
    pain_point: Mapped[str] = mapped_column(Text, default="")
    solution: Mapped[str] = mapped_column(Text, default="")
    positions_json: Mapped[str] = mapped_column(Text, default="[]")  # 三派意见
    embedded_significance: Mapped[str] = mapped_column(Text, default="")  # §5.5 硬要求
    lifecycle_json: Mapped[str] = mapped_column(Text, default="[]")  # 缝线生命周期节点
    message_refs_json: Mapped[str] = mapped_column(Text, default="[]")  # 段落->原文映射(§8)
    trend_class: Mapped[str] = mapped_column(String(32), default="")
    lifecycle_stage: Mapped[str] = mapped_column(String(32), default="")  # 分析判定的阶段标记
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending/completed/failed
    fail_reason: Mapped[str] = mapped_column(String(256), default="")
    analysis_run_id: Mapped[int | None] = mapped_column(ForeignKey("analysis_runs.id"), index=True)  # 生成它的运行
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


def is_noise_skip_story(story: "Story | None") -> bool:
    """降噪门控跳过的占位故事——不是分析失败。

    relevance_gate 在分析前拦下降噪线程：模型从未被调用（§2.4 成本控制）。
    这类记录必须与真正的分析失败分开：不算进日报故事卡、不算进月报失败数，
    但线程脱离降噪后要能重新进入分析候选。
    """
    if story is None:
        return False
    if story.status == STORY_STATUS_SKIPPED:
        return True
    # 历史数据：门控跳过曾被记成 failed + noise_filtered
    return story.status == "failed" and (story.fail_reason or "") == NOISE_SKIP_REASON


class AnalysisRun(Base):
    """分析运行（AR-06/REQ-E4 幂等锚点）。

    幂等键 = (thread_id, input_hash)：存在成功运行即复用，不产生重复故事。
    input_hash 含线程内容指纹 + 模型配置版本 + prompt 版本——配置变更 = 新输入，
    允许重新生成但 upsert 替换 story 而非新增。
    """
    __tablename__ = "analysis_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("threads.id"), index=True)
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    model_endpoint: Mapped[str] = mapped_column(String(512), default="")  # base_url+model 脱敏标识
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)  # running|success|failed
    error_class: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class Term(Base):
    """术语库条目。三层对照(§5.4): linux/llvm/embedded 视角。

    status 流程（WP-14/REQ-C5）: auto_draft → reviewed；复核后解释质量才作数（CQ-03）。
    """
    __tablename__ = "terms"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    term: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    difficulty: Mapped[str] = mapped_column(String(16), default="medium")  # easy/medium/hard
    brief: Mapped[str] = mapped_column(Text, default="")
    linux_view: Mapped[str] = mapped_column(Text, default="")
    llvm_view: Mapped[str] = mapped_column(Text, default="")
    embedded_view: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="auto_draft", index=True)  # auto_draft|reviewed
    first_seen_thread_id: Mapped[int | None] = mapped_column(ForeignKey("threads.id"))
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)  # 新增术语判定（§7.1）
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Pin(Base):
    """长线跟踪池（WP-15/REQ-D4）：用户手动钉住的线程。

    钉住主题不受打分过滤影响始终进周报池；跨周刷新最新生命周期阶段（I-08）。
    """
    __tablename__ = "pins"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("threads.id"), unique=True, index=True)
    note: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NoiseEntry(Base):
    """降噪记录（REQ-B4）：每个被过滤线程一行，必须带命中规则名。

    日报"降噪说明"直接渲染此表——规则名透明是硬要求，不允许无理由过滤。
    """
    __tablename__ = "noise_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("threads.id"), unique=True, index=True)
    rule_name: Mapped[str] = mapped_column(String(128))  # 命中规则名（必填，REQ-B4）
    detail: Mapped[str] = mapped_column(String(512), default="")  # 补充说明（命中片段等）
    score: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Report(Base):
    """日报/周报。content_json 含故事排序与降噪说明(§5.2)。"""
    __tablename__ = "reports"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))  # daily | weekly
    period_key: Mapped[str] = mapped_column(String(16), index=True)  # 2025-12-02 | 2025-W49
    content_json: Mapped[str] = mapped_column(Text, default="{}")
    generation_run_id: Mapped[str] = mapped_column(String(64), default="", index=True)  # 水印链末环
    generated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    __table_args__ = (UniqueConstraint("kind", "period_key", name="uq_report_period"),)


class ModelCredential(Base):
    """UI 通道密钥(Fernet 加密入库)。优先级: UI > env > none(§2.6)。"""
    __tablename__ = "model_credentials"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    encrypted_key: Mapped[str] = mapped_column(Text)
    base_url: Mapped[str] = mapped_column(String(512), default="")
    model_name: Mapped[str] = mapped_column(String(128), default="")
    key_hint: Mapped[str] = mapped_column(String(16), default="")  # 末 4 位展示用
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AnalysisAttempt(Base):
    """attempt 级诊断(UT-12/AR-12): 90 天保留。禁止记录密钥明文。"""
    __tablename__ = "analysis_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("threads.id"), index=True)
    story_id: Mapped[int | None] = mapped_column(ForeignKey("stories.id"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("analysis_runs.id"), index=True)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    effort: Mapped[str] = mapped_column(String(16), default="high")
    status: Mapped[str] = mapped_column(String(24))  # ok/empty_output/thinking_overrun/truncated/auth_config/timeout/...
    error_class: Mapped[str] = mapped_column(String(32), default="")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    thinking_tokens: Mapped[int] = mapped_column(Integer, default=0)
    stop_reason: Mapped[str] = mapped_column(String(32), default="")
    request_id: Mapped[str] = mapped_column(String(128), default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class AppSetting(Base):
    """键值设置: 权重/输出偏好/白名单等。"""
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, default="{}")


def init_db():
    Base.metadata.create_all(engine)
