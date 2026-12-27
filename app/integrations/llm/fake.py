"""Ağa çıkmayan, aynı girdiye hep aynı çıktıyı veren sahte sağlayıcı (test ve geliştirme)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from app.integrations.llm.base import LLMError, LLMText, LLMUsage


@dataclass
class FakeLLMState:
    """Testlerin okuduğu/yönlendirdiği durum: yapılan çağrılar ve sıradaki hazır yanıtlar."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    #: Sıradaki yanıtlar (ilk giren ilk çıkar): str, dict (JSON'a çevrilir) ya da Exception.
    responses: list[Any] = field(default_factory=list)

    def queue(self, *responses: Any) -> None:
        self.responses.extend(responses)

    def clear(self) -> None:
        self.calls.clear()
        self.responses.clear()

    @property
    def last(self) -> dict[str, Any] | None:
        return self.calls[-1] if self.calls else None


def _example_for(schema: dict[str, Any], root: dict[str, Any] | None = None, depth: int = 0) -> Any:
    """JSON şemasına uyan en küçük örnek değeri üretir."""
    root = root if root is not None else schema
    if depth > 8:
        return None
    if "$ref" in schema:
        name = str(schema["$ref"]).rsplit("/", 1)[-1]
        return _example_for(root.get("$defs", {}).get(name, {}), root, depth + 1)
    if "default" in schema:
        return schema["default"]
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if schema.get(key):
            options = [o for o in schema[key] if o.get("type") != "null"] or schema[key]
            return _example_for(options[0], root, depth + 1)
    if schema.get("allOf"):
        return _example_for(schema["allOf"][0], root, depth + 1)
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        required = set(schema.get("required", []))
        return {
            name: _example_for(sub, root, depth + 1)
            for name, sub in schema.get("properties", {}).items()
            if name in required
        }
    if kind == "array":
        return []
    if kind == "string":
        return "örnek"
    if kind == "integer":
        return int(schema.get("minimum", 0))
    if kind == "number":
        return float(schema.get("minimum", 0))
    if kind == "boolean":
        return False
    return None


class FakeLLM:
    name = "fake"

    def __init__(self, state: FakeLLMState | None = None):
        self.state = state if state is not None else FakeLLMState()

    def generate(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int = 2000,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMText:
        self.state.calls.append(
            {
                "system": system,
                "prompt": prompt,
                "model": model,
                "max_tokens": max_tokens,
                "json_schema": json_schema,
            }
        )
        if self.state.responses:
            response = self.state.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            text = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
        elif json_schema is not None:
            text = json.dumps(_example_for(json_schema), ensure_ascii=False)
        else:
            digest = hashlib.sha256(f"{system}\n{prompt}".encode()).hexdigest()[:12]
            text = f"[sahte yanıt {digest}] {prompt.strip()[:120]}"
        if not isinstance(text, str):
            raise LLMError("Sahte sağlayıcıya geçersiz yanıt verildi.")
        usage = LLMUsage(
            input_tokens=(len(system) + len(prompt)) // 4, output_tokens=len(text) // 4, cost_usd=0.0
        )
        return LLMText(text=text, provider=self.name, model=model, usage=usage)
