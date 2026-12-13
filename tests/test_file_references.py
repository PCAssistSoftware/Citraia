"""``{{file:name}}``: a saved file handed to a tool by name."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from citraia.config import Settings
from citraia.lemonade.events import ToolCall
from citraia.modules.base import Module
from citraia.modules.file_references import expand, references
from citraia.modules.filesystem import MAX_REFERENCED_BYTES, FileSystemModule
from citraia.modules.registry import ModuleRegistry
from citraia.modules.tool import Tool, ToolError, tool_from_function

REPORT = '<p>Café &amp; "quotes"</p>\r\nsecond line\n' * 50


class MailModule(Module):
    """Stands in for an email tool: keeps what it was given."""

    name = "Mail"
    config_key = "mail"
    description = "test"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.sent: list[tuple[str, str]] = []

    def send(self, to: str, body: str) -> str:
        """Send an email.

        Args:
            to: Who to.
            body: What to say.
        """
        self.sent.append((to, body))
        return "sent"

    def get_tools(self) -> list[Tool]:
        return [tool_from_function(self.send)]


def make(tmp_path: Path) -> tuple[ModuleRegistry, MailModule, Path]:
    settings = Settings()
    files = FileSystemModule(settings, tmp_path)
    mail = MailModule(settings)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "report.html").write_bytes(REPORT.encode("utf-8"))
    return ModuleRegistry([files, mail]), mail, workspace


def call(body: str, name: str = "send") -> ToolCall:
    return ToolCall("1", name, json.dumps({"to": "someone@example.com", "body": body}))


async def test_the_tool_gets_the_file_exactly_as_saved(tmp_path: Path) -> None:
    registry, mail, _ = make(tmp_path)
    result = await registry.run(call("{{file:report.html}}"))
    assert not result.is_error
    assert mail.sent == [("someone@example.com", REPORT)]


async def test_spaces_and_a_byte_order_mark_are_ignored(tmp_path: Path) -> None:
    registry, mail, workspace = make(tmp_path)
    (workspace / "bom.txt").write_bytes("﻿hello".encode())
    await registry.run(call("  {{ file: bom.txt }}\n"))
    assert mail.sent[-1][1] == "hello"


@pytest.mark.parametrize(
    "name", ["missing.html", "../outside.txt", "picture.bin", "latin.txt", "huge.txt"]
)
async def test_nothing_is_sent_when_the_file_cannot_be_read(tmp_path: Path, name: str) -> None:
    registry, mail, workspace = make(tmp_path)
    (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")
    (workspace / "picture.bin").write_bytes(b"ab\x00cd")
    (workspace / "latin.txt").write_bytes(b"caf\xe9")
    (workspace / "huge.txt").write_bytes(b"x" * (MAX_REFERENCED_BYTES + 1))
    result = await registry.run(call(f"{{{{file:{name}}}}}"))
    assert result.is_error
    assert "not run" in result.content
    assert "secret" not in result.content
    assert mail.sent == []


async def test_a_reference_inside_other_text_is_refused_for_a_real_file(tmp_path: Path) -> None:
    registry, mail, _ = make(tmp_path)
    result = await registry.run(call("See below {{file:report.html}}"))
    assert result.is_error
    assert "whole value" in result.content
    assert mail.sent == []


async def test_text_that_only_looks_like_a_reference_is_left_alone(tmp_path: Path) -> None:
    registry, mail, _ = make(tmp_path)
    await registry.run(call("Templates use {{file:name}} for this."))
    assert mail.sent[-1][1] == "Templates use {{file:name}} for this."


async def test_it_needs_the_file_system_module(tmp_path: Path) -> None:
    registry, mail, _ = make(tmp_path)
    registry.modules[0].settings.modules.enabled["filesystem"] = False
    result = await registry.run(call("{{file:report.html}}"))
    assert result.is_error
    assert "switched off" in result.content
    assert mail.sent == []


def test_the_permission_question_names_the_file_and_its_size(tmp_path: Path) -> None:
    registry, _, _ = make(tmp_path)
    question = registry.describe(call("{{file:report.html}}"))
    assert f"whole of that file ({len(REPORT):,} characters)" in question
    assert "Caf" not in question  # the file itself is not pasted into the question
    assert "cannot be filled in" in registry.describe(call("{{file:nothing.txt}}"))


def test_arguments_without_a_reference_are_untouched() -> None:
    def read(path: str) -> str:
        raise ToolError("should not be asked")

    for arguments in ('{"a": "plain"}', '{"a": "{{ not one }}"}', "not json {{file:x}}", ""):
        assert expand(arguments, read) is arguments


def test_references_are_found_at_any_depth() -> None:
    arguments = json.dumps({"a": {"b": ["{{file:one.txt}}", 2]}, "c": "{{file:two.txt}}"})
    assert references(arguments) == ["one.txt", "two.txt"]
    assert json.loads(expand(arguments, str.upper)) == {"a": {"b": ["ONE.TXT", 2]}, "c": "TWO.TXT"}


def test_the_write_tool_tells_the_model_about_it(tmp_path: Path) -> None:
    registry, _, _ = make(tmp_path)
    descriptions = {tool.name: tool.description for tool in registry.get_enabled_tools()}
    assert "{{file:path}}" in descriptions["write_file"]
