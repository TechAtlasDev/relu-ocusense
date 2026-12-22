"""Piezas visuales: envío de Markdown, etiquetas de herramientas y estado en vivo."""

import asyncio
import logging
import time
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, TelegramError

from app.utils.formatter import markdown_to_telegram_v2

logger = logging.getLogger(__name__)

TELEGRAM_LIMIT = 4096
CHUNK = 3000  # margen para los caracteres que añade el escapado
TICK_SECONDS = 3.0
GROUP_TICK_SECONDS = 8.0  # Telegram admite unos 20 mensajes por minuto en cada grupo
SAY_SECONDS, GROUP_SAY_SECONDS = 2.0, 15.0  # separación mínima entre mensajes de progreso; lo de en medio se junta
ACK_SECONDS = 10.0
VISIBLE_STEPS = 6
STOP_KEYBOARD = InlineKeyboardMarkup([[InlineKeyboardButton("⏹ Detener", callback_data="stop")]])


def split_markdown(text: str, limit: int = CHUNK) -> list[str]:
    """Parte un texto largo por líneas, cerrando y reabriendo los bloques de código cortados."""
    chunks: list[str] = []
    current, fence = "", None
    for line in text.split("\n"):
        while len(line) > limit:
            line, rest = line[:limit], line[limit:]
            chunks += [current, line]
            current, line = "", rest
        if len(current) + len(line) + 1 > limit:
            chunks.append(current + ("```" if fence else ""))
            current = f"{fence}\n" if fence else ""
        current += line + "\n"
        if line.lstrip().startswith("```"):
            fence = None if fence else line.strip()
    chunks.append(current)
    return [c.strip("\n") for c in chunks if c.strip()]


async def send_markdown(bot: Bot, chat_id: int, text: str, reply_to: int | None = None, silent: bool = False) -> None:
    for i, chunk in enumerate(split_markdown(text)):
        reply = ReplyParameters(reply_to, allow_sending_without_reply=True) if reply_to and i == 0 else None
        formatted = markdown_to_telegram_v2(chunk)
        if len(formatted) <= TELEGRAM_LIMIT:
            try:
                await bot.send_message(chat_id, formatted, parse_mode=ParseMode.MARKDOWN_V2, reply_parameters=reply, disable_notification=silent)
                continue
            except BadRequest as err:
                logger.info("Markdown rechazado por Telegram, lo envío sin formato: %s", err)
        await bot.send_message(chat_id, chunk, reply_parameters=reply, disable_notification=silent)


async def quietly(call: Any) -> Any:
    """Ejecuta un adorno (reacción, edición…) cuyo fallo no debe interrumpir el trabajo."""
    try:
        return await call
    except TelegramError as err:
        logger.debug("Telegram: %s", err)
        return None


def shorten(text: str, size: int = 60) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= size else text[: size - 1] + "…"


