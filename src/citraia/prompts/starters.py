"""The prompts a new copy of the app starts with. They are ordinary saved prompts: edit or delete them freely."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Starter:
    name: str
    description: str
    body: str


STARTERS = (
    Starter(
        "summarise",
        "Summarise some text",
        "Summarise the text below in a few short paragraphs. Keep the key facts, names and numbers, and say plainly "
        "if anything is unclear.\n\n{{text}}",
    ),
    Starter(
        "explain",
        "Explain a topic simply",
        "Explain {{topic}} to {{audience:someone who is new to it}}. Start with the main idea, then give one everyday "
        "example, and keep it short.",
    ),
    Starter(
        "review",
        "Review some code",
        "Review the code below. Point out bugs, unclear parts and anything risky, most important first, and suggest "
        "a fix for each. Keep any praise brief.\n\n{{code}}",
    ),
    Starter(
        "reply",
        "Draft a reply to a message",
        "Draft a reply to the message below. The tone should be {{tone:friendly and professional}}. Keep it short "
        "and answer every question asked.\n\nMessage:\n{{message}}",
    ),
    Starter(
        "proofread",
        "Fix spelling and grammar",
        "Proofread the text below. Correct spelling, grammar and punctuation, but keep my wording and meaning. "
        "Show the corrected text first, then list what you changed.\n\n{{text}}",
    ),
    Starter(
        "actions",
        "List the action points from some notes",
        "Read the notes below and list every action point as a bullet: what needs doing, who owns it if that is "
        "stated, and any date. Do not invent details.\n\n{{notes}}",
    ),
)
