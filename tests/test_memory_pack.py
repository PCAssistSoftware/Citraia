"""Tests for memory packs: exporting the remembered facts to JSON and importing them again."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from citraia.modules.memory.pack import FORMAT, PackError, read_pack, write_pack
from tests.test_memory import FakeMemoryClient, make_module


async def test_a_pack_round_trips_text_pinning_and_dates():
    source, source_repo, _ = make_module()
    await source.save_fact("The user lives in Norwich.", pinned=True)
    await source.save_fact("The user likes pizza.", pinned=False)

    pack = json.loads(source.export_pack())

    assert pack["format"] == FORMAT and pack["version"] == 1
    assert [(m["text"], m["pinned"]) for m in pack["memories"]] == [
        ("The user lives in Norwich.", True),
        ("The user likes pizza.", False),
    ]
    assert "embedding" not in json.dumps(pack)  # only readable text travels

    target, target_repo, _ = make_module()
    result = await target.import_pack(source.export_pack())

    assert (result.added, result.duplicates, result.empty) == (2, 0, 0)
    imported = {m.content: m for m in target_repo.list_all()}
    originals = {m.content: m for m in source_repo.list_all()}
    assert imported["The user lives in Norwich."].pinned
    assert all(m.has_embedding for m in imported.values())  # worked out again on import
    for text, memory in imported.items():
        assert memory.created_at == originals[text].created_at  # keeps the first-remembered date


async def test_importing_skips_facts_already_remembered_and_empty_entries():
    module, repo, _ = make_module()
    await module.save_fact("The user lives in Norwich.", pinned=False)
    pack = json.dumps(
        {
            "format": FORMAT,
            "version": 1,
            "memories": [
                {"text": "The user lives in the city of Norwich.", "pinned": False},
                {"text": "   ", "pinned": False},
                {"text": "The user prefers metric units.", "pinned": True},
            ],
        }
    )

    result = await module.import_pack(pack)

    assert (result.added, result.duplicates, result.empty) == (1, 1, 1)
    assert result.summary == "Imported 1 memory, skipped 1 already remembered, ignored 1 empty."
    assert len(repo.list_all()) == 2


async def test_without_an_embedding_model_facts_are_still_imported_and_embedded_later():
    module, repo, _ = make_module(FakeMemoryClient(with_embedding_model=False))

    result = await module.import_pack(write_pack([], now=datetime(2026, 1, 1, tzinfo=UTC)))
    assert result.added == 0

    pack = json.dumps({"format": FORMAT, "version": 1, "memories": [{"text": "Likes tea."}]})
    assert (await module.import_pack(pack)).added == 1
    assert not repo.list_all()[0].has_embedding

    again = await module.import_pack(pack.replace("Likes tea.", "likes TEA."))
    assert (again.added, again.duplicates) == (
        0,
        1,
    )  # the same words, even with no embedding to compare
    assert len(repo.list_all()) == 1


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not json", "not valid JSON"),
        ('{"memories": []}', "not a Citraia memory pack"),
        ("[1, 2]", "not a Citraia memory pack"),
        (json.dumps({"format": FORMAT, "version": 99, "memories": []}), "newer version"),
        (json.dumps({"format": FORMAT, "version": 1}), "no list of memories"),
    ],
)
def test_other_files_are_refused_with_a_clear_message(text, message):
    with pytest.raises(PackError, match=message):
        read_pack(text)


def test_dates_written_by_the_dotnet_editions_are_read():
    pack = json.dumps(
        {
            "format": FORMAT,
            "version": 1,
            "exported": "2026-11-29T17:00:00.1234567Z",
            "memories": [
                {"text": "a", "pinned": True, "created": "2026-10-01T12:00:00.1234567Z"},
                {"text": "b", "pinned": False, "created": "not a date"},
            ],
        }
    )

    first, second = read_pack(pack)

    assert first.created == datetime(2026, 10, 1, 12, 0, 0, 123456, tzinfo=UTC)
    assert second.created is None and not second.pinned


def test_a_pack_from_before_the_rename_is_still_read_and_new_ones_carry_the_new_name():
    old = {
        "format": "lemon-rind-memory-pack",
        "version": 1,
        "memories": [{"text": "The user lives in Norwich.", "pinned": False}],
    }
    assert [entry.text for entry in read_pack(json.dumps(old))] == ["The user lives in Norwich."]
    assert FORMAT == "citraia-memory-pack"
