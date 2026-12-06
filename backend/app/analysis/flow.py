"""分析编排（WP-09 LangGraph 版）：线程 → 消毒 → 相关性门控 → LLM 提炼 → 校验 → 落库。

节点链（§0.3 契约：相关性判断 → 故事提炼 → 术语提取/解释 → 趋势预判）：
  prepare → relevance_gate → llm_extract → validate → persist
- relevance_gate：确定性降噪/过滤检查——被过滤线程不消耗模型调用（§2.4 成本控制）
- llm_extract：run_with_retry 编排（effort 阶梯/退避/attempt 落库）
- validate：schema + 枚举 + 引用存在性强制校验（AR-05/AR-12，半成品不入库）
- persist：story upsert by thread（AR-06：重试/重跑替换而非新增）

幂等（AR-06/REQ-E4）：input_hash = sha256(消息指纹 + 模型端点 + prompt 版本)。
存在同键成功 AnalysisRun → 直接复用，不调模型、不产生重复故事（UT-09）。
配置变更 → hash 变 → 允许重跑，但 story upsert 替换而非新增。
"""
import hashlib
import json
import logging
import re
import threading
from datetime import datetime, timezone
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.llm_client import LLMClient
from app.analysis.prompts import PROMPT_VERSION, TREND_CLASSES, build_story_prompt
from app.analysis.retry import run_with_retry
from app.analysis.sanitize import sanitize_email_body, wrap_untrusted
from app.db.models import (AnalysisRun, LIFECYCLE_STAGES, NOISE_SKIP_REASON,
                           RawMessage, STORY_STATUS_SKIPPED, Story, Term, Thread)

logger = logging.getLogger(__name__)

MAX_MESSAGES_PER_THREAD = 60
MAX_BODY_CHARS = 1500
MAX_INPUT_CHARS = 60000  # §2.7 输入规模上限（参考项目同款）

# 进程内按线程加锁：防并发重试产生重复（AR-06c；单机单进程部署形态下足够）
_thread_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def lock_for(thread_id: int) -> threading.Lock:
    with _locks_guard:
        return _thread_locks.setdefault(thread_id, threading.Lock())


class AnalysisError(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


# ---------------- 输入指纹与幂等（AR-06） ----------------

def compute_input_hash(messages: list[RawMessage], model_endpoint: str) -> str:
    """sha256(消息指纹序列 + 模型端点 + prompt 版本 + 清洗版本)。

    消息内容变化/密钥配置变更/prompt 修订 = 新输入 = 允许重新分析。
    """
    fp = "|".join(f"{m.message_id}:{len(m.body_text or '')}" for m in messages)
    raw = f"{fp}::{model_endpoint}::{PROMPT_VERSION}::sanitize-v1"
    return hashlib.sha256(raw.encode()).hexdigest()[:40]


def find_successful_run(db: Session, thread_id: int, input_hash: str) -> AnalysisRun | None:
    return db.scalar(
        select(AnalysisRun).where(
            AnalysisRun.thread_id == thread_id,
            AnalysisRun.input_hash == input_hash,
            AnalysisRun.status == "success",
        ).order_by(AnalysisRun.id.desc()))


# ---------------- 上下文准备 ----------------

def prepare_thread_context(db: Session, thread: Thread) -> tuple[str, list[str], list[RawMessage]]:
    """组装消毒后的邮件块。返回 (block, valid_message_ids, messages)。"""
    messages = list(db.scalars(
        select(RawMessage).where(RawMessage.thread_id == thread.id)
        .order_by(RawMessage.sent_at).limit(MAX_MESSAGES_PER_THREAD)
    ).all())
    parts, ids = [], []
    total = 0
    truncated = False
    for m in messages:
        body = sanitize_email_body(m.body_text or "")[:MAX_BODY_CHARS]
        block = f"--- message_id: <{m.message_id}> ---\n{wrap_untrusted(body)}"
        if total + len(block) > MAX_INPUT_CHARS:
            truncated = True
            break  # §2.7 截断策略：超上限线程取前段，证据由 attempt 输入指纹体现
        parts.append(block)
        ids.append(m.message_id)
        total += len(block)
    if truncated:
        logger.info("thread %s input truncated at %s chars", thread.id, MAX_INPUT_CHARS)
    return "\n\n".join(parts), ids, messages


def extract_json(text: str) -> dict:
    """从模型输出提取 JSON。容忍首尾噪声，但不接受无 JSON。"""
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise AnalysisError("no_json_in_output")
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError as exc:
        raise AnalysisError(f"invalid_json: {exc}")


def _string_list(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str)]