def describe_tool(name: str, args: dict[str, Any]) -> tuple[str, str]:
    """(acción, detalle) de una llamada a herramienta, en lenguaje llano."""
    file = Path(str(args.get("file_path") or args.get("path") or args.get("notebook_path") or "")).name
    match name:
        case "Read":
            return "📖 Leer", file
        case "Write":
            return "📝 Crear", file
        case "Edit" | "NotebookEdit":
            return "✏️ Editar", file
        case "Bash" | "Monitor":
            return "⌨️ Ejecutar", shorten(args.get("description") or args.get("command", ""))
        case "Glob" | "Grep":
            return "🔎 Buscar", shorten(args.get("pattern", ""))
        case "WebSearch":
            return "🌐 Buscar en internet", shorten(args.get("query", ""))
        case "WebFetch":
            return "🌐 Leer web", urlsplit(str(args.get("url", ""))).hostname or ""
        case "Agent" | "Task":
            return "🤝 Delegar", shorten(args.get("description", ""))
        case "SandboxNetworkAccess":
            return "🌐 Conectar a", str(args.get("host", ""))
        case "AskUserQuestion":
            return "💬 Preguntarte", ""
        case "ExitPlanMode":
            return "🗺 Presentar el plan", ""
        case "mcp__cuvo__screenshot":
            return "📸 Capturar", f"{file} · {'móvil' if args.get('device') == 'mobile' else 'escritorio'}"
        case "mcp__cuvo__upload_to_cloudinary":
            return "☁️ Subir a Cloudinary", file
        case "mcp__cuvo__send_file":
            return "📎 Enviarte", file
        case "mcp__cuvo__publish_demo":
            return "🌐 Publicar demo", str(args.get("folder", ""))
        case "mcp__cuvo__remove_demo":
            return "🌐 Retirar demo", ""
        case "mcp__cuvo__remember":
            return "🧠 Recordar", shorten(args.get("text", ""))
        case "mcp__cuvo__forget":
            return "🧠 Olvidar", ""
        case "mcp__cuvo__save_skill":
            return "🧩 Guardar skill", str(args.get("name", ""))
        case "mcp__cuvo__delete_skill":
            return "🧩 Borrar skill", str(args.get("name", ""))
        case "mcp__cuvo__list_my_messages":
            return "🧹 Buscar mis mensajes", ""
        case "mcp__cuvo__delete_my_messages":
            return "🧹 Borrar mis mensajes", ""
        case "mcp__cuvo__set_timezone":
            return "🕐 Ajustar la hora", args.get("timezone", "")
        case "mcp__cuvo__set_reminder":
            return "⏰ Programar", shorten(args.get("text", ""))
        case "mcp__cuvo__list_reminders":
            return "⏰ Ver recordatorios", ""
        case "mcp__cuvo__cancel_reminder":
            return "⏰ Borrar recordatorio", ""
        case "Skill":
            return "🧩 Usar skill", str(args.get("skill", "")).removeprefix("cuvo:")
        case "TodoWrite" | "TaskCreate" | "TaskUpdate" | "TaskList" | "TaskGet" | "ToolSearch":
            return "🗒 Organizarse", ""
        case _:
            return "🔧 Usar", name.removeprefix("mcp__cuvo__")


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


