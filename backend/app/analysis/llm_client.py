"""LLM 客户端（WP-09）。模式提取自 market_signal_hub/src/reporting/llm.py，
经生产验证的关键教训：
- anthropic SDK + base_url 覆盖直连 MiniMax Anthropic 兼容端点
- SDK max_retries=0 —— 禁止 SDK 隐式重试，重试集中编排（UT-12）
- MiniMax 强制 adaptive thinking 且忽略 budget_tokens：
  必须用 output_config.effort 控制思考深度；不指定/走错字段会让思考膨胀
  吃光 max_tokens → 空输出。effort 阶梯是正确性要求（AR-12）。

错误分类法：
- auth_config / bad_request: 不重试，直接失败
- timeout / connection / rate_limit / server_error / overloaded: 可退避重试
- 输出侧: ok / empty_output / thinking_overrun / truncated → effort 阶梯降档恢复
"""
import logging
from dataclasses import dataclass, field

import anthropic

logger = logging.getLogger(__name__)

TRANSIENT_CLASSES = {"timeout", "connection", "rate_limit", "server_error", "overloaded"}
NO_RETRY_CLASSES = {"auth_config", "bad_request"}
OUTPUT_STATUSES = {"ok", "empty_output", "thinking_overrun", "truncated"}


@dataclass
class CallResult:
    status: str = ""
    error_class: str = ""
    content: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    stop_reason: str = ""
    request_id: str = ""
    error_message: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def retriable(self) -> bool:
        return self.error_class in TRANSIENT_CLASSES or self.status in {
            "empty_output", "thinking_overrun", "truncated", "parse_error"}


def classify_error(exc: Exception) -> str:
    """异常 → 错误类别。auth_config 不重试（RP-02）。"""
    if isinstance(exc, anthropic.AuthenticationError):
        return "auth_config"
    if isinstance(exc, anthropic.RateLimitError):
        return "rate_limit"
    if isinstance(exc, anthropic.APIConnectionError):
        return "connection"
    if isinstance(exc, anthropic.APITimeoutError):
        return "timeout"
    if isinstance(exc, anthropic.InternalServerError):
        return "server_error"
    if isinstance(exc, anthropic.BadRequestError):
        return "bad_request"
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code == 529:
            return "overloaded"
        if exc.status_code >= 500:
            return "server_error"
        if exc.status_code in (401, 403):
            return "auth_config"
        if exc.status_code == 429:
            return "rate_limit"
        return "bad_request"
    if isinstance(exc, TimeoutError):
        return "timeout"
    return "unknown"


def classify_output(content: str, stop_reason: str, thinking_tokens: int,
                    output_tokens: int, max_tokens: int) -> str:
    """输出侧分类（AR-12/UT-12）。空内容不得标记成功。"""
    if not content.strip():
        # max_tokens 下没有任何正文，说明生成预算被非正文块（在强制
        # adaptive thinking 的端点上即思考块）耗尽；供应商不一定可靠地
        # 上报 thinking_tokens，因此不能只依赖该字段识别。
        if stop_reason == "max_tokens":
            return "thinking_overrun"
        if thinking_tokens > 0 and output_tokens >= max_tokens - 1:
            return "thinking_overrun"
        return "empty_output"
    if stop_reason == "max_tokens":
        return "truncated"
    return "ok"


def _value(obj, key: str, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def supports_adaptive_effort(model: str, base_url: str) -> bool:
    """是否可安全发送 adaptive thinking + output_config.effort。

    MiniMax M3.x 端点强制/接受该契约；claude-haiku-4-5 等 legacy
    extended-thinking 模型会拒绝 adaptive，因此不能无差别发送。
    """
    endpoint = f"{model} {base_url}".lower()
    return "minimax" in endpoint


class LLMClient:
    """单次调用封装。重试不在这里——编排层（retry.py）负责。"""

    def __init__(self, api_key: str, base_url: str = "", model: str = "",
                 max_tokens: int = 8192, client=None):
        self.model = model
        self.base_url = base_url
        self.max_tokens = max_tokens
        self.client = client or anthropic.Anthropic(
            api_key=api_key,
            base_url=base_url or None,
            max_retries=0,  # 禁隐式重试（UT-12 断言）
        )

    def call(self, system: str, user: str, effort: str = "high") -> CallResult:
        result = CallResult()
        kwargs: dict = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        # effort 控制思考预算——MiniMax 兼容端点的正确性开关。
        # 注意不是 x-effort 头：该自定义头会被端点静默忽略，必须把
        # adaptive thinking 与 output_config.effort 放进请求体。
        if effort and supports_adaptive_effort(self.model, self.base_url):
            kwargs["thinking"] = {"type": "adaptive"}
            kwargs["output_config"] = {"effort": effort}
        try:
            resp = self.client.messages.create(**kwargs)
        except Exception as exc:
            result.error_class = classify_error(exc)
            result.status = result.error_class
            result.error_message = str(exc)[:500]
            logger.warning("llm call failed class=%s", result.error_class)
            return result
        result.request_id = getattr(resp, "id", "") or ""
        result.stop_reason = getattr(resp, "stop_reason", "") or ""
        usage = getattr(resp, "usage", None)
        if usage:
            result.input_tokens = _value(usage, "input_tokens", 0) or 0
            result.output_tokens = _value(usage, "output_tokens", 0) or 0
            details = _value(usage, "output_tokens_details")
            result.thinking_tokens = (
                _value(details, "thinking_tokens", 0)
                or _value(usage, "thinking_tokens", 0) or 0
            )
        texts = []
        for block in _value(resp, "content", []) or []:
            if _value(block, "type", "") == "text":
                texts.append(_value(block, "text", "") or "")
        result.content = "\n".join(texts)
        result.status = classify_output(
            result.content, result.stop_reason, result.thinking_tokens,
            result.output_tokens, self.max_tokens)
        return result
