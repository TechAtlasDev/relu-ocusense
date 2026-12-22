"""Estado persistente del bot: dueño y ajustes de cada chat."""

import fcntl
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from app.clock import default_zone


@dataclass
class ChatPrefs:
    """Ajustes de un chat, sea el privado o un grupo."""

    project: str = "general"
    model: str = "claude-opus-5-6"
    effort: str = "medium"
    mode: str = "acceptEdits"
    sessions: dict[str, str] = field(default_factory=dict)  # proyecto -> conversación de Claude
    timezone: str = ""  # vacía: la del chat privado del dueño si es un grupo, y si no la del servidor
    briefed: dict[str, str] = field(default_factory=dict)  # proyecto -> huella de las instrucciones que ya conoce


@dataclass
class Account:
    """Otra cuenta de Telegram con la clave correcta. No entra hasta que el dueño la aprueba."""

    name: str
    asked_at: float
    approved: bool = False
    last_seen: float | None = None


@dataclass
class State:
    key_hash: str | None = None
    owner_id: int | None = None
    last_seen: float | None = None  # última actividad del dueño con la sesión abierta
    accounts: dict[str, Account] = field(default_factory=dict)  # además del dueño
    chats: dict[str, ChatPrefs] = field(default_factory=dict)
    menu: str = ""  # huella del menú de comandos publicado


class StateStore:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "state.json"
        self.data = self._load()

    def _load(self) -> State:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return State()
        state = _pick(State, raw)
        state.chats = {chat_id: _pick(ChatPrefs, prefs) for chat_id, prefs in state.chats.items()}
        state.accounts = {user_id: _pick(Account, account) for user_id, account in state.accounts.items()}
        return state

    def reload(self) -> None:
        self.data = self._load()

    def is_linked(self, chat_id: int) -> bool:
        return str(chat_id) in self.data.chats

    def prefs(self, chat_id: int) -> ChatPrefs:
        """Ajustes del chat. Uno nuevo hereda modelo, esfuerzo y modo del chat privado."""
        chats = self.data.chats
        if str(chat_id) not in chats:
            base = chats.get(str(self.data.owner_id), ChatPrefs())
            chats[str(chat_id)] = ChatPrefs(model=base.model, effort=base.effort, mode=base.mode)
        return chats[str(chat_id)]

    def chosen_zone(self, chat_id: int) -> str:
        """La que eligió el usuario para este chat, o vacío si no ha dicho dónde está."""
        chats, blank = self.data.chats, ChatPrefs()
        own = chats.get(str(chat_id), blank).timezone
        return own or (chats.get(str(self.data.owner_id), blank).timezone if chat_id < 0 else "")

    def zone(self, chat_id: int) -> ZoneInfo:
        chosen = self.chosen_zone(chat_id)
        return ZoneInfo(chosen) if chosen else default_zone()

    def migrate(self, old: int, new: int) -> None:
        """Telegram cambia el id de un grupo cuando lo convierte en supergrupo."""
        if str(old) in self.data.chats:
            self.data.chats[str(new)] = self.data.chats.pop(str(old))
            self.save()

    def save(self) -> None:
        write_private(self.path, json.dumps(asdict(self.data), indent=2, ensure_ascii=False))


def _pick(cls, raw: dict):
    return cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})


def acquire_lock(data_dir: Path):
    """Impide dos procesos sobre el mismo estado. El candado dura lo que el objeto devuelto."""
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = open(data_dir / "lock", "w")  # noqa: SIM115
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise SystemExit("CuVo ya está en marcha. Detenlo antes de continuar.") from None
    return handle


def write_private(path: Path, content: str) -> None:
    """Escribe de forma atómica un archivo que solo puede leer el usuario actual (0600)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # mkstemp crea 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
