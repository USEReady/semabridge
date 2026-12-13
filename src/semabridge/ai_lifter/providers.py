"""LLM Provider Clients for the Guarded Neuro-Symbolic AI Lifter (Claude default)."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-5"
DEFAULT_OPENAI_MODEL = "gpt-4o"


def normalize_llm_endpoint_url(url: str, default_url: str = "") -> str:
    """Validate and normalize an AI provider endpoint URL, prefixing https:// if scheme is missing."""
    raw = str(url or "").strip()
    if not raw:
        return default_url
    candidate = raw
    if "://" not in candidate:
        host_part = candidate.split("/", 1)[0]
        if "." in host_part or ":" in host_part or host_part.lower() == "localhost":
            candidate = f"https://{candidate}"
        else:
            raise ValueError(
                f"Invalid AI provider endpoint URL '{raw}': must include http:// or https:// and a valid host."
            )
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(
            f"Invalid AI provider endpoint URL '{raw}': must use http:// or https:// with a valid host."
        )
    return candidate


def _read_dotenv_vars() -> Dict[str, str]:
    """Read workspace .env read-only without mutating os.environ."""
    out: Dict[str, str] = {}
    env_path = Path.cwd() / ".env"
    if not env_path.is_file():
        return out
    try:
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k:
                out[k] = v
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Could not read %s: %s", env_path, exc)
        return {}
    return out


@dataclass(frozen=True)
class AnthropicClaudeClient:
    api_key: str
    model_name: str = DEFAULT_CLAUDE_MODEL
    endpoint_url: str = "https://api.anthropic.com/v1/messages"

    @property
    def provider_name(self) -> str:
        return f"Anthropic Claude ({self.model_name})"

    def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        url = normalize_llm_endpoint_url(self.endpoint_url, "https://api.anthropic.com/v1/messages")
        model = self.model_name or DEFAULT_CLAUDE_MODEL
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload: Dict[str, Any] = {
            "model": model,
            "max_tokens": 4096,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        # Newer Claude models (5.x / reasoning-enabled) reject `temperature`; only send for legacy 3.x/4.0 models.
        if not any(tag in model.lower() for tag in ("-5-", "-5.", "-4-5", "-4-6", "-4.5", "-4.6")):
            payload["temperature"] = 0.0
        resp = httpx.post(url, headers=headers, json=payload, timeout=90.0)
        if resp.status_code == 400 and "temperature" in resp.text and "temperature" in payload:
            payload.pop("temperature", None)
            resp = httpx.post(url, headers=headers, json=payload, timeout=90.0)
        if resp.status_code >= 400:
            raise RuntimeError(f"Claude API error ({resp.status_code}): {resp.text[:300]}")
        body = resp.json()
        blocks = body.get("content") or []
        texts = [str(b.get("text") or "") for b in blocks if b.get("type") == "text"]
        return "\n".join(texts).strip()


@dataclass(frozen=True)
class OpenAICompatClient:
    api_key: str
    model_name: str = DEFAULT_OPENAI_MODEL
    endpoint_url: str = "https://api.openai.com/v1/chat/completions"

    @property
    def provider_name(self) -> str:
        return f"OpenAI ({self.model_name})"

    def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        url = normalize_llm_endpoint_url(self.endpoint_url, "https://api.openai.com/v1/chat/completions").rstrip("/")
        if not url.endswith("/chat/completions"):
            url = f"{url}/chat/completions"
        model = self.model_name or DEFAULT_OPENAI_MODEL
        body: Dict[str, Any] = {
            "model": model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if not model.lower().startswith(("gpt-5", "o1", "o3", "o4")):
            body["temperature"] = 0.0
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        resp = httpx.post(url, headers=headers, json=body, timeout=45.0)
        if resp.status_code == 400 and "temperature" in resp.text and "temperature" in body:
            body.pop("temperature", None)
            resp = httpx.post(url, headers=headers, json=body, timeout=45.0)
        if resp.status_code >= 400:
            raise RuntimeError(f"OpenAI API error ({resp.status_code}): {resp.text[:300]}")
        choices = resp.json().get("choices") or []
        return str(((choices[0].get("message") or {}).get("content")) or "").strip() if choices else ""


def build_llm_client(provider_cfg: Optional[Mapping[str, Any]] = None) -> Optional[Any]:
    """Resolve active HostLLMClient from saved Settings Vault or read-only env (Claude default)."""
    if provider_cfg:
        kind = str(provider_cfg.get("provider_kind") or "anthropic").strip().lower()
        api_key = str(provider_cfg.get("api_key") or "").strip()
        model = str(provider_cfg.get("model_name") or "").strip()
        endpoint = str(provider_cfg.get("endpoint_url") or "").strip()
        if api_key:
            if kind in {"anthropic", "claude"}:
                return AnthropicClaudeClient(
                    api_key=api_key,
                    model_name=model or DEFAULT_CLAUDE_MODEL,
                    endpoint_url=normalize_llm_endpoint_url(endpoint, "https://api.anthropic.com/v1/messages"),
                )
            if kind in {"openai", "azure_openai"}:
                return OpenAICompatClient(
                    api_key=api_key,
                    model_name=model or DEFAULT_OPENAI_MODEL,
                    endpoint_url=normalize_llm_endpoint_url(endpoint, "https://api.openai.com/v1/chat/completions"),
                )

    dotenv = _read_dotenv_vars()
    claude_key = (
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("CLAUDE_API_KEY")
        or dotenv.get("ANTHROPIC_API_KEY")
        or dotenv.get("CLAUDE_API_KEY")
        or ""
    ).strip()
    if claude_key:
        model = (
            os.environ.get("ANTHROPIC_MODEL")
            or dotenv.get("ANTHROPIC_MODEL")
            or DEFAULT_CLAUDE_MODEL
        ).strip()
        return AnthropicClaudeClient(api_key=claude_key, model_name=model)

    openai_key = (os.environ.get("OPENAI_API_KEY") or dotenv.get("OPENAI_API_KEY") or "").strip()
    if openai_key:
        model = (os.environ.get("OPENAI_MODEL") or dotenv.get("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL).strip()
        return OpenAICompatClient(api_key=openai_key, model_name=model)

    return None

