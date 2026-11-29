"""Summaries: a chat model writes a short summary of each document in a knowledge base.

Chunks are good at finding the passage that answers a narrow question, but poor at broad ones ("what is in my garden
notes?", "which of these is about the budget?"), because no single chunk says what a whole document is about. So after
a document is added, a chat model reads it (up to ``MAX_WORDS`` words) and writes a few sentences about it. The summary
is kept with the document (Settings shows it) and stored as one more chunk, so it is searched like the rest.

Only a chat model that is **already loaded** is used, never one loaded for the purpose: Lemonade holds one chat model
at a time, and loading another would push out the one the person is chatting with. With none loaded, the summaries
wait, and the source says so.

Python ideas used here:

* The same streaming call a conversation uses, keeping only the visible text (not the model's thinking).
* A small exception class (``SummaryModelError``) whose message is fit to show the person.
"""

from __future__ import annotations

from lemonrind.lemonade.client import LemonadeClient, LemonadeError
from lemonrind.lemonade.events import TextDelta

MAX_WORDS = 6000  # how much of a document the model reads (a summary of the beginning says the rest was left out)

PROMPT = (
    "You write short summaries of documents for a search index. In 3 to 6 plain sentences, say what the document is, "
    "its main topics, and the key names, dates, figures and conclusions in it. Write only the summary: no heading, no "
    "list, no remarks about the task."
)


class SummaryModelError(Exception):
    """No chat model is loaded to write summaries with. The message says what to do."""


async def loaded_chat_model(client: LemonadeClient) -> str:
    """The name of a chat model Lemonade has loaded now, or ``SummaryModelError``."""
    try:
        health = await client.health()
        models = await client.list_models()
    except LemonadeError as error:
        raise SummaryModelError(f"Could not ask Lemonade which model is loaded: {error}") from error
    chat = {model.id.lower() for model in models if model.category == "chat"}
    loaded = [model.model_name for model in health.all_models_loaded]
    if health.model_loaded:
        loaded.insert(0, health.model_loaded)
    for name in loaded:
        if name.lower() in chat:
            return name
    raise SummaryModelError(
        "Not summarised yet: no chat model is loaded. Load one (pick it in the model list), then press Summarise."
    )


async def write_summary(client: LemonadeClient, model: str, name: str, text: str, cut: bool) -> str:
    """Ask ``model`` for a summary of ``text`` (from the document called ``name``). Returns "" if it wrote none."""
    note = " (only the first part of a long document is given)" if cut else ""
    request = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": f"Document: {name}{note}\n\n{text}"},
    ]
    parts: list[str] = []
    async for event in client.stream_chat(request, model):
        if isinstance(event, TextDelta):
            parts.append(event.text)
    return " ".join("".join(parts).split())


def searchable_text(name: str, summary: str) -> str:
    """What the summary chunk holds: the summary with its document's name, so a match says which document it is."""
    return f"Summary of {name}: {summary}"
