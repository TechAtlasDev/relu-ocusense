"""Recordatorios: mensajes que CuVo envía a una hora, una vez o repetidos.

Cloud Run apaga el bot cuando no trabaja, así que en la nube es Cloud Tasks quien lo despierta. Solo hay un
despertador pendiente, el del próximo recordatorio; al sonar, el bot envía lo que toque y pone el siguiente.
"""

import asyncio
import calendar
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from telegram.error import TelegramError

from app.clock import DAY_NAMES, default_zone, now_text
from app.state import write_private

logger = logging.getLogger(__name__)

DAYS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
MAX_PER_CHAT, MAX_TEXT, MIN_EVERY = 30, 1000, 5
MAX_AHEAD_SECONDS = 28 * 24 * 3600  # Cloud Tasks admite hasta 30 días: lo más lejano se pone por etapas


def _clock(text: str) -> tuple[int, int]:
    try:
        moment = datetime.strptime(text, "%H:%M")
    except ValueError:
        raise ValueError(f"Hora inválida: {text!r}. Usa HH:MM, por ejemplo 09:00.") from None
    return moment.hour, moment.minute


@dataclass
class Reminder:
    chat_id: int
    text: str
    next: float = 0
    time: str = ""  # HH:MM: todos los días, o solo en `days` o en `month_day`
    days: list[int] = field(default_factory=list)  # 0 = lunes
    month_day: int = 0  # si el mes es más corto, su último día
    every: int = 0  # minutos; con `start` y `end`, solo entre esas horas
    start: str = ""
    end: str = ""

    @property
    def repeats(self) -> bool:
        return bool(self.time or self.every)

    def check(self) -> None:
        self.text = self.text.strip()
        if not self.text or len(self.text) > MAX_TEXT:
            raise ValueError(f"El texto debe tener entre 1 y {MAX_TEXT} caracteres.")
        if self.time and self.every:
            raise ValueError("Elige una hora fija o un intervalo, no las dos cosas.")
        if self.every and not MIN_EVERY <= self.every <= 7 * 24 * 60:
            raise ValueError(f"El intervalo va de {MIN_EVERY} minutos a una semana.")
        if not 0 <= self.month_day <= 31 or any(day not in range(7) for day in self.days):
            raise ValueError("Día inválido.")
        if bool(self.start) != bool(self.end) or (self.start and _clock(self.start) >= _clock(self.end)):
            raise ValueError("El horario necesita una hora de inicio y otra de fin posterior.")
        if self.time:
            _clock(self.time)

    def _fits(self, moment: datetime) -> bool:
        if self.days and moment.weekday() not in self.days:
            return False
        last = calendar.monthrange(moment.year, moment.month)[1]
        return not self.month_day or moment.day == min(self.month_day, last)

    def after(self, now: float, zone: ZoneInfo) -> float:
        """La próxima vez que toca, estrictamente después de `now`."""
        local = datetime.fromtimestamp(now, zone)
        if self.time:
            hour, minute = _clock(self.time)
            for offset in range(400):
                day = local.date() + timedelta(days=offset)
                moment = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
                if moment.timestamp() > now and self._fits(moment):
                    return moment.timestamp()
            raise ValueError("Ese día no llega nunca.")
        step = self.every * 60
        base = self.next or now
        due = base + step * (int((now - base) // step) + 1) if now >= base else base
        if self.start:
            for _ in range(8):
                moment = datetime.fromtimestamp(due, zone)
                opens, closes = (moment.replace(hour=h, minute=m, second=0, microsecond=0)
                                 for h, m in (_clock(self.start), _clock(self.end)))
                if self._fits(moment) and opens <= moment <= closes:
                    break
                if not (self._fits(moment) and moment < opens):
                    opens += timedelta(days=1)
                due = opens.timestamp()
        return due

    def describe(self) -> str:
        if self.every:
            hours, minutes = divmod(self.every, 60)
            span = " ".join(filter(None, [f"{hours} h" if hours else "", f"{minutes} min" if minutes else ""]))
            return f"cada {span}" + (f", de {self.start} a {self.end}" if self.start else "") + self._on_days()
        if self.month_day:
            return f"el día {self.month_day} de cada mes a las {self.time}"
        if self.time:
            return (f"todos los días a las {self.time}" if not self.days else f"a las {self.time}{self._on_days()}")
        return "una vez"

    def _on_days(self) -> str:
        if self.days == [0, 1, 2, 3, 4]:
            return ", de lunes a viernes"
        return f", los {', '.join(DAY_NAMES[d] for d in self.days)}" if self.days else ""

    def when(self, zone: ZoneInfo) -> str:
        moment, today = datetime.fromtimestamp(self.next, zone), datetime.now(zone).date()
        day = {0: "hoy", 1: "mañana"}.get((moment.date() - today).days, f"{DAY_NAMES[moment.weekday()]} {moment:%d/%m/%Y}")
        return f"{day} a las {moment:%H:%M}"


class Reminders:
    def __init__(
        self, data_dir: Path, zone: Callable[[int], ZoneInfo] = default_zone, clock: Callable[[], float] = time.time
    ):
        self.path, self.zone, self._clock = data_dir / "reminders.json", zone, clock
        self.arm: Callable[[float], Awaitable[None]] | None = None  # pone el despertador; sin él no hay recordatorios
        self._delivering = asyncio.Lock()
        self.reload()

    def reload(self) -> None:
        raw = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        self._items = {rid: Reminder(**item) for rid, item in raw.get("items", {}).items()}
        self._armed: float = raw.get("armed", 0)

    def _save(self) -> None:
        items = {rid: asdict(item) for rid, item in self._items.items()}
        write_private(self.path, json.dumps({"items": items, "armed": self._armed}, indent=2, ensure_ascii=False))

    def of(self, chat_id: int) -> dict[str, Reminder]:
        return dict(sorted(((r, i) for r, i in self._items.items() if i.chat_id == chat_id), key=lambda x: x[1].next))

    def add(self, item: Reminder) -> str:
        item.check()
        if item.repeats:
            item.next = item.after(self._clock(), self.zone(item.chat_id))
        elif item.next <= self._clock():
            raise ValueError(f"Esa hora ya pasó. Ahora es {now_text(self.zone(item.chat_id), self._clock())}.")
        if len(self.of(item.chat_id)) >= MAX_PER_CHAT:
            raise ValueError(f"Ya hay {MAX_PER_CHAT} recordatorios en este chat. Borra alguno antes.")
        rid = secrets.token_hex(3)
        self._items[rid] = item
        self._save()
        return rid

    def remove(self, rid: str, chat_id: int) -> Reminder | None:
        if rid not in self.of(chat_id):
            return None
        item = self._items.pop(rid)
        self._save()
        return item

    def forget_chat(self, chat_id: int) -> None:
        if mine := self.of(chat_id):
            for rid in mine:
                del self._items[rid]
            self._save()

    def migrate(self, old: int, new: int) -> None:
        for item in self.of(old).values():
            item.chat_id = new
        self._save()

    def recalculate(self) -> None:
        """Tras cambiar la hora de un chat: «a las 9» pasa a ser las 9 de allí. Lo de una sola vez conserva su instante."""
        now = self._clock()
        for item in self._items.values():
            if (item.time or item.start) and item.next > now:
                item.next = item.after(now, self.zone(item.chat_id))
        self._save()

    async def rearm(self) -> None:
        """Asegura que hay un despertador para el próximo. Uno que sobre no molesta: al sonar no encuentra nada."""
        if self.arm is None or not self._items:
            return
        now = self._clock()
        target = min(min(item.next for item in self._items.values()), now + MAX_AHEAD_SECONDS)
        if now + 2 < self._armed <= target:
            return  # al sonar ese se pondrá el siguiente
        await self.arm(target)
        self._armed = target
        self._save()

    async def deliver(self, send: Callable[[str, Reminder], Awaitable[bool]]) -> None:
        """Envía lo que ya toca. `send` devuelve False si el chat ya no existe, y falla si hay que reintentar."""
        async with self._delivering:
            failed: TelegramError | None = None
            for rid, item in list(self._items.items()):
                now = self._clock()
                if item.next > now + 1:
                    continue
                try:
                    alive = await send(rid, item)
                except TelegramError as err:
                    failed = err
                    continue
                if alive and item.repeats:
                    item.next = item.after(max(now, item.next), self.zone(item.chat_id))  # puede sonar un instante antes de la hora
                else:
                    self._items.pop(rid, None)
                self._save()  # uno a uno: si algo se corta, no se repite lo ya enviado
            await self.rearm()
            if failed:
                raise failed


def cloud_alarm(queue: str, url: str, secret: str) -> Callable[[float], Awaitable[None]]:
    """Despertador con Cloud Tasks: llamará a /reminders a la hora indicada."""

    async def arm(when: float) -> None:
        moment = datetime.fromtimestamp(when, ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
        request = {"url": f"{url}/reminders", "httpMethod": "POST", "headers": {"x-cuvo-key": secret}}
        async with httpx.AsyncClient(timeout=15) as client:
            token = await client.get(
                "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
                headers={"Metadata-Flavor": "Google"},
            )
            token.raise_for_status()
            created = await client.post(
                f"https://cloudtasks.googleapis.com/v2/{queue}/tasks",
                headers={"Authorization": f"Bearer {token.json()['access_token']}"},
                json={"task": {"scheduleTime": moment, "httpRequest": request}},
            )
            created.raise_for_status()

    return arm


def local_alarm(ring: Callable[[], Awaitable[None]]) -> Callable[[float], Awaitable[None]]:
    """Despertador de una PC, donde el proceso sigue siempre en marcha."""
    current: list[asyncio.Task] = []

    async def wait(when: float) -> None:
        await asyncio.sleep(max(0, when - time.time()))
        current.clear()
        await ring()

    async def arm(when: float) -> None:
        if current:
            current.pop().cancel()
        current.append(asyncio.create_task(wait(when)))

    return arm
