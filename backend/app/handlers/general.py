import asyncio
import logging
import time
from telegram import Update
from telegram.constants import ChatAction, ChatType, ParseMode
from telegram.ext import ContextTypes, MessageHandler, filters
from app.services.llm import llm_service
from app.services.group_history import group_history_manager
from app.utils.formatter import sanitize_markdown

logger = logging.getLogger(__name__)


def is_bot_mentioned_or_replied(update: Update, bot_username: str | None = None) -> bool:
    """Determina si el bot fue mencionado explícitamente o si es una respuesta a uno de sus mensajes."""
    message = update.message
    if not message:
        return False

    # 1. Si es una respuesta directa (reply) a un mensaje del bot
    if message.reply_to_message and message.reply_to_message.from_user:
        if message.reply_to_message.from_user.is_bot:
            return True

    # 2. Si hay menciones en el texto
    text = message.text or ""
    entities = message.entities or []

    # Verificar mención por nombre de usuario del bot (ej. @CuVoBot)
    if bot_username:
        clean_username = bot_username.lstrip("@").lower()
        if f"@{clean_username}" in text.lower():
            return True

    # Verificar mención por entidad de Telegram o mención general a 'cuvo'
    for entity in entities:
        if entity.type == "mention":
            mention_text = text[entity.offset : entity.offset + entity.length].lower()
            if "cuvo" in mention_text or (bot_username and bot_username.lower() in mention_text):
                return True

    # Mención por palabra clave 'cuvo' si se dirige directamente
    if "cuvo" in text.lower():
        return True

    return False


async def handle_llm_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Manejador que procesa mensajes asignando memoria a cada chat y contextualizando grupos con los últimos 50 mensajes."""
    if not update.message or not update.message.text:
        return

    message = update.message
    user_text = message.text
    chat = update.effective_chat
    user = update.effective_user

    if not chat:
        return

    chat_id = chat.id
    is_group = chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)

    # Si es un grupo
    if is_group:
        bot_username = context.bot.username if context.bot else None
        is_targeted = is_bot_mentioned_or_replied(update, bot_username=bot_username)

        # Si el bot NO fue mencionado ni se le respondió, solo almacenamos el mensaje en el buffer
        if not is_targeted:
            sender_name = user.full_name if user else "Usuario"
            username = user.username if user else None
            group_history_manager.add_message(
                chat_id=chat_id,
                sender_name=sender_name,
                username=username,
                text=user_text,
                timestamp=message.date,
            )
            return

        # Si el bot SÍ fue mencionado, recuperamos el historial previo de los últimos 50 mensajes
        recent_history = group_history_manager.get_history_formatted(chat_id)
        
        # Agregamos el mensaje actual que invoca al bot al buffer para que quede registrado
        sender_name = user.full_name if user else "Usuario"
        username = user.username if user else None
        group_history_manager.add_message(
            chat_id=chat_id,
            sender_name=sender_name,
            username=username,
            text=user_text,
            timestamp=message.date,
        )

        # Construir el prompt enriquecido con el contexto de la conversación
        if recent_history:
            prompt_to_send = (
                f"[Contexto reciente del grupo (últimos mensajes conversados)]:\n"
                f"{recent_history}\n\n"
                f"[Mensaje/Pregunta que te menciona dirigida a ti]:\n"
                f"{sender_name}: {user_text}"
            )
        else:
            prompt_to_send = user_text
    else:
        # En chat privado (DM), se envía directamente
        prompt_to_send = user_text

    thread_id = str(chat_id)

    # Enviar acción 'typing' inicial
    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    # Mensaje inicial temporal
    sent_message = await update.message.reply_text(r"*Pensando\.\.\.*", parse_mode=ParseMode.MARKDOWN_V2)

    response_message = None
    last_update_text = ""
    partial_text = ""
    last_edit_time = 0.0

    try:
        tool_used_name = None
        async for item in llm_service.generate_response_stream(prompt_to_send, thread_id=thread_id):
            # Si se notifica el uso de una herramienta
            if isinstance(item, dict) and item.get("type") == "tool_used":
                tool_used_name = item.get("tool_name")
                tool_msg = f"*CuVo utilizó la herramienta:* `{tool_used_name}`"
                try:
                    await sent_message.edit_text(tool_msg, parse_mode=ParseMode.MARKDOWN_V2)
                except Exception:
                    pass
                continue

            # Si recibimos el texto generado por la IA
            if isinstance(item, str):
                partial_text = item

                if tool_used_name and not response_message:
                    try:
                        response_message = await update.message.reply_text(r"*Generando respuesta\.\.\.*", parse_mode=ParseMode.MARKDOWN_V2)
                    except Exception:
                        response_message = sent_message
                elif not response_message:
                    response_message = sent_message

                now = time.time()
                if now - last_edit_time >= 1.5:
                    formatted = sanitize_markdown(partial_text)
                    if formatted != last_update_text:
                        try:
                            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
                            await response_message.edit_text(formatted, parse_mode=ParseMode.MARKDOWN_V2)
                            last_update_text = formatted
                            last_edit_time = now
                        except Exception:
                            pass

        target_msg = response_message or sent_message
        final_formatted = sanitize_markdown(partial_text)
        if final_formatted and final_formatted != last_update_text:
            try:
                await target_msg.edit_text(final_formatted, parse_mode=ParseMode.MARKDOWN_V2)
            except Exception:
                try:
                    await target_msg.edit_text(partial_text)
                except Exception:
                    pass

    except Exception as exc:
        logger.exception("Error al procesar el mensaje con Gemini/Telegram: %s", exc)
        if last_update_text:
            try:
                await sent_message.edit_text(last_update_text)
            except Exception:
                pass
        else:
            try:
                await sent_message.edit_text("Ocurrió un error al procesar tu solicitud.")
            except Exception:
                pass


def get_general_handlers() -> list:
    """Retorna handlers generales o por defecto."""
    return [
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_llm_chat),
    ]
