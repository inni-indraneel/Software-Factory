"""Model access: one OpenAI-compatible client for any open-weight endpoint, plus a stub for dry runs."""

from __future__ import annotations

import json
import os
import re
import time

import httpx


class LLMError(RuntimeError):
    pass


def parse_json(text):
    """Return the first JSON object in a model reply. Tolerates code fences and surrounding prose."""
    if not text:
        raise ValueError("empty reply")
    # Reasoning models wrap their thinking in <think> blocks; braces inside them would confuse extraction.
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    if not text.strip():
        raise ValueError("empty reply after removing reasoning")
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    if start == -1:
        raise ValueError("no JSON object in reply")
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(cleaned)):
        ch = cleaned[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(cleaned[start : i + 1])
    raise ValueError("unterminated JSON object in reply")


def _estimate_tokens(text):
    return max(1, len(text or "") // 4)


class ModelClient:
    """Talks to POST {base_url}/chat/completions. Works with Ollama, vLLM, LM Studio and hosted open-model APIs."""

    def __init__(self, role, spec):
        self.role = role
        self.model = spec["model"]
        self.base_url = spec["base_url"].rstrip("/")
        key_env = spec.get("api_key_env") or ""
        self.api_key = os.environ.get(key_env, "") if key_env else ""
        self.price = float(spec.get("price_per_1k") or 0)
        self.timeout = float(spec.get("timeout_seconds") or 300)

    def chat(self, messages, purpose="chat"):
        payload = {"model": self.model, "messages": messages, "temperature": 0.1, "stream": False}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        started = time.monotonic()
        data = None
        last_error = None
        for attempt in range(3):
            try:
                resp = httpx.post(
                    f"{self.base_url}/chat/completions", json=payload, headers=headers, timeout=self.timeout
                )
                resp.raise_for_status()
                data = resp.json()
                break
            except httpx.HTTPStatusError as exc:
                last_error = exc
                if 400 <= exc.response.status_code < 500:
                    break  # a client error will not fix itself on retry
                time.sleep(1.5 * (attempt + 1))
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                time.sleep(1.5 * (attempt + 1))
        if data is None:
            raise LLMError(f"{self.role} model '{self.model}' at {self.base_url} failed: {last_error}")
        latency_ms = int((time.monotonic() - started) * 1000)
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected response shape from {self.base_url}: {exc}") from exc
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or _estimate_tokens(" ".join(m.get("content", "") for m in messages)))
        completion_tokens = int(usage.get("completion_tokens") or _estimate_tokens(text))
        info = {
            "role": self.role,
            "model": self.model,
            "purpose": purpose,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "latency_ms": latency_ms,
            "cost": round((prompt_tokens + completion_tokens) / 1000 * self.price, 6),
        }
        return text, info

    def ping(self):
        text, info = self.chat([{"role": "user", "content": "Reply with the single word: pong"}], purpose="ping")
        return {"ok": True, "reply": text[:200], **info}


class StubClient:
    """Deterministic stand-in for dry runs. Makes no network calls."""

    def __init__(self, role):
        self.role = role
        self.model = "dry-run-stub"
        self.price = 0.0

    def chat(self, messages, purpose="chat"):
        text = self._reply(purpose)
        prompt_tokens = _estimate_tokens(" ".join(m.get("content", "") for m in messages))
        info = {
            "role": self.role,
            "model": self.model,
            "purpose": purpose,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": _estimate_tokens(text),
            "latency_ms": 0,
            "cost": 0.0,
        }
        return text, info

    def ping(self):
        return {"ok": True, "reply": "pong", "model": self.model, "latency_ms": 0, "cost": 0.0}

    def _reply(self, purpose):
        if purpose.startswith("planner.spec"):
            return json.dumps({"spec": "Dry-run spec: implement the requested feature.",
                               "assumptions": ["dry run: stub model produced the spec"]})
        if purpose.startswith("planner.plan"):
            return json.dumps({"tasks": [{"id": "T1", "title": "Dry-run task",
                                          "description": "No-op task produced by the stub planner."}]})
        if purpose.startswith("reviewer"):
            return json.dumps({"verdict": "approve", "reasons": []})
        if purpose == "ping":
            return "pong"
        return json.dumps({"actions": [], "done": True, "summary": "dry run: no changes made"})


class ModelRouter:
    """Maps a role ('coder' or 'reviewer') to a client. Stub clients are used when dry_run is set."""

    def __init__(self, cfg, dry_run=False):
        self.cfg = cfg
        self.dry_run = dry_run
        self._clients = {}

    def get(self, role):
        if role not in self._clients:
            if self.dry_run:
                self._clients[role] = StubClient(role)
            else:
                self._clients[role] = ModelClient(role, self.cfg["models"][role])
        return self._clients[role]
