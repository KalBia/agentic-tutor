"""Thin LLM adapter.

Agents depend on the small :class:`LLM` protocol rather than on LangChain
directly, so tests can inject a deterministic fake and each agent type can use
a different model. Following the demos, the LLM produces *content*
(assessments, questions, explanations); decisions that carry safety
properties (attempt counter, BWB writes, closing the session) are made in code.
"""

from __future__ import annotations

import json
import re
import traceback
from pathlib import Path
from typing import Protocol, TypeVar

from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel, ValidationError

from agentic_tutor.config import Settings

T = TypeVar("T", bound=BaseModel)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def error_name(error: BaseException) -> str:
    """Type of the original error, also when it happened in another agent; for message contents."""
    return getattr(error, "cause", None) or type(error).__name__


def describe(error: BaseException) -> str:
    """Type and place of an error, for the log. Without the message: the one of an API
    error may quote the address or a part of the key."""
    frames = traceback.extract_tb(error.__traceback__)[-3:]
    places = [f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in frames]
    return " < ".join([type(error).__name__, *reversed(places)])


class LLM(Protocol):
    def ask(self, system: str, user: str) -> str: ...

    def ask_structured(self, system: str, user: str, schema: type[T]) -> T: ...


class ChatLLM:
    """Wraps any LangChain chat model (ChatOpenAI against LM Studio by default)."""

    def __init__(self, model: BaseChatModel):
        self.model = model

    def ask(self, system: str, user: str) -> str:
        response = self.model.invoke([("system", system), ("human", user)])
        return _clean(str(response.content))

    def ask_structured(self, system: str, user: str, schema: type[T]) -> T:
        try:
            structured = self.model.with_structured_output(schema, method="json_schema")
            result = structured.invoke([("system", system), ("human", user)])
            if isinstance(result, schema):
                return result
            return schema.model_validate(result)
        except Exception:  # noqa: BLE001 - small local models often break JSON mode
            return self._ask_json_fallback(system, user, schema)

    def _ask_json_fallback(self, system: str, user: str, schema: type[T]) -> T:
        schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        raw = self.ask(
            system + "\nRespond with a single JSON object only, no prose.",
            f"{user}\n\nJSON schema of the answer:\n{schema_json}",
        )
        match = _JSON_RE.search(raw)
        if not match:
            raise ValueError(f"LLM did not return JSON for {schema.__name__}: {raw[:200]}")
        try:
            return schema.model_validate_json(match.group(0))
        except ValidationError as exc:
            raise ValueError(f"Invalid {schema.__name__} from LLM: {exc}") from exc


def _clean(text: str) -> str:
    """Strip reasoning blocks emitted by e.g. Qwen3 thinking models."""
    return _THINK_RE.sub("", text).strip()


def make_llm(settings: Settings, *, model_name: str | None = None) -> ChatLLM:
    from langchain_openai import ChatOpenAI

    return ChatLLM(
        ChatOpenAI(
            model=model_name or settings.model_name,
            base_url=settings.base_url,
            api_key=settings.api_key,
            temperature=settings.temperature,
            timeout=settings.timeout,
            max_retries=1,
        )
    )
