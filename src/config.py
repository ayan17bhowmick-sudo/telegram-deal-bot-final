from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator


class FeedSource(BaseModel):
    name: str
    url: str
    type: Literal["rss", "cheapshark", "json", "cuelinks_offers"] = "rss"
    enabled: bool = True


class BotConfig(BaseModel):
    channel_title: str = "Daily Deals Alert"
    min_discount_percent: int = 0
    max_posts_per_run: int = 5
    local_interval_minutes: int = 30
    state_path: str = "state/posted_deals.json"
    max_state_items: int = 2000
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=lambda: ["expired", "discussion"])
    footer: str = "<i>Multi-use brand codes; min. cart, T&amp;C &amp; expiry apply. Contains affiliate links.</i>"
    button_text: str = "Grab Deal Now"
    include_images: bool = True
    # Bundle 1: conversion & growth
    share_button_enabled: bool = True
    share_button_text: str = "📤 Share Deal"
    include_hashtags: bool = True
    # Bundle 2: retention & dedupe (IST / Asia/Kolkata)
    quiet_hours_enabled: bool = True
    quiet_hours_start: str = "23:30"
    quiet_hours_end: str = "07:30"
    max_posts_per_day: int = 15
    fuzzy_dedupe_days: int = 7
    # Bundle 3: revenue guard & monitoring
    skip_unaffiliated: bool = True
    alert_after_failures: int = 3
    weekly_report_enabled: bool = True

    @field_validator(
        "footer",
        "button_text",
        "channel_title",
        "share_button_text",
        "quiet_hours_start",
        "quiet_hours_end",
        mode="before",
    )
    @classmethod
    def _none_to_empty_str(cls, v: object) -> object:
        return "" if v is None else v

    @field_validator("include_keywords", "exclude_keywords", mode="before")
    @classmethod
    def _none_to_empty_list(cls, v: object) -> object:
        return [] if v is None else v


class AppConfig(BaseModel):
    bot: BotConfig = Field(default_factory=BotConfig)
    feeds: list[FeedSource] = Field(default_factory=list)


class Settings(BaseModel):
    project_root: Path
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    admin_chat_id: str = ""

    affiliate_mode: Literal["none", "amazon_tag", "cuelinks", "template"] = "none"
    amazon_in_tag: str = ""
    cuelinks_api_key: str = ""
    affiliate_url_template: str = ""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str = "gemini-4-hydrogen"
    enable_gemini_polish: bool = False

    app: AppConfig = Field(default_factory=AppConfig)

    @property
    def state_file(self) -> Path:
        p = Path(self.app.bot.state_path)
        return p if p.is_absolute() else (self.project_root / p)


def _parse_bool(val: str | None, default: bool) -> bool:
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def load_settings(project_root: Path | None = None, env_file: Path | None = None) -> Settings:
    root = (project_root or Path.cwd()).resolve()
    load_dotenv(dotenv_path=env_file or (root / ".env"), override=True)

    cfg_path = root / "config.yaml"
    app_cfg = AppConfig()
    if cfg_path.exists():
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        app_cfg = AppConfig.model_validate(raw)

    mode = os.getenv("AFFILIATE_MODE", "none").strip().lower()
    if mode not in {"none", "amazon_tag", "cuelinks", "template"}:
        mode = "none"

    return Settings(
        project_root=root,
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        admin_chat_id=os.getenv("ADMIN_CHAT_ID", "").strip(),
        affiliate_mode=mode,  # type: ignore[arg-type]
        amazon_in_tag=os.getenv("AMAZON_IN_TAG", "").strip(),
        cuelinks_api_key=os.getenv("CUELINKS_API_KEY", "").strip(),
        affiliate_url_template=os.getenv("AFFILIATE_URL_TEMPLATE", "").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
        gemini_fallback_model=os.getenv("GEMINI_FALLBACK_MODEL", "gemini-4-hydrogen").strip(),
        enable_gemini_polish=_parse_bool(os.getenv("ENABLE_GEMINI_POLISH"), False),
        app=app_cfg,
    )


def save_env_values(env_path: Path, values: dict[str, str]) -> None:
    """Create or update `.env` cleanly while preserving comments/unknown keys."""
    existing_lines: list[str] = []
    if env_path.exists():
        existing_lines = env_path.read_text(encoding="utf-8").splitlines()

    remaining = dict(values)
    out_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            out_lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in remaining:
            out_lines.append(f"{key}={remaining.pop(key)}")
        else:
            out_lines.append(line)

    for key, val in remaining.items():
        out_lines.append(f"{key}={val}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


def save_app_config(config_path: Path, app_cfg: AppConfig) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(app_cfg.model_dump(), sort_keys=False, allow_unicode=True)
    config_path.write_text(text, encoding="utf-8")
