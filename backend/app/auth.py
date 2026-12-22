"""Autenticación por clave. Nada llega al agente sin pasar por aquí."""

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from enum import Enum

from app.state import StateStore

MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
TOUCH_SECONDS = 30  # para no escribir el estado con cada mensaje


class AuthResult(Enum):
    OK = "ok"
    DENIED = "denied"
    LOCKED = "locked"
    NOT_CONFIGURED = "not_configured"


def hash_key(key: str) -> str:
    # La clave la genera generate_key() con 256 bits de entropía, así que SHA-256 basta.
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key() -> str:
    return "cuvo_" + secrets.token_urlsafe(32)


class AuthManager:
    """La primera clave correcta vincula el bot a esa cuenta de Telegram.

    Desde entonces ninguna otra cuenta puede entrar, ni siquiera con la clave.
    La sesión sobrevive a los reinicios, porque Cloud Run apaga y enciende el bot cuando quiere.
    """

    def __init__(self, store: StateStore, idle_seconds: float, clock: Callable[[], float] = time.time):
        self._store = store
        self._idle = idle_seconds
        self._clock = clock
        self._failures: dict[int, tuple[int, float]] = {}

    def login(self, user_id: int, key: str) -> AuthResult:
        state = self._store.data
        if not state.key_hash:
            return AuthResult.NOT_CONFIGURED

        count, since = self._failures.get(user_id, (0, 0.0))
        if count >= MAX_FAILURES:
            if self._clock() - since < LOCKOUT_SECONDS:
                return AuthResult.LOCKED
            count = 0

        key_ok = hmac.compare_digest(hash_key(key), state.key_hash)
        owner_ok = state.owner_id is None or state.owner_id == user_id
        if not (key_ok and owner_ok):
            self._failures[user_id] = (count + 1, self._clock())
            return AuthResult.DENIED

        self._failures.pop(user_id, None)
        state.owner_id, state.last_seen = user_id, self._clock()
        self._store.save()
        return AuthResult.OK

    def is_authenticated(self, user_id: int) -> bool:
        state = self._store.data
        if state.last_seen is None or user_id != state.owner_id:
            return False
        return self._clock() - state.last_seen <= self._idle

    def touch(self, user_id: int) -> None:
        if self.is_authenticated(user_id) and self._clock() - self._store.data.last_seen >= TOUCH_SECONDS:
            self._store.data.last_seen = self._clock()
            self._store.save()

    def logout(self, user_id: int) -> None:
        if user_id == self._store.data.owner_id:
            self._store.data.last_seen = None
            self._store.save()
