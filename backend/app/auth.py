"""Autenticación por clave. Nada llega al agente sin pasar por aquí."""

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from enum import Enum

from app.state import Account, StateStore

MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
REQUEST_SECONDS = 60 * 60  # lo que el dueño tiene para aprobar otra cuenta
TOUCH_SECONDS = 30  # para no escribir el estado con cada mensaje


class AuthResult(Enum):
    OK = "ok"
    PENDING = "pending"
    DENIED = "denied"
    LOCKED = "locked"
    NOT_CONFIGURED = "not_configured"


def hash_key(key: str) -> str:
    # La clave la genera generate_key() con 256 bits de entropía, así que SHA-256 basta.
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key() -> str:
    return "cuvo_" + secrets.token_urlsafe(32)


class AuthManager:
    """La primera clave correcta vincula el bot a esa cuenta de Telegram: el dueño.

    Cualquier otra necesita la clave y, además, que el dueño la apruebe. Una vez dentro manda igual que él,
    pero solo él aprueba y retira cuentas.
    La sesión sobrevive a los reinicios, porque Cloud Run apaga y enciende el bot cuando quiere.
    """

    def __init__(self, store: StateStore, idle_seconds: float, clock: Callable[[], float] = time.time):
        self._store = store
        self._idle = idle_seconds
        self._clock = clock
        self._failures: dict[int, tuple[int, float]] = {}

    def login(self, user_id: int, key: str, name: str = "") -> AuthResult:
        state = self._store.data
        if not state.key_hash:
            return AuthResult.NOT_CONFIGURED

        count, since = self._failures.get(user_id, (0, 0.0))
        if count >= MAX_FAILURES:
            if self._clock() - since < LOCKOUT_SECONDS:
                return AuthResult.LOCKED
            count = 0

        key_ok = hmac.compare_digest(hash_key(key), state.key_hash)
        if key_ok and (state.owner_id is None or self.is_trusted(user_id)):
            self._failures.pop(user_id, None)
            state.owner_id = state.owner_id or user_id
            self._set_last_seen(user_id, self._clock())
            return AuthResult.OK

        # Pedir acceso también cuenta como intento: nadie puede llenar al dueño de avisos.
        self._failures[user_id] = (count + 1, self._clock())
        if not key_ok:
            return AuthResult.DENIED
        state.accounts[str(user_id)] = Account(name, self._clock())
        self._store.save()
        return AuthResult.PENDING

    def is_owner(self, user_id: int) -> bool:
        return self._store.data.owner_id is not None and user_id == self._store.data.owner_id

    def is_trusted(self, user_id: int) -> bool:
        """El dueño o una cuenta que aprobó, tenga o no la sesión abierta."""
        account = self._store.data.accounts.get(str(user_id))
        return self.is_owner(user_id) or bool(account and account.approved)

    def approve(self, user_id: int) -> Account | None:
        """Acepta una petición reciente y abre su sesión: ya demostró tener la clave."""
        account = self._store.data.accounts.get(str(user_id))
        if not account or account.approved or self._clock() - account.asked_at > REQUEST_SECONDS:
            return None
        account.approved = True
        self._failures.pop(user_id, None)
        self._set_last_seen(user_id, self._clock())
        return account

    def remove(self, user_id: int) -> Account | None:
        """Rechaza una petición o retira una cuenta aprobada."""
        account = self._store.data.accounts.pop(str(user_id), None)
        if account:
            self._store.save()
        return account

    def approved(self) -> dict[int, Account]:
        return {int(user_id): a for user_id, a in self._store.data.accounts.items() if a.approved}

    def _last_seen(self, user_id: int) -> float | None:
        if not self.is_trusted(user_id):
            return None
        return self._store.data.last_seen if self.is_owner(user_id) else self._store.data.accounts[str(user_id)].last_seen

    def _set_last_seen(self, user_id: int, when: float | None) -> None:
        if self.is_owner(user_id):
            self._store.data.last_seen = when
        else:
            self._store.data.accounts[str(user_id)].last_seen = when
        self._store.save()

    def is_authenticated(self, user_id: int) -> bool:
        last_seen = self._last_seen(user_id)
        return last_seen is not None and self._clock() - last_seen <= self._idle

    def anyone_inside(self) -> bool:
        return any(self.is_authenticated(user_id) for user_id in (self._store.data.owner_id, *self.approved()) if user_id)

    def touch(self, user_id: int) -> None:
        if self.is_authenticated(user_id) and self._clock() - self._last_seen(user_id) >= TOUCH_SECONDS:
            self._set_last_seen(user_id, self._clock())

    def logout(self, user_id: int) -> None:
        if self.is_trusted(user_id):
            self._set_last_seen(user_id, None)