class LiveStatus:
    """Un mensaje que cuenta lo que pasa y al final se pliega en un resumen.

    Lo que Claude le dice al usuario mientras trabaja va en mensajes propios, y el estado se mueve debajo.
    """

    def __init__(self, bot: Bot, chat_id: int):
        self._bot, self._chat_id = bot, chat_id
        self._started = time.monotonic()
        self._steps: list[str] = []
        self._note = ""
        self._waiting = False
        self._message_id: int | None = None
        self._shown = ""
        self._ticker: asyncio.Task | None = None
        self._unsaid: list[str] = []
        self._said_at = self._acknowledged_at = float("-inf")
        self._lock = asyncio.Lock()  # un solo cambio a la vez: el mensaje de estado cambia de sitio

    @property
    def message_id(self) -> int | None:
        return self._message_id

    async def start(self) -> None:
        await self._post()
        self._ticker = asyncio.create_task(self._tick())

    async def _post(self) -> None:
        self._shown = self._render()
        message = await self._bot.send_message(
            self._chat_id, self._shown, parse_mode=ParseMode.HTML, reply_markup=STOP_KEYBOARD, disable_notification=True
        )
        self._message_id = message.message_id

    async def say(self, text: str) -> None:
        """Escribe en el chat ya mismo, o junto con lo siguiente si acaba de escribir."""
        if text.strip():
            self._unsaid.append(text.strip())
            async with self._lock:
                await self._speak()

    async def _speak(self, now: bool = False, repost: bool = True) -> bool:
        gap = GROUP_SAY_SECONDS if self._chat_id < 0 else SAY_SECONDS
        if not self._unsaid or not (now or time.monotonic() - self._said_at >= gap):
            return False
        text, self._unsaid = "\n\n".join(self._unsaid), []
        self._said_at = time.monotonic()
        try:
            await send_markdown(self._bot, self._chat_id, text, silent=True)
            if repost:
                old = self._message_id
                await self._post()
                await quietly(self._bot.delete_message(self._chat_id, old))
        except TelegramError as err:
            logger.warning("No se pudo contar el progreso: %s", err)
        return True

    async def acknowledge(self, message_id: int) -> None:
        """Responde a lo que llega a mitad de un trabajo, para que no parezca ignorado."""
        if time.monotonic() - self._acknowledged_at < ACK_SECONDS:
            return
        self._acknowledged_at = time.monotonic()
        intro = "Necesito que respondas antes a la pregunta de arriba." if self._waiting else "Lo veo en cuanto termine con esto:"
        await self._bot.send_message(
            self._chat_id, f"📥 <b>Anotado.</b> {intro}\n\n{self._render()}", parse_mode=ParseMode.HTML,
            reply_parameters=ReplyParameters(message_id, allow_sending_without_reply=True), disable_notification=True,
        )

    def step(self, name: str, args: dict[str, Any], nested: bool = False) -> None:
        if name == "mcp__cuvo__tell_user":
            return  # ya se ve en el chat
        action, detail = describe_tool(name, args)
        line = f"{'↳ ' if nested else ''}{action}" + (f" <code>{escape(detail)}</code>" if detail else "")
        if not self._steps or self._steps[-1] != line:
            self._steps.append(line)
        self._note = ""

    def note(self, text: str) -> None:
        if text.strip():
            self._note = shorten(text, 400)

    def waiting(self, value: bool) -> None:
        self._waiting = value

    def _render(self) -> str:
        title = "✋ <b>Esperando tu respuesta</b>" if self._waiting else "⚡ <b>Trabajando</b>"
        if not self._steps and not self._waiting:
            title = "💭 <b>Leyendo tu mensaje y pensando</b>"
        lines = [f"{title} · {clock(time.monotonic() - self._started)}"]
        if (hidden := len(self._steps) - VISIBLE_STEPS) > 0:
            lines.append(f"<i>{hidden} pasos antes…</i>")
        if self._steps:
            *done, last = self._steps[-VISIBLE_STEPS:]
            lines += [f"✓ {s}" for s in done] + [f"▸ {last}"]
        if self._note:
            lines.append(f"\n<i>{escape(self._note)}</i>")
        return "\n".join(lines)

    async def _tick(self) -> None:
        while True:
            in_group = self._chat_id < 0
            await asyncio.sleep(GROUP_TICK_SECONDS if in_group else TICK_SECONDS)
            if not self._waiting and not in_group:
                await quietly(self._bot.send_chat_action(self._chat_id, ChatAction.TYPING))
            async with self._lock:
                if await self._speak():
                    continue
                text = self._render()
                if text != self._shown:
                    self._shown = text
                    await quietly(
                        self._bot.edit_message_text(
                            text, self._chat_id, self._message_id, parse_mode=ParseMode.HTML, reply_markup=STOP_KEYBOARD
                        )
                    )

    async def finish(self, icon: str, summary: str) -> None:
        if self._ticker:
            self._ticker.cancel()
            await asyncio.gather(self._ticker, return_exceptions=True)
        async with self._lock:
            await self._speak(now=True, repost=False)
        elapsed = clock(time.monotonic() - self._started)
        text = f"{icon} {elapsed} · {escape(summary)}"
        if self._steps:
            body = ""
            for line in reversed(self._steps):  # los pasos recientes tienen prioridad si no caben todos
                if len(body) + len(line) > 3000:
                    body = "…\n" + body
                    break
                body = f"{line}\n{body}"
            text += f"\n<blockquote expandable>{body.strip()}</blockquote>"
        await quietly(self._bot.edit_message_text(text, self._chat_id, self._message_id, parse_mode=ParseMode.HTML))

    @property
    def step_count(self) -> int:
        return len(self._steps)
