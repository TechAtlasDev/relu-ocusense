import pytest
from unittest.mock import AsyncMock, MagicMock
from telegram.constants import ChatType
from app.handlers.start import start_command, help_command
from app.handlers.general import handle_llm_chat, is_bot_mentioned_or_replied
from app.services.group_history import group_history_manager


@pytest.mark.asyncio
async def test_start_command():
    update = MagicMock()
    update.effective_user.first_name = "Juan"
    update.message = AsyncMock()

    context = MagicMock()

    await start_command(update, context)

    update.message.reply_text.assert_called_once_with("Hola Juan, bienvenido al Bot!")


@pytest.mark.asyncio
async def test_help_command():
    update = MagicMock()
    update.message = AsyncMock()

    context = MagicMock()

    await help_command(update, context)

    update.message.reply_text.assert_called_once_with(
        "Comandos disponibles:\n/start - Iniciar bot\n/help - Mostrar ayuda"
    )


@pytest.mark.asyncio
async def test_handle_llm_chat_private():
    update = MagicMock()
    update.effective_chat.id = 12345
    update.effective_chat.type = ChatType.PRIVATE
    update.message = AsyncMock()
    update.message.text = "Hola bot"

    sent_message = AsyncMock()
    update.message.reply_text.return_value = sent_message

    context = MagicMock()
    context.bot.send_chat_action = AsyncMock()

    await handle_llm_chat(update, context)

    context.bot.send_chat_action.assert_called_with(chat_id=12345, action="typing")
    update.message.reply_text.assert_called_once()
    assert sent_message.edit_text.called


@pytest.mark.asyncio
async def test_handle_llm_chat_group_without_mention():
    group_history_manager.clear()
    chat_id = -1009999

    update = MagicMock()
    update.effective_chat.id = chat_id
    update.effective_chat.type = ChatType.GROUP
    update.effective_user.full_name = "Carlos"
    update.effective_user.username = "carlos_dev"
    update.message = AsyncMock()
    update.message.text = "Hola grupo, cómo están?"
    update.message.reply_to_message = None
    update.message.entities = []

    context = MagicMock()
    context.bot.username = "CuVoBot"

    await handle_llm_chat(update, context)

    # No debe responder en el grupo
    update.message.reply_text.assert_not_called()

    # Pero sí debe registrarse en el buffer de historial
    history = group_history_manager.get_history_formatted(chat_id)
    assert "@carlos_dev: Hola grupo, cómo están?" in history


@pytest.mark.asyncio
async def test_handle_llm_chat_group_with_mention():
    group_history_manager.clear()
    chat_id = -1009999

    # 1. Alguien escribe antes en el grupo
    group_history_manager.add_message(chat_id, "Maria", "Tenemos que revisar el backend")

    update = MagicMock()
    update.effective_chat.id = chat_id
    update.effective_chat.type = ChatType.GROUP
    update.effective_user.full_name = "Pedro"
    update.effective_user.username = "pedro_dev"
    update.message = AsyncMock()
    update.message.text = "@CuVoBot qué opinas de lo que dijo Maria?"
    update.message.reply_to_message = None
    update.message.entities = []

    sent_message = AsyncMock()
    update.message.reply_text.return_value = sent_message

    context = MagicMock()
    context.bot.username = "CuVoBot"
    context.bot.send_chat_action = AsyncMock()

    await handle_llm_chat(update, context)

    # Debe responder al ser mencionado
    update.message.reply_text.assert_called_once()
    assert sent_message.edit_text.called
