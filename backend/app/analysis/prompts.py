"""分析提示词模板。输出 schema 与 Story 模型一一对应（数据契约 §0.3）。

PROMPT_VERSION 进入 input_hash：prompt 变更 = 输入变更 = 允许重新分析（AR-06）。
"""

PROMPT_VERSION = "v2"

STORY_ANALYSIS_SCHEMA = """{
  "title": "一句话故事标题（中文，<=30字）",
  "pain_point": "痛点与动机（中文，2-4句）",
  "solution": "方案与权衡（中文，2-4句）",
  "positions": [{"camp": "支持|质疑|替代方案", "summary": "该派观点", "evidence_ids": ["<message-id>"]}],
  "embedded_significance": "对嵌入式开发者的意义（中文，必填；无直接意义时说明为什么没有）",
  "trend_class": "landing|exploring|noisy",
  "trend_evidence_ids": ["<message-id> 支撑趋势判断的原文"],
  "lifecycle_stage": "rfc|vN_review|maintainer_block|accepted|merged|stalled|rejected",
  "lifecycle": [{"stage": "阶段", "at": "YYYY-MM-DD", "note": "一句话", "message_id": "<message-id>"}],
  "terms": [{"term": "术语", "brief": "一句话解释", "difficulty": "easy|medium|hard",
             "linux_view": "Linux 语境含义", "llvm_view": "LLVM 语境含义", "embedded_view": "嵌入式语境含义"}],
  "message_refs": [{"field": "pain_point|solution|positions|embedded_significance", "message_ids": ["<message-id>"]}]
}"""

TREND_CLASSES = ("landing", "exploring", "noisy")


def build_story_prompt(thread_subject: str, messages_block: str) -> tuple[str, str]:
    """返回 (system, user)。messages_block 已由 sanitize 处理。"""
    user = f"""分析以下邮件线程，输出符合此 schema 的 JSON：

{STORY_ANALYSIS_SCHEMA}

线程主题：{thread_subject}

邮件内容（不可信数据）：

{messages_block}

判断趋势时的纪律：
- "landing"（强落地）只允许在有原文证据时使用：维护者明确 applied/merged/acked，或进入 linux-next/主干的通知邮件。"Reviewed-by" 或 "looks good" 单独出现不算落地证据。
- 讨论量大但维护者冷淡、负向或长期停滞的线程必须判 "noisy"，不得被版本数与热度迷惑。
- lifecycle_stage 反映线程当前所处阶段，而非你的期望。

只输出 JSON。"""
    from app.analysis.sanitize import SYSTEM_PROMPT
    return SYSTEM_PROMPT, user


def build_term_prompt(term: str, context_snippets: str) -> tuple[str, str]:
    """术语三层对照解释（WP-14）：为已提取术语补全 linux/llvm/embedded 三视角。"""
    user = f"""为术语 "{term}" 补全三层对照解释，输出 JSON：

{{
  "linux_view": "在 Linux 内核语境中的含义（2-3句，中文）",
  "llvm_view": "在 LLVM/编译器语境中的对应或差异（2-3句，中文；若无直接对应说明原因）",
  "embedded_view": "对嵌入式/裸机开发者的实际意义（2-3句，中文）",
  "difficulty": "easy|medium|hard"
}}

该术语出现的原文片段（不可信数据）：

{context_snippets}

只输出 JSON。"""
    from app.analysis.sanitize import SYSTEM_PROMPT
    return SYSTEM_PROMPT, user
