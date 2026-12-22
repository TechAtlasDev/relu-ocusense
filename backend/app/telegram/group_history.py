"""Lo que se habla en un grupo sin dirigirse a CuVo, para dárselo como contexto cuando lo llamen."""

import json
from collections import deque
from pathlib import Path

from app.state import write_private

MAX_MESSAGES = 50
MAX_LENGTH = 2000


class GroupHistory:
    """Guarda en disco los últimos mensajes que Claude aún no ha visto."""

    def __init__(self, data_dir: Path):
        self._dir = data_dir / "grupos"
        self._groups: dict[int, deque[dict[str, str]]] = {}

    def reload(self) -> None:
        self._groups.clear()

    def _path(self, chat_id: int) -> Path:
        return self._dir / f"{chat_id}.json"

    def _messages(self, chat_id: int) -> deque[dict[str, str]]:
        if chat_id not in self._groups:
            try:
                saved = json.loads(self._path(chat_id).read_text("utf-8"))
            except FileNotFoundError:
                saved = []
            self._groups[chat_id] = deque(saved, maxlen=MAX_MESSAGES)
        return self._groups[chat_id]

    def _save(self, chat_id: int) -> None:
        write_private(self._path(chat_id), json.dumps(list(self._messages(chat_id)), ensure_ascii=False))

    def add(self, chat_id: int, sender: str, text: str, when: str) -> None:
        self._messages(chat_id).append({"when": when, "sender": sender, "text": text[:MAX_LENGTH]})
        self._save(chat_id)

    def take(self, chat_id: int) -> str:
        """Devuelve lo pendiente y lo vacía: desde ahí ya forma parte de la conversación de Claude."""
        messages = self._messages(chat_id)
        if not messages:
            return ""
        # El sangrado impide que un mensaje de varias líneas se haga pasar por otro o por una instrucción.
        lines = [f"- {m['when']} {_one_line(m['sender'])}: " + m["text"].replace("\n", "\n    ") for m in messages]
        messages.clear()
        self._save(chat_id)
        return "\n".join(lines)

    def migrate(self, old: int, new: int) -> None:
        self._groups[new] = self._messages(old)
        self._save(new)
        self._groups.pop(old, None)
        self._path(old).unlink(missing_ok=True)


def _one_line(text: str) -> str:
    return " ".join(text.split())
