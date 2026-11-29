"""Model Initialization File

Configures the language models the agentic MCP may ask. None is needed:
onboarding, sessions, tools, the contract and approvals run without any model.
A model only reads a loosely worded request and drafts at onboarding, and what
it answers is a proposal, checked before it is used.

Default: local Ollama, qwen2.5:3b-instruct (no API key, nothing leaves this machine).

═══════════════════════════════════════════════════════════════════════════
  Providers (no extra package for any of them: they are asked over HTTP)
═══════════════════════════════════════════════════════════════════════════

  Provider              Class          Key
  --------------------  -------------  ------------------------------------
  Ollama (default)      Ollama         none
  OpenAI / compatible   OpenAI         $OPENAI_API_KEY, when the server needs one
                        (vLLM, LM Studio, llama.cpp server, LiteLLM, Ollama's /v1)
  Anthropic             Anthropic      $ANTHROPIC_API_KEY

  A hosted API receives the request's text; the default stays local.

To swap providers:
  1. Comment out the ACTIVE model lines below.
  2. Uncomment the section for the provider you want.
  3. Put its key in the environment, under the setting the section names.

Two models:
  model          reads a loosely worded request: which verb, which controller (agent.py).
                 Small on purpose: it answers in about a second on a CPU.
  draft_model    drafts a request body from a controller's schema (advisor.py);
                 a larger model may be named for it.

Environment override, without editing this file:
  AGENTIC_MCP_MODEL_API       ollama, openai or anthropic
  AGENTIC_MCP_MODEL_URL       where it is served; each API has a usual address
  AGENTIC_MCP_MODEL           the model's name
  AGENTIC_MCP_DRAFT_MODEL     the draft model's name (else the model's)
  AGENTIC_MCP_MODEL_KEY_ENV   the NAME of the setting that holds the API key
  AGENTIC_MCP_MODEL_GPU=0     keep an Ollama model on the CPU

Only the modules that ask a model import this file, and only when they ask.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, Optional

import requests


class ChatModel:
    """One model on one API: asked one question, answering one JSON object."""

    api = ""
    usual_url = ""
    usual_key_env = ""

    def __init__(self, name: str, url: str = "", key_env: Optional[str] = None,
                 max_tokens: Optional[int] = None, timeout: float = 60.0):
        self.name = str(name or "")
        self._url = url
        self.key_env = self.usual_key_env if key_env is None else key_env
        self.max_tokens = max_tokens
        self.timeout = timeout

    @property
    def url(self) -> str:
        return (self._url or self.usual_url).rstrip("/")

    def info(self) -> Dict[str, Any]:
        out = {"api": self.api, "name": self.name or "(none set: AGENTIC_MCP_MODEL)", "at": self.url}
        if self.key_env:
            # Whether the key is there, never the key.
            out["key"] = f"${self.key_env} " + ("set" if os.getenv(self.key_env) else "NOT set")
        return out

    def chat_json(self, prompt: str, timeout: Optional[float] = None, max_tokens: Optional[int] = None) -> Any:
        """One question, one JSON answer. Raises when no model answers or the answer
        is not JSON; callers treat that as "not understood", never as a decision."""
        if not self.name:
            raise RuntimeError("no model is set (AGENTIC_MCP_MODEL)")
        return parse(self._ask(prompt, self.timeout if timeout is None else timeout,
                               self.max_tokens if max_tokens is None else max_tokens))

    def _ask(self, prompt: str, timeout: float, max_tokens: Optional[int]) -> str:
        raise NotImplementedError

    def _key(self) -> str:
        return os.getenv(self.key_env, "") if self.key_env else ""


class Ollama(ChatModel):
    api = "ollama"
    usual_url = "http://localhost:11434"

    def __init__(self, name: str, url: str = "", num_ctx: int = 2048, gpu: bool = True,
                 keep_alive: str = "30m", **kw):
        super().__init__(name, url, key_env="", **kw)
        self.num_ctx, self.gpu, self.keep_alive = num_ctx, gpu, keep_alive

    @property
    def url(self) -> str:
        return (self._url or os.getenv("OLLAMA_HOST") or self.usual_url).rstrip("/")

    def info(self) -> Dict[str, Any]:
        return {**super().info(), "on": "gpu when there is one" if self.gpu else "cpu"}

    def _ask(self, prompt, timeout, max_tokens):
        options = {"temperature": 0, "num_ctx": self.num_ctx, **({"num_predict": max_tokens} if max_tokens else {}),
                   **({} if self.gpu else {"num_gpu": 0})}
        got = requests.post(f"{self.url}/api/chat", timeout=timeout, json={
            "model": self.name, "stream": False, "format": "json", "keep_alive": self.keep_alive,
            "options": options, "messages": [{"role": "user", "content": prompt}]})
        got.raise_for_status()
        return got.json()["message"]["content"]


class OpenAI(ChatModel):
    """OpenAI, or any server with its chat-completions API."""
    api = "openai"
    usual_url = "https://api.openai.com/v1"
    usual_key_env = "OPENAI_API_KEY"

    def _ask(self, prompt, timeout, max_tokens):
        key = self._key()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        body = {"model": self.name, "messages": [{"role": "user", "content": prompt}], "temperature": 0,
                "response_format": {"type": "json_object"}, **({"max_tokens": max_tokens} if max_tokens else {})}
        got = requests.post(f"{self.url}/chat/completions", headers=headers, json=body, timeout=timeout)
        if got.status_code == 400:            # a server without JSON mode: ask again in plain text
            body.pop("response_format")
            got = requests.post(f"{self.url}/chat/completions", headers=headers, json=body, timeout=timeout)
        got.raise_for_status()
        return got.json()["choices"][0]["message"]["content"]


class Anthropic(ChatModel):
    api = "anthropic"
    usual_url = "https://api.anthropic.com"
    usual_key_env = "ANTHROPIC_API_KEY"
    version = "2023-06-01"

    def _ask(self, prompt, timeout, max_tokens):
        key = self._key()
        if not key:
            raise RuntimeError(f"${self.key_env} is not set")
        got = requests.post(f"{self.url}/v1/messages", timeout=timeout, json={
            "model": self.name, "max_tokens": max(max_tokens or 0, 1024), "temperature": 0,
            "system": "Answer with one JSON object and nothing else.",
            "messages": [{"role": "user", "content": prompt}]},
            headers={"x-api-key": key, "anthropic-version": self.version})
        got.raise_for_status()
        return "".join(b.get("text", "") for b in got.json()["content"] if b.get("type") == "text")


# ═══ ACTIVE: local Ollama ════════════════════════════════════════════════════
# No key, no quota. Ollama must be running with the model pulled:
#   ollama pull qwen2.5:3b-instruct-q4_K_M      (1.9 GB)
# Another host: url="http://host:11434" (or OLLAMA_HOST).
# The reading model answers a choice in a few tokens; the draft model needs room to read a schema.
model = Ollama("qwen2.5:3b-instruct-q4_K_M", num_ctx=2048, max_tokens=40, timeout=60)
draft_model = Ollama("qwen2.5:3b-instruct-q4_K_M", num_ctx=8192, timeout=240)

# ═══ Other local Ollama models ═══════════════════════════════════════════════
# Pull first, e.g.:  ollama pull qwen2.5:7b
#
# draft_model = Ollama("qwen2.5:7b", num_ctx=8192, timeout=240)
# draft_model = Ollama("qwen3:30b-a3b-instruct-2507-q4_K_M", url="http://gpu-box:11434", num_ctx=8192, timeout=240)

# ═══ OpenAI-compatible servers (vLLM, LM Studio, a gateway, Ollama's /v1) ═════
# A key only if the server asks for one, in $OPENAI_API_KEY.
#
# model = OpenAI("<model name>", url="http://host:8000/v1", max_tokens=40, timeout=60)
# draft_model = OpenAI("<model name>", url="http://host:8000/v1", timeout=240)

# ═══ OpenAI ══════════════════════════════════════════════════════════════════
# Requires OPENAI_API_KEY in the environment
#
# model = OpenAI("gpt-5.5-mini", max_tokens=40, timeout=60)
# draft_model = OpenAI("gpt-5.5", timeout=240)

# ═══ Anthropic ═══════════════════════════════════════════════════════════════
# Requires ANTHROPIC_API_KEY in the environment
#
# model = Anthropic("claude-haiku-5-5", max_tokens=40, timeout=60)
# draft_model = Anthropic("claude-sonnet-5-5", timeout=240)


# ═════════════════════════════════════════════════════════════════════════════
# Below: how the rest of the agentic MCP reads these. No need to edit.
# ═════════════════════════════════════════════════════════════════════════════

APIS = {"ollama": Ollama, "openai": OpenAI, "anthropic": Anthropic}
ROLES = ("model", "draft_model")


def get(role: str = "model") -> ChatModel:
    """The model for a role: from the environment when it names one, else this file's line."""
    if role not in ROLES:
        raise ValueError(f"a model role is one of {ROLES}, not {role!r}")
    line: ChatModel = globals()[role]
    api = (os.getenv("AGENTIC_MCP_MODEL_API") or "").strip().lower()
    name = os.getenv("AGENTIC_MCP_MODEL", "")
    if role == "draft_model":
        # CONNECTOR_MODEL and CENTRAL_MODEL: the names this setting had before the agentic MCP stood alone.
        name = (os.getenv("AGENTIC_MCP_DRAFT_MODEL") or os.getenv("CONNECTOR_MODEL")
                or os.getenv("CENTRAL_MODEL") or name)
    url, key_env = os.getenv("AGENTIC_MCP_MODEL_URL", ""), os.getenv("AGENTIC_MCP_MODEL_KEY_ENV")
    cpu = os.getenv("AGENTIC_MCP_MODEL_GPU", "").strip() == "0"
    if not (api or name or url or key_env or cpu):
        return line
    api = api or line.api
    if api not in APIS:
        raise ValueError(f"AGENTIC_MCP_MODEL_API={api!r}: use {', '.join(APIS)}")
    # A name is not carried over to another API: a paid API is never asked for a guessed model.
    name = name or (line.name if api == line.api else "")
    kw: Dict[str, Any] = {"url": url or (line._url if api == line.api else ""),
                          "max_tokens": line.max_tokens, "timeout": line.timeout}
    if api == "ollama":
        return Ollama(name, num_ctx=getattr(line, "num_ctx", 2048),
                      gpu=getattr(line, "gpu", True) and not cpu, **kw)
    return APIS[api](name, key_env=key_env, **kw)


def describe() -> Dict[str, Dict[str, Any]]:
    """Which model each role runs on, and where."""
    return {role: get(role).info() for role in ROLES}


def parse(text: str) -> Any:
    """JSON out of what a model said: without code fences, with a bare $placeholder
    quoted (the commonest slip), and the first {...} when there is prose around it."""
    text = re.sub(r"^```(?:json)?|```$", "", str(text).strip(), flags=re.M).strip()
    text = re.sub(r":\s*(\$\w+)", r': "\1"', text)
    try:
        return json.loads(text)
    except ValueError:
        found = re.search(r"\{.*\}", text, re.S)
        if not found:
            raise
        return json.loads(found.group(0))
