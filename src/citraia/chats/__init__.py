"""Saved conversations: storage, search and the small helpers around them."""

from citraia.chats.conversation import (
    CONTINUE_PROMPT,
    STEERING_PREFIX,
    ChatStreamer,
    CompactionFinished,
    CompactionStarted,
    ContextProvider,
    ContextUsed,
    Conversation,
    ConversationEvent,
    HistoryTrimmed,
    Reply,
    SteeringApplied,
    ToolFinished,
    ToolRunner,
    ToolStarted,
)
from citraia.chats.export import export_markdown, safe_filename
from citraia.chats.models import ChatSession, Folder, Role, StoredMessage
from citraia.chats.persona import build_system_prompt
from citraia.chats.repository import ChatNotFoundError, ChatRepository
from citraia.chats.text import (
    DEFAULT_TITLE,
    auto_title,
    build_fts_query,
    format_duration,
    format_reply_time,
    relative_time,
)

__all__ = [
    "CONTINUE_PROMPT",
    "DEFAULT_TITLE",
    "STEERING_PREFIX",
    "ChatNotFoundError",
    "ChatRepository",
    "ChatSession",
    "ChatStreamer",
    "CompactionFinished",
    "CompactionStarted",
    "ContextProvider",
    "ContextUsed",
    "Conversation",
    "ConversationEvent",
    "Folder",
    "HistoryTrimmed",
    "Reply",
    "Role",
    "SteeringApplied",
    "StoredMessage",
    "ToolFinished",
    "ToolRunner",
    "ToolStarted",
    "auto_title",
    "build_fts_query",
    "build_system_prompt",
    "export_markdown",
    "format_duration",
    "format_reply_time",
    "relative_time",
    "safe_filename",
]
