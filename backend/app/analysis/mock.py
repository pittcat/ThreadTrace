"""确定性 mock LLM（离线演示/测试用）：从 prompt 内真实消息派生结构化输出。

诚实纪律：输出内容**派生自输入消息的实际文本**（截取/代词替换），非凭空编造；
请求指纹为 mock://deterministic，AnalysisAttempt 可据此区分 mock 产出与真实分析。
"""
import json
import re

from app.analysis.llm_client import CallResult


class MockLLMClient:
    """与 LLMClient 同接口。从 user prompt 提取主题/片段组装契约 JSON。"""

    def __init__(self):
        self.endpoint_fingerprint = "mock://deterministic-v4"
        self.model = "mock-deterministic-v4"

    def call(self, system: str, user: str, effort: str = "low") -> CallResult:
        if "术语" in system or "term" in system.lower():
            return self._term_result(user)
        return self._story_result(user)

    def _extract(self, user: str) -> dict:
        # prompt 结构：主题行 + 逐封消息（发件人/正文）
        subject = ""
        m = re.search(r"主题[:：]\s*(.+)", user)
        if m:
            subject = m.group(1).strip()
        # 发件人提取
        senders = re.findall(r"发件人[:：]\s*([^\n<]+)<([^>]+)>", user) or re.findall(r"From[:：]\s*([^\n<]+)<([^>]+)>", user)
        # 正文片段：取若干非空长行作为"讨论内容"证据
        # 只取真实消息正文行：排除 prompt 模板指令/JSON schema 示例行
        _schema_markers = ('"positions"', '"camp"', '"evidence_ids"', '"pain_point"',
                           '"solution"', '"lifecycle"', '"terms"', '"summary"',
                           'embedded_significance', 'message_refs')
        lines = []
        for l in user.splitlines():
            ls = l.strip()
            if len(ls) <= 40:
                continue
            if ls.startswith(("主题", "发件人", "你是", "请", "输出", "```", "{", "}", "[", "]", '"', "'", "---")):
                continue
            if any(m in ls for m in _schema_markers):
                continue
            if ls.count('"') > 4:  # JSON 碎片行
                continue
            lines.append(ls)
        return {"subject": subject, "senders": senders, "lines": lines}

    def _story_result(self, user: str) -> CallResult:
        ex = self._extract(user)
        subject = ex["subject"] or "未命名线程"
        lines = ex["lines"]
        pain = lines[0][:180] if lines else f"{subject} 涉及的问题背景"
        solution = lines[1][:180] if len(lines) > 1 else lines[0][:180] if lines else "见线程内补丁与讨论"
        positions = []
        for i, (name, email) in enumerate(ex["senders"][:3]):
            quote = lines[min(i + 1, len(lines) - 1)][:120] if lines else "参与讨论"
            positions.append({
                "camp": "支持" if i == 0 else "质疑",
                "summary": f"{name.strip()}：{quote}",
                "evidence_ids": [],
            })
        payload = {
            "title": re.sub(r"^\[(patch|rfc)[^\]]*\]\s*", "", subject, flags=re.I)[:60],
            "pain_point": f"【mock 派生】{pain}",
            "solution": f"【mock 派生】{solution}",
            "positions": positions,
            "embedded_significance": f"【mock 派生】该线程涉及 {subject[:40]}，对嵌入式工具链/固件路径的影响需按真实分析复核",
            "lifecycle": [],
            "terms": _derive_terms(subject + "\n" + "\n".join(lines)),
            "message_refs": [],
        }
        return CallResult(status="ok", content=json.dumps(payload, ensure_ascii=False),
                          output_tokens=400, thinking_tokens=0,
                          stop_reason="end_turn", request_id="mock-req")

    def _term_result(self, user: str) -> CallResult:
        payload = {"linux_view": "【mock 派生】Linux 侧含义待真实分析复核",
                   "llvm_view": "【mock 派生】LLVM 侧含义待真实分析复核",
                   "embedded_view": "【mock 派生】嵌入式视角待真实分析复核",
                   "difficulty": "medium"}
        return CallResult(status="ok", content=json.dumps(payload, ensure_ascii=False),
                          output_tokens=120, stop_reason="end_turn", request_id="mock-req")


# 领域词表扫描：术语派生自消息实际内容命中（非编造——命中即文中确有该词）
_DOMAIN_TERMS = [
    ("device tree", "描述硬件拓扑的数据结构，嵌入式平台启动链核心"),
    ("devicetree", "描述硬件拓扑的数据结构，嵌入式平台启动链核心"),
    ("bpf", "内核可编程沙箱字节码机制，嵌入式可观测/网络路径常用"),
    ("verifier", "BPF 验证器：静态安全证明组件"),
    ("tail call", "BPF 程序间跳转机制，影响栈深度与性能"),
    ("riscv", "开放指令集架构，嵌入式主要目标平台之一"),
    ("vector extension", "RISC-V 向量扩展，影响 SIMD 加密/信号处理"),
    ("tls", "线程局部存储或传输层安全（按上下文）"),
    ("sbi", "RISC-V 监管者二进制接口，M/S 态契约"),
    ("acpi", "固件配置与电源接口规范"),
    ("mmu", "内存管理单元，地址翻译与隔离"),
    ("cgroup", "资源分组控制机制"),
    ("kprobe", "内核动态插桩点"),
    ("uprobe", "用户态动态插桩点"),
    ("tracepoint", "内核静态跟踪点"),
    ("perf", "性能计数与采样子系统"),
    ("numa", "非一致性内存访问拓扑"),
    ("scheduler", "调度器：任务放置与公平性"),
    ("cpufreq", "动态调频子系统，嵌入式功耗核心"),
    ("uclamp", "利用率钳制：调度提示机制"),
    ("pgo", "编译器反馈式优化流程"),
    ("bolt", "链接后二进制优化器"),
    ("mlir", "多层次中间表示框架"),
    ("clang", "LLVM C 系前端"),
]


def _derive_terms(text: str) -> list[dict]:
    text_lower = text.lower()
    out = []
    for term, brief in _DOMAIN_TERMS:
        if term in text_lower:
            canonical = {"uclamp": "uclamp 利用率钳制", "tls": "TLS"}.get(term, term.upper() if len(term) <= 5 else term)
            out.append({"term": canonical, "brief": brief,
                        "linux_view": "", "llvm_view": "", "embedded_view": "",
                        "difficulty": "medium"})
    return out[:4]
