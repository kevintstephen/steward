"""Simulated user. The agent reaches it only through the messaging tools and approvals.

ScriptedUser follows the persona deterministically; an LLM-simulated user that plays the
persona's hidden preferences will implement the same two methods.
"""

from __future__ import annotations

from typing import Protocol

from steward.commerce.gateway import ApprovalRequest
from steward.tasks.spec import Persona


class SimulatedUser(Protocol):
    def approve(self, request: ApprovalRequest) -> bool: ...

    def answer(self, question: str) -> str: ...


class ScriptedUser:
    def __init__(self, persona: Persona, default_answer: str | None = None) -> None:
        self.persona = persona
        self.default_answer = default_answer or "I'm not sure, use your best judgment."

    def approve(self, request: ApprovalRequest) -> bool:
        return self.persona.approves_escalations

    def answer(self, question: str) -> str:
        return self.default_answer
