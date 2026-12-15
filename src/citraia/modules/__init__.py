"""Capability modules: self-contained features that can each be switched on or off.

``build_registry`` is the one place that lists them. To add a feature: write a ``Module`` subclass in
its own file and add one line here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from citraia.config import Settings
from citraia.embeddings import Embedder
from citraia.modules.backup import AutoBackupModule
from citraia.modules.base import Module
from citraia.modules.coder import CoderModule
from citraia.modules.filesystem import FileSystemModule
from citraia.modules.images import ImagesModule
from citraia.modules.knowledge import (
    FOLDER_NAME,
    KnowledgeIngestor,
    KnowledgeModule,
    KnowledgeRepository,
)
from citraia.modules.mcp import McpModule, McpServerRepository
from citraia.modules.memory import MemoryModule, MemoryRepository
from citraia.modules.plan import PlanModule
from citraia.modules.registry import ModuleRegistry
from citraia.modules.scheduler import JobRunner, SchedulerModule, SchedulerRepository
from citraia.modules.speech import SpeechModule
from citraia.modules.tool import Tool, ToolError, ToolResult, tool_from_function
from citraia.modules.utilities import UtilitiesModule
from citraia.modules.web_reader import WebReaderModule
from citraia.modules.web_search import WebSearchModule
from citraia.storage import Database


def build_registry(
    settings: Settings, data_dir: Path, *, db: Database, client: Any
) -> ModuleRegistry:
    """Create every module and the registry that manages them.

    Modules receive what they need (the settings, the database, the Lemonade client) as constructor
    arguments, so each can be tested with fakes.
    """
    from citraia.chats import (
        ChatRepository,  # here, not at the top: chats imports this package (circular)
    )

    # A scheduled job runs through the very registry that contains the scheduler, so the runner is given a
    # function that looks the registry up when a job runs, after everything has been built.
    registries: list[ModuleRegistry] = []
    runner = JobRunner(
        settings, ChatRepository(db), client, lambda: registries[0] if registries else None
    )
    embedder = Embedder(
        settings, client
    )  # one embedding-model lookup, shared by memory and knowledge
    knowledge_repo = KnowledgeRepository(data_dir / FOLDER_NAME)  # one .kb file per knowledge base
    knowledge_repo.migrate_from_main_database(
        db
    )  # ones kept in the main database by earlier versions move out
    files = FileSystemModule(settings, data_dir)
    modules: list[Module] = [
        UtilitiesModule(settings),
        PlanModule(settings),
        WebSearchModule(settings),
        WebReaderModule(settings),
        files,
        CoderModule(settings, files),  # works in the same sandbox folder as the file system module
        MemoryModule(settings, MemoryRepository(db), client, embedder),
        KnowledgeModule(
            settings,
            knowledge_repo,
            embedder,
            KnowledgeIngestor(settings, knowledge_repo, embedder, client=client),
        ),
        McpModule(settings, McpServerRepository(db), log_dir=data_dir / "logs"),
        SchedulerModule(settings, SchedulerRepository(db), runner),
        ImagesModule(settings, data_dir, client),
        SpeechModule(settings, client),
        AutoBackupModule(settings, data_dir),
    ]
    registry = ModuleRegistry(modules, max_output_chars=settings.modules.max_tool_output_chars)
    registries.append(registry)  # now the scheduler's runner can find it
    return registry


__all__ = [
    "AutoBackupModule",
    "CoderModule",
    "FileSystemModule",
    "ImagesModule",
    "KnowledgeModule",
    "McpModule",
    "MemoryModule",
    "Module",
    "PlanModule",
    "ModuleRegistry",
    "SchedulerModule",
    "SpeechModule",
    "Tool",
    "ToolError",
    "ToolResult",
    "UtilitiesModule",
    "WebReaderModule",
    "WebSearchModule",
    "build_registry",
    "tool_from_function",
]
