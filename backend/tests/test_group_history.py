import pytest
from datetime import datetime
from app.services.group_history import GroupHistoryManager, GroupMessage


def test_group_history_manager_add_and_get():
    manager = GroupHistoryManager(max_messages=3)
    chat_id = -100123456789

    manager.add_message(chat_id, "Carlos", "Hola a todos", username="carlos_dev", timestamp=datetime(2026, 8, 25, 10, 0))
    manager.add_message(chat_id, "Ana", "Qué tal?", timestamp=datetime(2026, 8, 25, 10, 1))

    history = manager.get_history_formatted(chat_id)
    assert "[10:00] @carlos_dev: Hola a todos" in history
    assert "[10:01] Ana: Qué tal?" in history


def test_group_history_manager_buffer_limit():
    manager = GroupHistoryManager(max_messages=2)
    chat_id = 999

    manager.add_message(chat_id, "User1", "Mensaje 1")
    manager.add_message(chat_id, "User2", "Mensaje 2")
    manager.add_message(chat_id, "User3", "Mensaje 3")

    history = manager.get_history_formatted(chat_id)
    assert "Mensaje 1" not in history
    assert "Mensaje 2" in history
    assert "Mensaje 3" in history


def test_group_history_manager_clear():
    manager = GroupHistoryManager()
    chat_id = 123
    manager.add_message(chat_id, "User", "Texto")
    assert manager.get_history_formatted(chat_id) != ""

    manager.clear(chat_id)
    assert manager.get_history_formatted(chat_id) == ""
