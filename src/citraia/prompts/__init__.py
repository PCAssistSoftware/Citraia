"""Saved prompts: reusable messages the person can drop into any chat, from a button or by typing ``/name``."""

from citraia.prompts.repository import PromptError, PromptRepository, SavedPrompt
from citraia.prompts.starters import STARTERS, Starter
from citraia.prompts.template import Variable, fill, missing, variables

__all__ = [
    "STARTERS",
    "PromptError",
    "PromptRepository",
    "SavedPrompt",
    "Starter",
    "Variable",
    "fill",
    "missing",
    "variables",
]