def _normalize_payload_shapes(payload: dict) -> list[str]:
    """规整真实模型的常见 schema 变体；不可辨认的可选字段降级丢弃。

    核心字段仍由 validate_story_payload 硬校验；这里处理的是 provenance/
    terms/positions 等附属结构，避免一个字符串类型偏差让整单分析崩溃。
    """
    warnings = []

    raw_refs = payload.get("message_refs", [])
    if isinstance(raw_refs, dict):
        ref_items = [{"field": field, "message_ids": ids}
                     for field, ids in raw_refs.items()]
    elif isinstance(raw_refs, list):
        ref_items = raw_refs
    else:
        ref_items = []
        if raw_refs:
            warnings.append(f"malformed_message_ref:{type(raw_refs).__name__}")
    refs = []
    for ref in ref_items:
        if not isinstance(ref, dict):
            warnings.append(f"malformed_message_ref:{type(ref).__name__}")
            continue
        field = ref.get("field")
        ids = _string_list(ref.get("message_ids", ref.get("evidence_ids", [])))
        if not isinstance(field, str) or not field.strip() or not ids:
            warnings.append("malformed_message_ref:missing_field_or_ids")
            continue
        refs.append({"field": field.strip(), "message_ids": ids})
    payload["message_refs"] = refs

    raw_trend_ids = payload.get("trend_evidence_ids", [])
    if isinstance(raw_trend_ids, (str, list)):
        payload["trend_evidence_ids"] = _string_list(raw_trend_ids)
    else:
        payload["trend_evidence_ids"] = []
        if raw_trend_ids:
            warnings.append("malformed_trend_evidence_ids")

    for key in ("positions", "terms"):
        value = payload.get(key, [])
        if not isinstance(value, list):
            payload[key] = []
            if value:
                warnings.append(f"malformed_{key}")
            continue
        kept = [item for item in value if isinstance(item, dict)]
        if len(kept) != len(value):
            warnings.append(f"malformed_{key}_item")
        payload[key] = kept
    return warnings


def validate_story_payload(payload: dict, valid_ids: list[str]) -> list[str]:
    """输出校验（AR-05 第二道防线 + CQ 判据）。

    返回警告列表；硬错误抛 AnalysisError。枚举值越界 = 硬错误（AR-12 防污染）。
    """
    if not isinstance(payload, dict):
        raise AnalysisError("payload_not_object")
    warnings = _normalize_payload_shapes(payload)
    if not isinstance(payload.get("title"), str) or not payload.get("title", "").strip():
        raise AnalysisError("missing_title")
    if (not isinstance(payload.get("embedded_significance"), str)
            or not payload.get("embedded_significance", "").strip()):
        raise AnalysisError("missing_embedded_significance")  # §5.5 硬要求
    trend = payload.get("trend_class", "")
    if trend and trend not in TREND_CLASSES:
        raise AnalysisError(f"trend_class_out_of_enum:{trend}")  # 注入改写防护（AR-05）
    stage = payload.get("lifecycle_stage", "")
    if stage and stage not in LIFECYCLE_STAGES:
        # D5 修复：非法枚举字段级降级——丢弃该字段保留其余分析，
        # 而非整单失败（真实模型偶把趋势词误填入 lifecycle 枚举）
        logger.warning("lifecycle_stage out of enum, dropped: %s", stage)
        payload["lifecycle_stage"] = ""
    valid = set(valid_ids)
    for ref in payload.get("message_refs", []):
        for mid in ref.get("message_ids", []):
            if mid.strip("<>") not in valid:
                warnings.append(f"phantom_ref:{mid}")  # 引用不存在的邮件 = 幻觉信号
    for mid in payload.get("trend_evidence_ids", []):
        if mid.strip("<>") not in valid:
            warnings.append(f"phantom_trend_evidence:{mid}")
    if payload.get("trend_class") == "landing" and not payload.get("trend_evidence_ids"):
        warnings.append("landing_without_evidence")  # CQ-05c 过度推断检查点
    return warnings


