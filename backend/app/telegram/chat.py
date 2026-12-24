"""El hilo entre un chat de Telegram y su sesión de Claude."""

import asyncio
import contextlib
import hashlib
import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ThinkingBlock, ToolUseBlock
from telegram import Bot
from telegram.error import BadRequest

from app.awake import Awake
from app.claude.catalog import EFFORTS, MODELS
from app.claude.session import SYSTEM_PROMPT, ClaudeSession, Prompt, build_options
from app.claude.tools import ToolHost
from app.clock import now_text
from app.config import settings
from app.memory import Memory
from app.projects import Projects
from app.reminders import Reminder, Reminders
from app.state import ChatPrefs, StateStore
from app.telegram.interactions import Interactions
from app.telegram.sent import Sent, SentLog
from app.telegram.ui import LiveStatus, quietly, send_markdown

logger = logging.getLogger(__name__)

BURST_SECONDS = 1.0  # álbumes y textos largos llegan partidos en varios mensajes
INTERRUPT_GRACE_SECONDS = 10
IDLE_SECONDS = 15 * 60  # después se cierra el proceso de Claude; el historial se reanuda solo
RESTORE_NOTICE_SECONDS = 2
CHECKPOINT_SECONDS = 5 * 60  # en trabajos largos, cada cuánto se copia el proyecto
PHOTO_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
MAX_PHOTO_BYTES = 10 * 1024 * 1024


@dataclass
class Incoming:
    message_id: int
    text: str = ""
    images: list[tuple[str, bytes]] = field(default_factory=list)
    burst: bool = False  # probablemente siga otro mensaje


