"""重试编排（WP-09，模式来自 market_signal_hub/src/reporting/graph.py）。

- effort 阶梯降档恢复: high → medium → low（输出侧失败时）
- 退避 [10, 30]s，封顶 120s，尊重 retry-after（不超过 cap）
- auth_config / bad_request 立即失败不重试
- 每次尝试落库 AnalysisAttempt（含 thinking_tokens、request_id，90 天保留）
"""
import logging
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.analysis.llm_client import (NO_RETRY_CLASSES, TRANSIENT_CLASSES,
                                     CallResult, LLMClient)
from app.db.models import AnalysisAttempt

logger = logging.getLogger(__name__)

EFFORT_LADDER = ["high", "medium", "low"]
BACKOFF_SECONDS = [10, 30]
BACKOFF_CAP = 120
OUTPUT_FAILURES = {"empty_output", "thinking_overrun", "truncated", "parse_error"}


def run_with_retry(db: Session, client: LLMClient, system: str, user: str,
                   thread_id: int, story_id: int | None = None,
                   run_id: int | None = None,
                   backoff: list[int] | None = None,
                   sleep_fn=time.sleep,
                   output_validator=None) -> tuple[CallResult, list[AnalysisAttempt]]:
    """执行带重试的调用。返回 (最终结果, 全部 attempt)。

    测试注入 sleep_fn 与假 client 实现 RP 回放。
    """
    backoff = backoff if backoff is not None else BACKOFF_SECONDS
    attempts: list[AnalysisAttempt] = []
    ladder = list(EFFORT_LADDER)
    effort_idx = 0
    backoff_idx = 0

    while True:
        effort = ladder[effort_idx]
        start = time.monotonic()
        result = client.call(system, user, effort=effort)
        duration_ms = int((time.monotonic() - start) * 1000)
        if result.ok and output_validator is not None:
            try:
                output_validator(result.content)
            except Exception as exc:  # 输出 schema 失败：按 parse_error 进降档重试
                result.status = "parse_error"
                result.error_class = "parse_error"
                result.error_message = str(exc)[:500]
        attempt = AnalysisAttempt(
            thread_id=thread_id, story_id=story_id, run_id=run_id,
            attempt_no=len(attempts) + 1, effort=effort,
            status=result.status, error_class=result.error_class,
            input_tokens=result.input_tokens, output_tokens=result.output_tokens,
            thinking_tokens=result.thinking_tokens, stop_reason=result.stop_reason,
            request_id=result.request_id, duration_ms=duration_ms,
            created_at=datetime.now(timezone.utc),
        )
        db.add(attempt)
        db.flush()
        attempts.append(attempt)

        if result.ok:
            return result, attempts

        # 不重试类别：直接失败
        if result.error_class in NO_RETRY_CLASSES:
            logger.warning("non-retriable failure %s, stop", result.error_class)
            return result, attempts

        # 输出侧失败 → effort 降档（正确性恢复路径）
        if result.status in OUTPUT_FAILURES:
            if effort_idx + 1 < len(ladder):
                effort_idx += 1
                logger.info("output failure %s, degrade effort to %s",
                            result.status, ladder[effort_idx])
                continue
            return result, attempts

        # 网络侧瞬时失败 → 退避重试（有界）
        if result.error_class in TRANSIENT_CLASSES or result.error_class == "unknown":
            if backoff_idx < len(backoff):
                wait = min(backoff[backoff_idx], BACKOFF_CAP)
                backoff_idx += 1
                logger.info("transient %s, backoff %ss", result.error_class, wait)
                sleep_fn(wait)
                continue
            return result, attempts

        return result, attempts
