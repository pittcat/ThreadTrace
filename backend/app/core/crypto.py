"""密钥加密与泄露清洗（WP-08）。

- UI 通道密钥 Fernet 加密入库，master key 在 ~/.threadtrace/master.key（0600）。
- scrub() 用于所有日志/响应/诊断输出前的密钥清洗（CT-03/AR-07）。
"""
import os
import re
from pathlib import Path

from cryptography.fernet import Fernet

MASTER_KEY_PATH = Path.home() / ".threadtrace" / "master.key"


def load_or_create_master_key() -> bytes:
    MASTER_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    if MASTER_KEY_PATH.exists():
        return MASTER_KEY_PATH.read_bytes().strip()
    key = Fernet.generate_key()
    fd = os.open(MASTER_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def encrypt(plaintext: str) -> str:
    return Fernet(load_or_create_master_key()).encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    return Fernet(load_or_create_master_key()).decrypt(token.encode()).decode()


KEY_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_-]+"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),  # JWT 形态
]


def scrub(text: str, extra_secrets: list[str] | None = None) -> str:
    """清洗文本中的密钥形态与已知密钥值。所有外发内容必须过此函数。"""
    out = text
    for pattern in KEY_PATTERNS:
        out = pattern.sub("[REDACTED]", out)
    for secret in extra_secrets or []:
        if secret and len(secret) >= 8:
            out = out.replace(secret, "[REDACTED]")
    return out