# ---------------- LangGraph 状态与节点 ----------------

class AnalysisState(TypedDict, total=False):
    thread_id: int
    story_id: int
    run_id: int
    messages_block: str
    valid_ids: list[str]
    skipped: bool
    skip_reason: str
    bypass_noise_gate: bool
    llm_content: str
    payload: dict
    warnings: list[str]
    error_class: str
    fail_reason: str


def build_graph(db: Session, client: LLMClient, sleep_fn=None):
    """构建分析 StateGraph。节点闭包共享 db/client（单线程执行，无共享态问题）。"""

    def prepare(state: AnalysisState) -> dict:
        thread = db.get(Thread, state["thread_id"])
        block, ids, _messages = prepare_thread_context(db, thread)
        if not ids:
            return {"error_class": "no_messages", "fail_reason": "no_messages"}
        return {"messages_block": block, "valid_ids": ids}

    def relevance_gate(state: AnalysisState) -> dict:
        """相关性判断节点：被降噪过滤的线程不消耗模型调用（§2.4 成本控制）。"""
        if state.get("error_class"):
            return {}
        thread = db.get(Thread, state["thread_id"])
        if state.get("bypass_noise_gate"):
            return {}  # 用户显式触发（手动分析/重试）：成本控制让位于明确意图
        if thread.status == "filtered" and not thread.whitelist_boost:
            return {"skipped": True, "skip_reason": "noise_filtered",
                    "fail_reason": "noise_filtered"}
        return {}

    def llm_extract(state: AnalysisState) -> dict:
        if state.get("error_class") or state.get("skipped"):
            return {}
        thread = db.get(Thread, state["thread_id"])
        system, user = build_story_prompt(thread.subject_norm, state["messages_block"])
        kwargs = {"sleep_fn": sleep_fn} if sleep_fn else {}
        def output_validator(content: str) -> None:
            payload = extract_json(content)
            validate_story_payload(payload, state.get("valid_ids", []))

        result, _attempts = run_with_retry(
            db, client, system, user, thread.id,
            story_id=state.get("story_id"), run_id=state.get("run_id"),
            output_validator=output_validator, **kwargs)
        if not result.ok:
            error_class = result.error_class or result.status
            fail_reason = error_class
            if result.status == "parse_error" and result.error_message:
                fail_reason = result.error_message
            return {"error_class": error_class, "fail_reason": fail_reason}
        return {"llm_content": result.content}

    def validate(state: AnalysisState) -> dict:
        if state.get("error_class") or state.get("skipped"):
            return {}
        try:
            payload = extract_json(state.get("llm_content", ""))
            warnings = validate_story_payload(payload, state.get("valid_ids", []))
        except AnalysisError as exc:
            return {"error_class": "parse_error", "fail_reason": exc.reason}
        if warnings:
            logger.info("story validation warnings thread=%s: %s", state["thread_id"], warnings)
        return {"payload": payload, "warnings": warnings}

    def persist(state: AnalysisState) -> dict:
        thread = db.get(Thread, state["thread_id"])
        story = db.scalar(select(Story).where(Story.thread_id == thread.id))
        if story is None:
            story = Story(thread_id=thread.id)
            db.add(story)
            db.flush()
        if state.get("skipped"):
            # 降噪门控跳过：模型从未被调用——记 skipped 而非 failed（跳过不是失败）。
            story.status = STORY_STATUS_SKIPPED
            story.fail_reason = state.get("skip_reason", NOISE_SKIP_REASON)
            db.flush()
            return {}
        if state.get("error_class"):
            story.status = "failed"
            story.fail_reason = state.get("fail_reason") or state["error_class"]
            thread.status = "failed"
            db.flush()
            return {}
        payload = state.get("payload", {})
        story.title = payload.get("title", "")
        story.pain_point = payload.get("pain_point", "")
        story.solution = payload.get("solution", "")
        story.positions_json = json.dumps(payload.get("positions", []), ensure_ascii=False)
        story.embedded_significance = payload.get("embedded_significance", "")
        # 枚举值已经 validate 把关；模型判断与确定性层冲突时以证据更强者为准（CQ-06 复核点）
        if payload.get("trend_class") in TREND_CLASSES:
            story.trend_class = payload["trend_class"]
            thread.trend_class = story.trend_class
        if payload.get("lifecycle_stage") in LIFECYCLE_STAGES:
            story.lifecycle_stage = payload["lifecycle_stage"]
            thread.lifecycle_stage = story.lifecycle_stage
        story.lifecycle_json = json.dumps(payload.get("lifecycle", []), ensure_ascii=False)
        story.message_refs_json = json.dumps(payload.get("message_refs", []), ensure_ascii=False)
        story.status = "completed"
        story.fail_reason = ""
        story.analysis_run_id = state.get("run_id")
        thread.status = "analyzed"

        for term_info in payload.get("terms", []):
            name = (term_info.get("term") or "").strip()
            if not name:
                continue
            term = db.scalar(select(Term).where(Term.term == name))
            if term is None:
                term = Term(term=name, brief=term_info.get("brief", ""),
                            difficulty=term_info.get("difficulty", "medium"),
                            linux_view=term_info.get("linux_view", ""),
                            llvm_view=term_info.get("llvm_view", ""),
                            embedded_view=term_info.get("embedded_view", ""),
                            status="auto_draft",
                            first_seen_thread_id=thread.id)
                db.add(term)
            else:
                term.occurrence_count += 1
                # 已复核术语不被新草稿覆盖（WP-14 复核纪律）
                if term.status == "auto_draft":
                    for field in ("linux_view", "llvm_view", "embedded_view"):
                        if not getattr(term, field) and term_info.get(field):
                            setattr(term, field, term_info[field])
        db.flush()
        return {}

    graph = StateGraph(AnalysisState)
    graph.add_node("prepare", prepare)
    graph.add_node("relevance_gate", relevance_gate)
    graph.add_node("llm_extract", llm_extract)
    graph.add_node("validate", validate)
    graph.add_node("persist", persist)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "relevance_gate")
    graph.add_edge("relevance_gate", "llm_extract")
    graph.add_edge("llm_extract", "validate")
    graph.add_edge("validate", "persist")
    graph.add_edge("persist", END)
    return graph.compile()


