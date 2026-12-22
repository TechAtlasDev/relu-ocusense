"""Aprobaciones y preguntas de Claude convertidas en botones."""

import asyncio
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from html import escape
from typing import Any

from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny, PermissionUpdate, ToolPermissionContext
from telegram import Bot, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from app.telegram.ui import describe_tool, quietly, send_markdown

DETAIL_LIMIT = 2800


@dataclass
class _Pending:
    future: asyncio.Future
    message_id: int
    html: str
    options: list[str]
    multi: bool = False
    chosen: set[int] = field(default_factory=set)
    free_text: bool = False


class Interactions:
    def __init__(
        self, bot: Bot, chat_id: int, timeout: float,
        on_waiting: Callable[[bool], None], on_plan_accepted: Callable[[], None],
    ):
        self._bot, self.chat_id, self._timeout = bot, chat_id, timeout
        self._on_waiting, self._on_plan_accepted = on_waiting, on_plan_accepted
        self._pending: dict[str, _Pending] = {}

    # --- Preguntar y esperar -------------------------------------------------

    async def _ask(self, html: str, options: list[str], multi: bool = False, free_text: bool = False) -> Any:
        """Devuelve el índice pulsado, un conjunto de índices, un texto libre, o None si nadie responde."""
        token = secrets.token_hex(4)
        pending = _Pending(asyncio.get_running_loop().create_future(), 0, html, options, multi, free_text=free_text)
        self._pending[token] = pending
        self._on_waiting(True)
        try:
            message = await self._bot.send_message(
                self.chat_id, html, parse_mode=ParseMode.HTML, reply_markup=self._keyboard(token, pending)
            )
            pending.message_id = message.message_id
            return await asyncio.wait_for(pending.future, self._timeout)
        except TimeoutError:
            await self._close(pending, "⌛ Sin respuesta")
            return None
        finally:
            self._pending.pop(token, None)
            self._on_waiting(bool(self._pending))

    @staticmethod
    def _keyboard(token: str, pending: _Pending) -> InlineKeyboardMarkup:
        def label(i: int, text: str) -> str:
            return f"{'☑️' if i in pending.chosen else '⬜️'} {text}" if pending.multi else text

        rows = [
            [InlineKeyboardButton(label(i, text)[:60], callback_data=f"ask:{token}:{i}")]
            for i, text in enumerate(pending.options)
        ]
        if pending.multi:
            rows.append([InlineKeyboardButton("Listo ✓", callback_data=f"ask:{token}:done")])
        return InlineKeyboardMarkup(rows)

    async def _close(self, pending: _Pending, outcome: str) -> None:
        await quietly(
            self._bot.edit_message_text(
                f"{pending.html}\n\n<b>{escape(outcome)}</b>", self.chat_id, pending.message_id, parse_mode=ParseMode.HTML
            )
        )

    def waiting_messages(self) -> set[int]:
        return {pending.message_id for pending in self._pending.values()}

    async def on_button(self, query: CallbackQuery) -> None:
        _, token, value = (query.data or "").split(":", 2)
        pending = self._pending.get(token)
        if pending is None or pending.future.done():
            await quietly(query.answer("Esto ya no está pendiente."))
            await quietly(query.edit_message_reply_markup(None))
            return
        if pending.multi and value != "done":
            pending.chosen ^= {int(value)}
            await quietly(query.answer())
            await quietly(query.edit_message_reply_markup(self._keyboard(token, pending)))
            return
        if pending.multi and not pending.chosen:
            await quietly(query.answer("Elige al menos una opción."))
            return
        result = set(pending.chosen) if pending.multi else int(value)
        picked = sorted(result) if isinstance(result, set) else [result]
        pending.future.set_result(result)
        await quietly(query.answer())
        await self._close(pending, "→ " + ", ".join(pending.options[i] for i in picked))

    async def on_text(self, text: str) -> bool:
        """Usa el mensaje como respuesta si hay una pregunta abierta que admite texto."""
        for pending in self._pending.values():
            if pending.free_text and not pending.future.done():
                pending.future.set_result(text)
                await self._close(pending, f"→ {text[:200]}")
                return True
        return False

    async def cancel_all(self) -> None:
        for pending in list(self._pending.values()):
            if not pending.future.done():
                pending.future.set_result(None)
                await self._close(pending, "Cancelado")

    # --- Lo que Claude necesita ----------------------------------------------

    async def confirm(self, action: str, detail: str = "") -> bool:
        html = f"🔐 <b>¿Lo autorizas?</b>\n{escape(action)}{await self._detail(detail)}"
        return await self._ask(html, ["✅ Sí, adelante", "✖️ No"]) == 0

    async def _detail(self, raw: str) -> str:
        """El contenido que se aprueba, siempre entero: si no cabe en el mensaje, va también como archivo."""
        if not raw:
            return ""
        if len(raw) > DETAIL_LIMIT:
            await self._bot.send_document(self.chat_id, raw.encode(), filename="detalle.txt", caption="Detalle completo")
            raw = raw[:600] + "\n… (completo en detalle.txt)"
        return f"\n<pre>{escape(raw)}</pre>"

    async def can_use_tool(self, tool: str, args: dict[str, Any], context: ToolPermissionContext):
        if tool == "AskUserQuestion":
            return await self._questions(args)
        if tool == "ExitPlanMode":
            return await self._plan(args)
        return await self._permission(tool, args, context)

    async def _permission(self, tool: str, args: dict[str, Any], context: ToolPermissionContext):
        action, detail = describe_tool(tool, args)
        shown = await self._detail(_readable(tool, args))
        lines = [f"🔐 <b>¿Lo autorizas?</b>\n{action} <code>{escape(detail)}</code>{shown}"]
        if args.get("dangerouslyDisableSandbox"):
            lines.append("⚠️ <b>Se ejecutará fuera del entorno aislado</b>, con acceso a todo el servidor.")
        if context.decision_reason:
            lines.append(f"<i>{escape(context.decision_reason[:300])}</i>")

        remember = [replace(s, destination="session") for s in context.suggestions if s.type == "addRules"]
        options = ["✅ Permitir", "✖️ Rechazar"] + (["🔁 Permitir siempre en esta sesión"] if remember else [])
        choice = await self._ask("\n".join(lines), options)
        if choice == 0:
            return PermissionResultAllow(updated_input=args)
        if choice == 2:
            return PermissionResultAllow(updated_input=args, updated_permissions=remember)
        return PermissionResultDeny(message="El usuario no lo ha autorizado. Busca otra vía o pregúntale.")

    async def _plan(self, args: dict[str, Any]):
        if plan := str(args.get("plan") or ""):
            await send_markdown(self._bot, self.chat_id, plan)
        if await self._ask("🗺 <b>¿Seguimos con este plan?</b>", ["▶️ Adelante", "✏️ Quiero cambiar algo"]) != 0:
            return PermissionResultDeny(message="El usuario quiere ajustar el plan. Pregúntale qué cambiaría.")
        self._on_plan_accepted()
        return PermissionResultAllow(
            updated_input=args,
            updated_permissions=[PermissionUpdate(type="setMode", mode="acceptEdits", destination="session")],
        )

    async def _questions(self, args: dict[str, Any]):
        answers: dict[str, Any] = {}
        for question in args.get("questions", []):
            options = question.get("options", [])
            labels = [o["label"] for o in options]
            html = f"💬 <b>{escape(question['question'])}</b>\n"
            html += "".join(f"\n• <b>{escape(o['label'])}</b>: {escape(o.get('description', ''))}" for o in options)
            html += "\n\n<i>También puedes responder a este mensaje con tus palabras.</i>"
            reply = await self._ask(html, labels, multi=bool(question.get("multiSelect")), free_text=True)
            if reply is None:
                return PermissionResultDeny(message="El usuario no ha respondido. No sigas adivinando: para y espera.")
            if isinstance(reply, set):
                reply = [labels[i] for i in sorted(reply)]
            answers[question["question"]] = labels[reply] if isinstance(reply, int) else reply
        return PermissionResultAllow(updated_input={**args, "answers": answers})


def _readable(tool: str, args: dict[str, Any]) -> str:
    """Lo que se va a ejecutar o cambiar, completo y sin JSON cuando se puede evitar."""
    match tool:
        case "Bash" | "Monitor":
            return str(args.get("command", ""))
        case "SandboxNetworkAccess":
            return ""
        case "Write":
            return f"{args.get('file_path')}\n\n{args.get('content', '')}"
        case "Edit":
            removed = "\n".join(f"- {line}" for line in str(args.get("old_string", "")).splitlines())
            added = "\n".join(f"+ {line}" for line in str(args.get("new_string", "")).splitlines())
            return f"{args.get('file_path')}\n\n{removed}\n{added}"
        case _:
            return json.dumps(args, indent=2, ensure_ascii=False)
