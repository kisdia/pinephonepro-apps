"""Configuration and account presets for PineMail."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


def get_config_dir() -> Path:
    """Return the PineMail configuration directory (overridable for tests)."""
    override = os.environ.get("PINEMAIL_CONFIG_DIR")
    if override:
        return Path(override)
    return Path.home() / ".config" / "pinemail"


def get_data_dir() -> Path:
    """Return the PineMail data directory (overridable for tests)."""
    override = os.environ.get("PINEMAIL_DATA_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "pinemail"


PROVIDER_PRESETS: Dict[str, Dict[str, object]] = {
    "Custom IMAP / SMTP": {
        "imap_host": "",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "",
        "smtp_port": 587,
        "smtp_security": "starttls",
    },
    "Gmail (App Password)": {
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 465,
        "smtp_security": "ssl",
    },
    "Fastmail": {
        "imap_host": "imap.fastmail.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.fastmail.com",
        "smtp_port": 465,
        "smtp_security": "ssl",
    },
    "Outlook / Office 365": {
        "imap_host": "outlook.office365.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.office365.com",
        "smtp_port": 587,
        "smtp_security": "starttls",
    },
    "iCloud Mail": {
        "imap_host": "imap.mail.me.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.mail.me.com",
        "smtp_port": 587,
        "smtp_security": "starttls",
    },
    "Proton Bridge (Local)": {
        "imap_host": "127.0.0.1",
        "imap_port": 1143,
        "imap_security": "starttls",
        "smtp_host": "127.0.0.1",
        "smtp_port": 1025,
        "smtp_security": "starttls",
    },
}

PRESET_NAMES = list(PROVIDER_PRESETS.keys())


@dataclass
class MailAccount:
    """Single IMAP/SMTP email account."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    email: str = ""
    username: str = ""
    password: str = ""
    imap_host: str = ""
    imap_port: int = 993
    imap_security: str = "ssl"  # "ssl" | "starttls"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: str = "starttls"  # "ssl" | "starttls"
    preset: str = "Custom IMAP / SMTP"

    @classmethod
    def from_dict(cls, raw: Dict[str, object]) -> "MailAccount":
        return cls(
            id=str(raw.get("id") or uuid.uuid4().hex[:12]),
            name=str(raw.get("name") or ""),
            email=str(raw.get("email") or ""),
            username=str(raw.get("username") or raw.get("email") or ""),
            password=str(raw.get("password") or ""),
            imap_host=str(raw.get("imap_host") or ""),
            imap_port=int(raw.get("imap_port") or 993),
            imap_security=str(raw.get("imap_security") or "ssl"),
            smtp_host=str(raw.get("smtp_host") or ""),
            smtp_port=int(raw.get("smtp_port") or 587),
            smtp_security=str(raw.get("smtp_security") or "starttls"),
            preset=str(raw.get("preset") or "Custom IMAP / SMTP"),
        )


def _accounts_file() -> Path:
    return get_config_dir() / "accounts.json"


def load_accounts() -> tuple[List[MailAccount], Optional[str]]:
    """Load saved accounts and the active account ID."""
    path = _accounts_file()
    if not path.exists():
        return [], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], None

    accounts = [
        MailAccount.from_dict(item)
        for item in data.get("accounts", [])
        if isinstance(item, dict)
    ]
    active_id = data.get("active_account_id")
    if active_id and any(a.id == active_id for a in accounts):
        return accounts, str(active_id)
    return accounts, (accounts[0].id if accounts else None)


def save_accounts(accounts: List[MailAccount], active_account_id: Optional[str]) -> None:
    """Persist email accounts with mode 0600 permissions."""
    cfg_dir = get_config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)

    payload = {
        "active_account_id": active_account_id,
        "accounts": [asdict(a) for a in accounts],
    }
    path = _accounts_file()
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    tmp_path.replace(path)
