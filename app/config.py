from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    owner_token: str
    db_path: Path
    tenant_id: str
    mfa_encryption_key: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_sender: str = ""
    smtp_starttls: bool = True
    public_base_url: str = "http://127.0.0.1:8000"


def get_settings() -> Settings:
    token = os.environ.get("AUTO_AI_OWNER_TOKEN", "")
    db_path = Path(os.environ.get("AUTO_AI_DB_PATH", "./data/auto_ai.sqlite3")).expanduser()
    tenant_id = os.environ.get("AUTO_AI_TENANT_ID", "local-owner")
    return Settings(owner_token=token, db_path=db_path, tenant_id=tenant_id,
                    mfa_encryption_key=os.environ.get("AUTO_AI_MFA_ENCRYPTION_KEY", ""),
                    smtp_host=os.environ.get("AUTO_AI_SMTP_HOST", ""),
                    smtp_port=int(os.environ.get("AUTO_AI_SMTP_PORT", "587")),
                    smtp_username=os.environ.get("AUTO_AI_SMTP_USERNAME", ""),
                    smtp_password=os.environ.get("AUTO_AI_SMTP_PASSWORD", ""),
                    smtp_sender=os.environ.get("AUTO_AI_SMTP_SENDER", ""),
                    smtp_starttls=os.environ.get("AUTO_AI_SMTP_STARTTLS", "true").casefold() == "true",
                    public_base_url=os.environ.get("AUTO_AI_PUBLIC_BASE_URL", "http://127.0.0.1:8000").rstrip("/"))
