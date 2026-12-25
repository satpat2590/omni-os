"""An optional local decision model that picks one Soul Tree node from a short list.

Works with any OpenAI-compatible server on this machine (Ollama, llama.cpp, LM Studio)::

    ATMA_DECIDER_URL=http://127.0.0.1:11434/v1
    ATMA_DECIDER_MODEL=gemma4:e4b

Only a loopback address is accepted, so task text never leaves the machine.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Sequence
from urllib.parse import urlparse

from .backends import LOOPBACK_HOSTS
from .base import TreeNode

DEFAULT_TIMEOUT = 8.0
# After a failure, leave the server alone for a while: a stopped model must not slow every capture.
RETRY_AFTER = 60.0

PROMPT = (
    "You file a personal task under one topic. Pick the option that best describes what the person will "
    "actually do. Prefer the most specific option that clearly fits; pick a broader one if no specific one "
    "does. Answer 0 if it is a chore or errand, too vague, or no option fits. Reply with the number only."
)


class LocalDecider:
    def __init__(self, url: str, model: str, timeout: float = DEFAULT_TIMEOUT) -> None:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
            raise ValueError(f"ATMA_DECIDER_URL must be a loopback address, got {parsed.hostname!r}")
        if not model:
            raise ValueError("ATMA_DECIDER_MODEL is required with ATMA_DECIDER_URL")
        self.url = url.rstrip("/") + "/chat/completions"
        self.model = model
        self.timeout = timeout
        self._quiet_until = 0.0

    @classmethod
    def from_env(cls) -> "LocalDecider | None":
        url = os.environ.get("ATMA_DECIDER_URL", "").strip()
        if not url:
            return None
        try:
            timeout = float(os.environ.get("ATMA_DECIDER_TIMEOUT", "") or DEFAULT_TIMEOUT)
        except ValueError:
            timeout = DEFAULT_TIMEOUT
        return cls(url, os.environ.get("ATMA_DECIDER_MODEL", "").strip(), timeout)

    def choose(self, title: str, description: str, options: Sequence[TreeNode]) -> int | None:
        """The 1-based option, 0 for none of them, or None when the model gave no usable answer."""
        if not options or time.monotonic() < self._quiet_until:
            return None
        listed = "\n".join(f"{i}. {' > '.join((n.category.title(), *n.path))}: {n.description}"
                           for i, n in enumerate(options, 1))
        task = f"{title}. {description}" if description else title
        body = {
            "model": self.model, "temperature": 0, "max_tokens": 4, "stream": False, "reasoning_effort": "none",
            "messages": [
                {"role": "system", "content": PROMPT},
                {"role": "user", "content": f"Options:\n{listed}\n0. None of these\n\nTask: {task}\nNumber:"},
            ],
        }
        request = urllib.request.Request(self.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                text = json.load(response)["choices"][0]["message"]["content"] or ""
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            self._quiet_until = time.monotonic() + RETRY_AFTER
            print(f"[WARN] decision model unavailable, using scores only: {type(exc).__name__}")
            return None
        found = re.search(r"\d+", text)
        choice = int(found[0]) if found else -1
        return choice if 0 <= choice <= len(options) else None
