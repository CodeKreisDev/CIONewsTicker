"""Application configuration, sourced exclusively from environment variables (AD-8).

Secrets must never be hardcoded. Missing or blank required values fail fast with
a clear exception instead of silently falling back to defaults.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


class MissingConfigError(RuntimeError):
    """Raised when a required environment variable is not set or is blank."""

    def __init__(self, env_var_name: str) -> None:
        super().__init__(
            f"Required environment variable '{env_var_name}' is not set."
        )
        self.env_var_name = env_var_name


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value or not value.strip():
        raise MissingConfigError(name)
    return value


def optional_env(name: str) -> str:
    """Return the stripped value; a blank variable counts as not set."""
    return os.environ.get(name, "").strip()


def _optional_https_url(name: str) -> str:
    url = optional_env(name).rstrip("/")
    if url and not url.startswith("https://"):
        raise ValueError(f"{name} must start with https://.")
    return url


@dataclass(frozen=True)
class AppConfig:
    """Immutable application configuration loaded from environment variables.

    `repr=False` on every field keeps secrets out of the default `__repr__`
    (and therefore out of logs, prints, and tracebacks) — see AD-8.
    """

    telegram_bot_token: str = field(repr=False)
    telegram_chat_id: str = field(repr=False)
    llm_api_key: str = field(repr=False)
    llm_provider: str = "openai"
    # Addresses of the external monitor; anyone who knows them can fake a sign of life.
    alarm_url_briefing: str = field(default="", repr=False)
    alarm_url_bot: str = field(default="", repr=False)
    # Repository whose components are compared with the news; empty turns the scan off.
    scan_repo_url: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> "AppConfig":
        """Load the configuration from environment variables.

        Raises:
            MissingConfigError: if a required environment variable is missing
                or blank.
        """
        chat_id = _require_env("TELEGRAM_CHAT_ID").strip()
        if not chat_id.isascii() or not chat_id.isdigit() or int(chat_id) <= 0:
            raise ValueError("TELEGRAM_CHAT_ID must be a positive numeric private chat ID.")
        provider = optional_env("LLM_PROVIDER").lower()
        if not provider:
            provider = "anthropic" if optional_env("ANTHROPIC_API_KEY") else "openai"
        if provider not in ("anthropic", "openai"):
            raise ValueError("LLM_PROVIDER must be 'anthropic' or 'openai'.")
        return cls(
            telegram_bot_token=_require_env("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=chat_id,
            llm_api_key=_require_env("ANTHROPIC_API_KEY" if provider == "anthropic" else "LLM_API_KEY"),
            llm_provider=provider,
            alarm_url_briefing=_optional_https_url("HEALTHCHECK_BRIEFING_URL"),
            alarm_url_bot=_optional_https_url("HEALTHCHECK_BOT_URL"),
            scan_repo_url=_optional_https_url("SCAN_REPO_URL"),
        )