class Chat:
    """Atiende un turno cada vez. Lo que llega mientras tanto se junta en el siguiente.

    `locks` es común a todos los chats: dos de ellos nunca trabajan a la vez en la misma carpeta.
    """

    def __init__(
        self, bot: Bot, chat_id: int, store: StateStore, projects: Projects, locks: defaultdict[str, asyncio.Lock],
        awake: Awake | None = None, memory: Memory | None = None,
        reminders: Reminders | None = None, sent: SentLog | None = None,
    ):
        self._sent = sent or SentLog(store.path.parent)
        self._memory = memory or Memory(store.path.parent)
        self._reminders = reminders or Reminders(store.path.parent, store.zone)
        self._awake, self._holding = awake or Awake(), False
        self._bot, self.chat_id, self._store, self._projects, self._locks = bot, chat_id, store, projects, locks
        self.interactions = Interactions(
            bot, chat_id, settings.APPROVAL_TIMEOUT_MINUTES * 60, self._on_waiting, self._on_plan_accepted
        )
        self._queue: list[Incoming] = []
        self._wake = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._session: ClaudeSession | None = None
        self._session_key: tuple | None = None
        self._status: LiveStatus | None = None
        self._stopping = False
        self._notes: list[str] = []
        self._unsaved: set[str] = set()  # proyectos con una copia pendiente
        self._saver: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self._status is not None

    @property
    def project_path(self) -> Path:
        return self._projects.ensure(self.prefs.project)

    @property
    def prefs(self) -> ChatPrefs:
        return self._store.prefs(self.chat_id)

    # --- Entrada ---------------------------------------------------------------

    async def submit(self, incoming: Incoming) -> None:
        self._queue.append(incoming)
        self._wake.set()
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._work())
        status = self._status  # antes de esperar: el turno de este mismo mensaje no cuenta como ocupado
        await quietly(self._bot.set_message_reaction(self.chat_id, incoming.message_id, "✍" if status else "👀"))
        if status:
            await quietly(status.acknowledge(incoming.message_id))
        if not self._holding:
            self._holding = True
            await self._awake.enter()

    def add_note(self, note: str) -> None:
        """Contexto que Claude recibirá con el próximo mensaje."""
        self._notes.append(note)

    async def refresh(self) -> None:
        """Antes de tocar el proyecto: recoge lo que haya guardado otra instancia."""
        project = self.prefs.project
        if self._locks[project].locked():
            return
        restoring = asyncio.create_task(asyncio.to_thread(self._projects.vault.refresh, project))
        done, _ = await asyncio.wait({restoring}, timeout=RESTORE_NOTICE_SECONDS)
        if not done:
            text = "📦 Estaba dormido: recupero el proyecto y te respondo."
            await quietly(self._bot.send_message(self.chat_id, text, disable_notification=True))
        if await restoring:
            await self._drop_session()

    async def save_soon(self) -> None:
        """Copia el proyecto en segundo plano, sin frenar el siguiente mensaje. La instancia sigue despierta hasta acabar."""
        self._unsaved.add(self.prefs.project)
        if self._saver is None or self._saver.done():
            await self._awake.enter()
            self._saver = asyncio.create_task(self._save_pending())

    async def _save_pending(self) -> None:
        try:
            while self._unsaved:
                await self.backup(self._unsaved.pop())
        finally:
            self._awake.leave()

    async def backup(self, project: str) -> None:
        try:
            await asyncio.to_thread(self._projects.vault.save, project)
        except Exception:
            logger.exception("No se pudo guardar la copia")
            await quietly(self._bot.send_message(self.chat_id, "⚠️ No pude guardar la copia del proyecto. Mira el log."))

    async def stop(self) -> bool:
        """Detiene el turno actual y descarta lo que esté en cola."""
        self._queue.clear()
        if not self.busy:
            return False
        self._stopping = True
        await self.interactions.cancel_all()
        session = self._session
        if session:
            try:
                await session.interrupt()
            except Exception:
                logger.warning("No se pudo interrumpir; cierro la sesión", exc_info=True)
                await self._drop_session()
            else:
                asyncio.get_running_loop().call_later(
                    INTERRUPT_GRACE_SECONDS, lambda: asyncio.ensure_future(self._force_stop(session))
                )
        return True

    async def _force_stop(self, session: ClaudeSession) -> None:
        if self._stopping and self._session is session:
            await self._drop_session()

    async def new_conversation(self) -> None:
        self.prefs.sessions.pop(self.prefs.project, None)
        self._store.save()
        if not self.busy:
            await self._drop_session()

    async def close(self) -> None:
        await self.stop()
        if self._worker:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        if self._saver:
            await asyncio.gather(self._saver, return_exceptions=True)
        await self._drop_session()

    # --- Turnos ----------------------------------------------------------------

    async def _work(self) -> None:
        try:
            await self._loop()
        finally:
            self._rest()

    def _rest(self) -> None:
        if self._holding:
            self._holding = False
            self._awake.leave()

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), IDLE_SECONDS)
            except TimeoutError:
                await self._drop_session()
                if self._queue:
                    continue
                return
            self._wake.clear()
            while self._queue:
                while self._queue and self._queue[-1].burst:
                    size = len(self._queue)
                    await asyncio.sleep(BURST_SECONDS)
                    if len(self._queue) == size:
                        break
                batch, self._queue = self._queue, []
                if batch:
                    try:
                        await self._turn(batch)
                    except Exception:
                        logger.exception("Error inesperado en el turno")
                        await quietly(self._bot.send_message(self.chat_id, "😵 Algo falló por dentro. Mira el log del bot."))
            self._rest()

    async def _turn(self, batch: list[Incoming]) -> None:
        state = self.prefs
        project = state.project
        notes, self._notes = self._notes, []
        instructions = self._instructions()
        known = hashlib.sha256(instructions.encode()).hexdigest()[:16]
        if project in state.sessions and state.briefed.get(project) != known:
            # Claude Code conserva las instrucciones con las que empezó la conversación: los cambios hay que contárselos.
            notes.insert(0, f"[Tus instrucciones han cambiado. Sustituyen a las anteriores:]\n{instructions}\n[Fin de las instrucciones]")
        prompt = Prompt(
            "\n\n".join([*notes, *(i.text for i in batch if i.text)]) or "Mira lo que te acabo de enviar.",
            [image for i in batch for image in i.images],
            now_text(self.zone()) + ("" if self._store.chosen_zone(self.chat_id) else ". El usuario no ha dicho en qué país está"),
        )
        reply_to = batch[-1].message_id if self.chat_id < 0 else None  # en un grupo, que se vea a qué responde
        self._stopping = False
        self._status = status = LiveStatus(self._bot, self.chat_id)
        result: ResultMessage | None = None
        failure = ""
        try:
            await status.start()
            lock = self._locks[project]
            if lock.locked():
                status.note("Otro chat está trabajando en este proyecto. Empiezo en cuanto termine.")
            while lock.locked() and not self._stopping:
                await asyncio.sleep(0.3)
            try:
                if not self._stopping:
                    async with lock, self._checkpoints(project):
                        result = await self._ask(prompt, project, status)
            except Exception as err:
                await self._drop_session()
                if not self._stopping:
                    logger.exception("La sesión de Claude falló")
                    failure = str(err) or type(err).__name__

            if result:
                await asyncio.to_thread(self._projects.vault.claim)
                self.prefs.sessions[project] = result.session_id
                self.prefs.briefed[project] = known
                self._store.save()
                if result.is_error and not self._stopping:
                    failure = result.result or "; ".join(result.errors or []) or result.subtype
                    logger.warning("Claude terminó con error (%s): %s", result.api_error_status, failure)

            icon = "⏹" if self._stopping else "⚠️" if failure else "✅"
            await status.finish(icon, self._summary(status, project, result))
            if self._stopping:
                await quietly(self._bot.send_message(self.chat_id, "Detenido. Dime cómo seguimos."))
            elif failure:
                await send_markdown(self._bot, self.chat_id, _explain(failure), reply_to)
            elif result and result.result:
                await send_markdown(self._bot, self.chat_id, result.result, reply_to)
            reaction = "👌" if not failure else "😢"
            for incoming in batch:
                await quietly(self._bot.set_message_reaction(self.chat_id, incoming.message_id, reaction))
        finally:
            self._status = None
            self._stopping = False
            await asyncio.to_thread(self._projects.vault.sync_data)
            await self.save_soon()

    @contextlib.asynccontextmanager
    async def _checkpoints(self, project: str):
        async def loop() -> None:
            while True:
                await asyncio.sleep(CHECKPOINT_SECONDS)
                await self.backup(project)

        task = asyncio.create_task(loop())
        try:
            yield
        finally:
            task.cancel()

    async def _ask(self, prompt: Prompt, project: str, status: LiveStatus) -> ResultMessage | None:
        resume = self.prefs.sessions.get(project)
        try:
            result = await self._stream(await self._ensure_session(project), prompt, status)
        except Exception as err:
            if not resume or not _lost_conversation(str(err)):
                raise
            result = None
        if resume and (result is None or (result.is_error and _lost_conversation("; ".join(result.errors or [])))):
            # El historial ya no existe en el disco: se empieza otro en vez de fallar siempre.
            self.prefs.sessions.pop(project, None)
            await self._drop_session()
            result = await self._stream(await self._ensure_session(project), prompt, status)
        return result

    async def _stream(self, session: ClaudeSession, prompt: Prompt, status: LiveStatus) -> ResultMessage | None:
        async for message in session.ask(prompt):
            if isinstance(message, ResultMessage):
                return message
            if isinstance(message, AssistantMessage):
                nested = message.parent_tool_use_id is not None
                for block in message.content:
                    if isinstance(block, ToolUseBlock):
                        status.step(block.name, block.input, nested)
                    elif isinstance(block, TextBlock) and not nested:
                        status.note(block.text)
                    elif isinstance(block, ThinkingBlock) and not nested and self.chat_id > 0:  # en un grupo lo verían todos
                        status.note(block.thinking)
        return None

    async def _ensure_session(self, project: str) -> ClaudeSession:
        """Reutiliza la sesión, o la reabre con su historial si cambió algún ajuste."""
        state = self.prefs
        resume = state.sessions.get(project)
        instructions, skills = self._instructions(), self._memory.skills(project)
        key = (project, self.zone().key, state.model, state.effort, state.mode, instructions, repr(skills))
        if self._session and self._session_key == key and resume:
            return self._session
        await self._drop_session()
        host = ToolHost(
            self._projects.ensure(project), self.send_file, self.interactions.confirm, self.tell,
            self._memory, self.chat_id, self.update, self._reminders, self.schedule,
            self.deletable, self.delete_sent, self.zone, self.set_zone,
        )
        options = build_options(
            host, self.interactions.can_use_tool, state.model, state.effort, state.mode, resume, instructions, skills
        )
        self._session, self._session_key = ClaudeSession(options), key
        return self._session

    def _instructions(self) -> str:
        return "\n\n".join(filter(None, [SYSTEM_PROMPT.strip(), self._memory.brief(self.chat_id)]))

    async def update(self, change: Callable[[], Any]) -> Any:
        """Aplica un cambio sobre lo último guardado, aunque lo haya guardado otra instancia, y lo copia ya."""
        vault = self._projects.vault
        await asyncio.to_thread(vault.claim)
        result = change()
        await asyncio.to_thread(vault.sync_data)
        return result

    def zone(self) -> ZoneInfo:
        return self._store.zone(self.chat_id)

    async def set_zone(self, name: str) -> None:
        def change() -> None:
            self.prefs.timezone = name
            self._store.save()
            self._reminders.recalculate()

        await self.update(change)
        try:
            await self._reminders.rearm()
        except httpx.HTTPError:  # se vuelve a intentar con el próximo mensaje
            logger.exception("No se pudo adelantar el despertador")
        await asyncio.to_thread(self._projects.vault.sync_data)

    async def schedule(self, item: Reminder) -> str:
        """Guarda un recordatorio y pone su despertador, o ninguna de las dos cosas."""
        rid = await self.update(lambda: self._reminders.add(item))
        try:
            await self._reminders.rearm()
        except httpx.HTTPError as err:
            logger.exception("No se pudo poner el despertador")
            await self.update(lambda: self._reminders.remove(rid, self.chat_id))
            raise ValueError("No pude programarlo por un fallo del servidor. NO quedó guardado.") from err
        await asyncio.to_thread(self._projects.vault.sync_data)
        return rid

    def deletable(self) -> dict[int, Sent]:
        """Mis mensajes que se pueden borrar: ni el estado del trabajo en curso ni una pregunta sin responder."""
        in_use = self.interactions.waiting_messages() | ({self._status.message_id} if self._status else set())
        return {mid: message for mid, message in self._sent.of(self.chat_id).items() if mid not in in_use}

    async def delete_sent(self, message_ids: list[int]) -> int:
        """Borra de Telegram los indicados, si son míos, y devuelve cuántos."""
        known = self.deletable()
        mine, deleted = [mid for mid in dict.fromkeys(message_ids) if mid in known], 0
        for start in range(0, len(mine), 100):  # el máximo de Telegram por llamada
            batch = mine[start : start + 100]
            try:
                await self._bot.delete_messages(self.chat_id, batch)
                deleted += len(batch)
            except BadRequest:  # uno que no se deja no debe salvar al resto
                deleted += sum([bool(await quietly(self._bot.delete_message(self.chat_id, mid))) for mid in batch])
        return deleted

    async def _drop_session(self) -> None:
        session, self._session, self._session_key = self._session, None, None
        if session:
            try:
                await session.close()
            except Exception:
                logger.warning("Error al cerrar la sesión de Claude", exc_info=True)

    def _summary(self, status: LiveStatus, project: str, result: ResultMessage | None) -> str:
        state = self.prefs
        parts = [f"{status.step_count} pasos"] if status.step_count > 1 else []
        parts += [MODELS.get(state.model, state.model), EFFORTS.get(state.effort, state.effort), f"📁 {project}"]
        # Con el plan de Claude el coste es solo una equivalencia, así que no se muestra.
        if settings.ANTHROPIC_API_KEY and result and result.total_cost_usd:
            parts.append(f"~${result.total_cost_usd:.2f}")
        return " · ".join(parts)

    # --- Avisos ----------------------------------------------------------------

    async def tell(self, text: str) -> None:
        if self._status and not self._stopping:
            await self._status.say(text)

    async def send_file(self, path: Path, caption: str) -> None:
        content = path.read_bytes()
        is_photo = path.suffix.lower() in PHOTO_TYPES and len(content) <= MAX_PHOTO_BYTES
        # Telegram rechaza algunas fotos (muy alargadas, por ejemplo): esas van como archivo.
        if is_photo and await quietly(self._bot.send_photo(self.chat_id, content, caption=caption[:1024])):
            return
        await self._bot.send_document(self.chat_id, content, filename=path.name, caption=caption[:1024])

    def _on_waiting(self, waiting: bool) -> None:
        if self._status:
            self._status.waiting(waiting)

    def _on_plan_accepted(self) -> None:
        self.prefs.mode = "acceptEdits"
        self._store.save()


def _lost_conversation(error: str) -> bool:
    return "No conversation found" in error


def _explain(error: str) -> str:
    lowered = error.lower()
    if any(s in lowered for s in ("not logged in", "invalid api key", "authentication", "/login")):
        return (
            "🔑 Claude no tiene una sesión válida. En la nube, crea otro token con `claude setup-token`, "
            "guárdalo con `deploy/set-secrets.sh` y vuelve a desplegar. En tu PC, ejecuta `claude` y usa `/login`."
        )
    if "sandbox" in lowered:
        return f"🧱 No pude aislar los comandos, así que no sigo. En Linux hacen falta `bubblewrap` y `socat`.\n\n{error[:500]}"
    return f"😕 Claude no pudo terminar:\n\n{error[:1500]}"
