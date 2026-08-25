from collections import deque
from typing import NamedTuple
from datetime import datetime


class GroupMessage(NamedTuple):
    sender_name: str
    username: str | None
    text: str
    timestamp: datetime


class GroupHistoryManager:
    """Administra un buffer en memoria de los últimos N mensajes por grupo de Telegram."""

    def __init__(self, max_messages: int = 50):
        self.max_messages = max_messages
        self._buffers: dict[int, deque[GroupMessage]] = {}

    def add_message(
        self,
        chat_id: int,
        sender_name: str,
        text: str,
        username: str | None = None,
        timestamp: datetime | None = None,
    ) -> None:
        """Agrega un nuevo mensaje al historial del grupo especificado."""
        if chat_id not in self._buffers:
            self._buffers[chat_id] = deque(maxlen=self.max_messages)

        msg = GroupMessage(
            sender_name=sender_name or "Usuario",
            username=username,
            text=text,
            timestamp=timestamp or datetime.now(),
        )
        self._buffers[chat_id].append(msg)

    def get_history_formatted(self, chat_id: int) -> str:
        """Devuelve los mensajes previos formateados en texto para inyectar como contexto al LLM."""
        buffer = self._buffers.get(chat_id)
        if not buffer:
            return ""

        lines = []
        for msg in buffer:
            user_tag = f"@{msg.username}" if msg.username else msg.sender_name
            time_str = msg.timestamp.strftime("%H:%M")
            lines.append(f"[{time_str}] {user_tag}: {msg.text}")

        return "\n".join(lines)

    def clear(self, chat_id: int | None = None) -> None:
        """Limpia el buffer de un grupo o de todos."""
        if chat_id is not None:
            if chat_id in self._buffers:
                self._buffers[chat_id].clear()
        else:
            self._buffers.clear()


# Instancia global del gestor de historial de grupos
group_history_manager = GroupHistoryManager(max_messages=50)