# ---------------- 主入口 ----------------

def analyze_thread(db: Session, thread: Thread, client: LLMClient,
                   sleep_fn=None, bypass_noise_gate: bool = False) -> Story:
    """分析单线程。幂等：同输入已成功则复用（UT-09）；失败可重试不重复。

    写库与 run 状态同事务（AR-06a）：调用方负责 commit。
    """
    with lock_for(thread.id):
        story = db.scalar(select(Story).where(Story.thread_id == thread.id))
        if story is None:
            story = Story(thread_id=thread.id, status="pending")
            db.add(story)
            db.flush()

        _block, _ids, messages = prepare_thread_context(db, thread)
        model_name = getattr(client, "model", "") or ""
        inner = getattr(client, "client", None)
        base_url = str(getattr(inner, "base_url", "") or "").strip("/")
        endpoint = f"{model_name}@{base_url}"
        input_hash = compute_input_hash(messages, endpoint)

        # 幂等命中：同输入已有成功运行 → 复用，不调模型（UT-09 核心断言）
        reuse = find_successful_run(db, thread.id, input_hash)
        if reuse is not None and story.status == "completed":
            logger.info("analysis reuse thread=%s run=%s", thread.id, reuse.id)
            return story

        run = AnalysisRun(thread_id=thread.id, input_hash=input_hash,
                          model_endpoint=endpoint, status="running")
        db.add(run)
        db.flush()

        graph = build_graph(db, client, sleep_fn=sleep_fn)
        final = graph.invoke({
            "thread_id": thread.id, "story_id": story.id, "run_id": run.id,
            "bypass_noise_gate": bypass_noise_gate,
        })

        story = db.scalar(select(Story).where(Story.thread_id == thread.id))
        if story.status == "completed":
            run.status = "success"
        elif story.status == STORY_STATUS_SKIPPED:
            run.status = "skipped"
            run.error_class = (story.fail_reason or "")[:32]
        else:
            run.status = "failed"
            run.error_class = final.get("error_class", "") or (story.fail_reason or "")[:32]
        run.finished_at = datetime.now(timezone.utc)
        db.flush()
        return story
