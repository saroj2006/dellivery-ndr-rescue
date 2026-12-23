"""Application settings and per-brand configuration (G2)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Settings:
    tms_base_url: str = field(
        default_factory=lambda: os.getenv(
            "TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"
        ).rstrip("/")
    )
    tms_api_key: str = field(default_factory=lambda: os.getenv("TMS_API_KEY", ""))
    tms_rate_limit_per_min: int = field(
        default_factory=lambda: int(os.getenv("TMS_RATE_LIMIT_PER_MIN", "28"))
    )
    tms_max_retries: int = field(
        default_factory=lambda: int(os.getenv("TMS_MAX_RETRIES", "5"))
    )
    tms_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("TMS_TIMEOUT_SECONDS", "12.0"))
    )
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./app.db")
    )
    enable_eval_hooks: bool = field(
        default_factory=lambda: os.getenv("ENABLE_EVAL_HOOKS", "false").lower()
        in {"1", "true", "yes"}
    )
    llm_api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", ""))
    llm_base_url: str = field(
        default_factory=lambda: os.getenv(
            "LLM_BASE_URL", "https://api.openai.com/v1"
        ).rstrip("/")
    )
    llm_model: str = field(
        default_factory=lambda: os.getenv("LLM_MODEL", "gpt-4o-mini")
    )
    llm_input_cost_per_1k_inr: float = field(
        default_factory=lambda: float(os.getenv("LLM_INPUT_COST_PER_1K_INR", "0.013"))
    )
    llm_output_cost_per_1k_inr: float = field(
        default_factory=lambda: float(os.getenv("LLM_OUTPUT_COST_PER_1K_INR", "0.052"))
    )
    whatsapp_msg_cost_inr: float = field(
        default_factory=lambda: float(os.getenv("WHATSAPP_MSG_COST_INR", "0.35"))
    )
    ops_support_phone: str = field(
        default_factory=lambda: os.getenv("OPS_SUPPORT_PHONE", "1800-102-3355")
    )

    @property
    def sqlite_path(self) -> str:
        url = self.database_url
        if url.startswith("sqlite:///"):
            return url[len("sqlite:///") :]
        if url.startswith("sqlite://"):
            return url[len("sqlite://") :]
        return url


@dataclass(frozen=True)
class BrandConfig:
    brand: str
    tone: str  # friendly | concise | formal | warm
    allowed_actions: List[str]
    languages: List[str]
    allow_prepaid_switch: bool = True
    max_reminders: int = 1
    escalate_after_attempt: int = 3
    ops_note: str = ""


DEFAULT_ALLOWED_ACTIONS = ["reattempt", "address_update", "prepaid", "rto"]
DEFAULT_LANGUAGES = ["en", "hinglish", "hi", "ta"]

DEFAULT_BRAND_CONFIGS: Dict[str, BrandConfig] = {
    "Bewakoof": BrandConfig(
        brand="Bewakoof",
        tone="friendly",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
        ops_note="Youth-friendly tone; avoid robotic phrasing.",
    ),
    "boAt": BrandConfig(
        brand="boAt",
        tone="concise",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
        ops_note="Electronics shipment; emphasize slot confirmation.",
    ),
    "Mamaearth": BrandConfig(
        brand="Mamaearth",
        tone="warm",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
        ops_note="Personal care; polite and reassuring.",
    ),
    "Plum": BrandConfig(
        brand="Plum",
        tone="warm",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
        ops_note="Skincare; crisp confirmation before dispatch.",
    ),
    "Snitch": BrandConfig(
        brand="Snitch",
        tone="concise",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
        ops_note="Fast fashion; offer prepaid switch clearly for COD issues.",
    ),
    "Wakefit": BrandConfig(
        brand="Wakefit",
        tone="formal",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
        ops_note="Home & sleep; accurate landmark and slot crucial.",
    ),
    "Sugar Cosmetics": BrandConfig(
        brand="Sugar Cosmetics",
        tone="friendly",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
    ),
    "Lenskart Lite": BrandConfig(
        brand="Lenskart Lite",
        tone="formal",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
    ),
    "Bombay Shaving Co": BrandConfig(
        brand="Bombay Shaving Co",
        tone="concise",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
    ),
    "The Souled Store": BrandConfig(
        brand="The Souled Store",
        tone="friendly",
        allowed_actions=DEFAULT_ALLOWED_ACTIONS,
        languages=DEFAULT_LANGUAGES,
    ),
}


def get_brand_config(brand: str | None) -> BrandConfig:
    if brand and brand in DEFAULT_BRAND_CONFIGS:
        return DEFAULT_BRAND_CONFIGS[brand]
    return BrandConfig(
        brand=brand or "Dellivery Partner",
        tone="friendly",
        allowed_actions=list(DEFAULT_ALLOWED_ACTIONS),
        languages=list(DEFAULT_LANGUAGES),
    )


def get_settings() -> Settings:
    return Settings()
