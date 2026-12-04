"""分析编排（WP-09 接线）：凭据解析 → LLM 客户端 → 分析流。

无密钥时直接标记 auth_config 失败（不浪费调用，UI 引导配置——原型 pending-card 路径）。
"""
import logging

from sqlalchemy.orm import Session

from app.analysis.flow import analyze_thread
from app.analysis.llm_client import LLMClient
from app.core.config import load_model_yaml, resolve_credentials
from app.db.models import Story, Thread

logger = logging.getLogger(__name__)


def make_client(db: Session) -> LLMClient | None:
    import os
    if os.environ.get("TT_MOCK_LLM") == "1":
        # 演示/离线模式：确定性 mock（产出标注【mock 派生】，attempt 指纹可区分）
        from app.analysis.mock import MockLLMClient
        return MockLLMClient()  # type: ignore[return-value]
    creds = resolve_credentials(db)
    if not creds["api_key"]:
        return None
    cfg = load_model_yaml()
    return LLMClient(
        api_key=creds["api_key"],
        base_url=creds["base_url"] or cfg.get("default_base_url", ""),
        model=creds["model"] or cfg.get("default_model", ""),
        max_tokens=cfg.get("max_tokens", 8192),
    )


def analyze_thread_by_id(db: Session, thread_id: int, client: LLMClient | None = None,
                         bypass_noise_gate: bool = False) -> Story:
    thread = db.get(Thread, thread_id)
    if thread is None:
        raise ValueError("thread not found")
    client = client or make_client(db)
    if client is None:
        story = db.query(Story).filter_by(thread_id=thread_id).first()
        if story is None:
            story = Story(thread_id=thread_id)
            db.add(story)
        story.status = "failed"
        story.fail_reason = "auth_config"  # UI 据此引导配置密钥
        thread.status = "failed"
        db.commit()
        return story
    story = analyze_thread(db, thread, client, bypass_noise_gate=bypass_noise_gate)
    db.commit()
    return story
