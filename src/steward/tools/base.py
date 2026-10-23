"""Tool definitions and the toolbox that runs them.

A tool is a typed function: a pydantic model for its arguments and a handler. The toolbox
turns tools into JSON schemas for the model and runs calls, turning bad arguments and
`ServiceError`s into error results the agent can read and recover from.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError
from pydantic_core import to_jsonable_python

from steward.sandbox.world import ServiceError


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: type[BaseModel]
    handler: Callable[[Any], Any]

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.params.model_json_schema(),
        }


@dataclass(frozen=True)
class ToolOutcome:
    content: str
    is_error: bool = False


class Toolbox:
    def __init__(self, tools: list[Tool]) -> None:
        self.tools = {t.name: t for t in tools}
        if len(self.tools) != len(tools):
            raise ValueError("duplicate tool names")

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self.tools.values()]

    def call(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        tool = self.tools.get(name)
        if tool is None:
            return ToolOutcome(f"unknown tool {name!r}", is_error=True)
        try:
            params = tool.params.model_validate(args)
        except ValidationError as e:
            return ToolOutcome(f"invalid arguments: {e}", is_error=True)
        try:
            result = tool.handler(params)
        except ServiceError as e:
            return ToolOutcome(f"{e.code}: {e.message}", is_error=True)
        if isinstance(result, str):
            return ToolOutcome(result)
        return ToolOutcome(json.dumps(to_jsonable_python(result)))
