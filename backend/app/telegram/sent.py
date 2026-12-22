"""Los mensajes que CuVo ha enviado a cada chat, para poder borrarlos cuando el usuario lo pida.

Telegram no deja consultarlos, así que se apuntan al salir. Solo se guarda un extracto, y durante 48 horas:
después un bot ya no puede borrarlos.
"""

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from telegram.ext import AIORateLimiter

from app.state import write_private
from app.telegram.ui import shorten

DELETABLE_SECONDS = 48 * 3600 - 300  # el límite de Telegram, con un margen
MAX_PER_CHAT = 500
EXCERPT = 80


@dataclass
class Sent:
    at: float
    text: str


class SentLog:
    def __init__(self, data_dir: Path, clock: Callable[[], float] = time.time):
        self._dir, self._clock = data_dir / "enviados", clock
        self._chats: dict[int, dict[int, Sent]] = {}

    def reload(self) -> None:
        self._chats.clear()

    def _path(self, chat_id: int) -> Path:
        return self._dir / f"{chat_id}.json"

    def _messages(self, chat_id: int) -> dict[int, Sent]:
        if chat_id not in self._chats:
            try:
                saved = json.loads(self._path(chat_id).read_text("utf-8"))
            except FileNotFoundError:
                saved = {}
            self._chats[chat_id] = {int(mid): Sent(**item) for mid, item in saved.items()}
        return self._chats[chat_id]

    def _save(self, chat_id: int) -> None:
        kept = self._chats[chat_id] = dict(list(self.of(chat_id).items())[-MAX_PER_CHAT:])
        write_private(self._path(chat_id), json.dumps({mid: asdict(m) for mid, m in kept.items()}, ensure_ascii=False))

    def of(self, chat_id: int) -> dict[int, Sent]:
        """Los que aún se pueden borrar, del más antiguo al más reciente."""
        oldest = self._clock() - DELETABLE_SECONDS
        return {mid: m for mid, m in sorted(self._messages(chat_id).items()) if m.at > oldest}

    def add(self, chat_id: int, message_id: int, text: str, at: float | None = None) -> None:
        self._messages(chat_id)[message_id] = Sent(self._clock() if at is None else at, shorten(text, EXCERPT))
        self._save(chat_id)

    def forget(self, chat_id: int, message_ids: list[int]) -> None:
        messages = self._messages(chat_id)
        if [messages.pop(mid) for mid in message_ids if mid in messages]:
            self._save(chat_id)

    def observe(self, endpoint: str, data: dict[str, Any], result: Any) -> None:
        """Mira una llamada a Telegram que ha salido bien."""
        chat_id = data.get("chat_id")
        if not isinstance(chat_id, int):
            return
        if endpoint == "deleteMessage":
            self.forget(chat_id, [data["message_id"]])
        elif endpoint == "deleteMessages":
            self.forget(chat_id, list(data["message_ids"]))
        elif endpoint == "editMessageText" and (known := self._messages(chat_id).get(data.get("message_id", 0))):
            known.text = shorten(_excerpt(result), EXCERPT)  # se guarda con el siguiente envío: el estado cambia a cada rato
        elif endpoint.startswith("send"):
            for message in result if isinstance(result, list) else [result]:
                if isinstance(message, dict) and "message_id" in message:
                    self.add(chat_id, message["message_id"], _excerpt(message))


def _excerpt(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    if text := message.get("text"):
        return text
    kind = "foto" if "photo" in message else (message.get("document") or {}).get("file_name", "archivo")
    return " ".join(filter(None, [f"[{kind}]", message.get("caption")]))


class RecordingLimiter(AIORateLimiter):
    """El limitador ve pasar todas las llamadas: es el único sitio donde apuntarlas sin olvidar ninguna."""

    def __init__(self, sent: SentLog, **kwargs: Any):
        super().__init__(**kwargs)
        self.sent = sent

    async def process_request(self, callback, args, kwargs, endpoint, data, rate_limit_args):
        result = await super().process_request(callback, args, kwargs, endpoint, data, rate_limit_args)
        self.sent.observe(endpoint, data, result)
        return result
