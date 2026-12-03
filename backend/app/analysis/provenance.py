"""分析产物来源识别与 mock 隔离。

TT_MOCK_LLM 只应用于离线演示/回放测试。生产阅读面（报告/详情）必须能区分
真实模型产物与 mock 产物：mock 产物在非 mock 模式下不得冒充正式分析结果。
"""
import os

from sqlalchemy.orm import Session

from app.db.models import AnalysisRun, Story

MOCK_TEXT_MARKER = "【mock 派生】"
MOCK_ENDPOINT_PREFIXES = ("mock-deterministic", "mock://")


def mock_mode_enabled() -> bool:
    """当前进程是否显式处于 mock 演示模式。"""
    return os.environ.get("TT_MOCK_LLM") == "1"


def endpoint_is_mock(endpoint: str | None) -> bool:
    return bool(endpoint and endpoint.startswith(MOCK_ENDPOINT_PREFIXES))


def story_text_is_mock(story: Story) -> bool:
    return any(
        MOCK_TEXT_MARKER in (value or "")
        for value in (story.pain_point, story.solution, story.embedded_significance)
    )


def story_is_mock_derived(db: Session, story: Story | None) -> bool:
    """识别 story 是否由 mock 客户端产生。

    优先看内容标记（覆盖历史库中 run 关联缺失/被重写的数据），
    再看生成该 story 的 AnalysisRun 端点指纹。
    """
    if story is None:
        return False
    if story_text_is_mock(story):
        return True
    if story.analysis_run_id:
        run = db.get(AnalysisRun, story.analysis_run_id)
        if run is not None and endpoint_is_mock(run.model_endpoint):
            return True
    return False


def story_analysis_source(db: Session, story: Story | None) -> str:
    """返回分析来源：mock / real / unknown。"""
    if story is None:
        return "unknown"
    if story_is_mock_derived(db, story):
        return "mock"
    if story.analysis_run_id:
        return "real"
    return "unknown"


def story_reportable(db: Session, story: Story | None) -> bool:
    """非 mock 模式下，mock 派生 story 不得进入正式报告。"""
    if story is None:
        return False
    return mock_mode_enabled() or not story_is_mock_derived(db, story)


def story_needs_real_reanalysis(db: Session, story: Story | None) -> bool:
    """生产模式下遇到 mock story：需要用户显式触发真实模型重跑。"""
    return bool(story) and story_is_mock_derived(db, story) and not mock_mode_enabled()


def client_is_mock(client) -> bool:
    model = getattr(client, "model", "") or ""
    fingerprint = getattr(client, "endpoint_fingerprint", "") or ""
    return endpoint_is_mock(model) or endpoint_is_mock(fingerprint)
