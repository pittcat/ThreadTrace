"""模型配置解析（WP-08，照搬 market_signal_hub 模式）。

优先级: UI 加密入库 > .env 环境变量 > 未配置（§2.6 双通道）。
YAML 只声明环境变量名，密钥永不进配置文件。
"""
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from sqlalchemy.orm import Session

from app.core.crypto import decrypt

PROJECT_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(PROJECT_ROOT / ".env")

CONFIG_PATH = PROJECT_ROOT / "backend" / "config" / "model.yaml"


def load_model_yaml() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    return yaml.safe_load(CONFIG_PATH.read_text()) or {}


def resolve_credentials(db: Session | None) -> dict:
    """返回 {api_key, base_url, model, source}。source ∈ ui|env|none。"""
    if db is not None:
        from app.db.models import ModelCredential
        row = db.query(ModelCredential).order_by(ModelCredential.id.desc()).first()
        if row and row.encrypted_key:
            return {
                "api_key": decrypt(row.encrypted_key),
                "base_url": row.base_url,
                "model": row.model_name,
                "source": "ui",
            }
    cfg = load_model_yaml()
    api_key = os.environ.get(cfg.get("api_key_env", "TT_MODEL_API_KEY"), "")
    if api_key:
        return {
            "api_key": api_key,
            "base_url": os.environ.get(cfg.get("base_url_env", "TT_MODEL_BASE_URL"),
                                       cfg.get("default_base_url", "")),
            "model": os.environ.get(cfg.get("name_env", "TT_MODEL_NAME"),
                                    cfg.get("default_model", "")),
            "source": "env",
        }
    return {"api_key": "", "base_url": "", "model": "", "source": "none"}
