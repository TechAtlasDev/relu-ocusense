"""Mantiene encendida la instancia de Cloud Run mientras haya trabajo.

Cloud Run quita la CPU, y puede apagar la instancia, cuando no atiende ninguna petición. Un agente trabaja
mucho después de responder al webhook, así que el bot mantiene abierta una petición a su propia URL.
"""

import asyncio
import hashlib
import hmac
import logging
import uuid
from collections.abc import AsyncIterator

import httpx

logger = logging.getLogger(__name__)

RENEW_SECONDS = 50 * 60  # Cloud Run corta cualquier petición a los 60 minutos
HEARTBEAT_SECONDS = 20
CONNECT_SECONDS = 20
RETRY_SECONDS = 3


def derive(token: str, purpose: str) -> str:
    """Secreto propio de cada uso, a partir del token del bot: no hay que configurar ninguno más."""
    return hmac.new(token.encode(), f"cuvo:{purpose}".encode(), hashlib.sha256).hexdigest()


class Superseded(Exception):
    """La petición llegó a otra instancia."""


class Awake:
    """Sin `url` no hace nada: es el caso de una PC."""

    def __init__(self, url: str = "", secret: str = ""):
        self._url, self._secret, self._instance = url, secret, uuid.uuid4().hex
        self._jobs = 0
        self._up = asyncio.Event()
        self._idle = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._holds: dict[str, asyncio.Event] = {}

    async def enter(self) -> None:
        self._jobs += 1
        if not self._url:
            return
        self._idle.clear()
        if self._task is None or self._task.done():
            self._up.clear()
            self._task = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self._up.wait(), CONNECT_SECONDS)
        except TimeoutError:
            logger.error("No pude mantener activa la instancia: Cloud Run podría pausar este trabajo")

    def leave(self) -> None:
        self._jobs -= 1
        if self._jobs == 0:
            self._idle.set()

    async def _run(self) -> None:
        # Puede llegar trabajo mientras se cierra la última petición: entonces se empieza otra vez.
        while self._jobs:
            async with httpx.AsyncClient(timeout=httpx.Timeout(CONNECT_SECONDS, read=HEARTBEAT_SECONDS * 3)) as client:
                await self._keep(client)

    async def _keep(self, client: httpx.AsyncClient) -> None:
        current: tuple[str, asyncio.Task] | None = None
        while self._jobs:
            opened, hold_id = asyncio.Event(), uuid.uuid4().hex
            fresh = asyncio.create_task(self._hold(client, hold_id, opened))
            idle = asyncio.create_task(self._idle.wait())
            ready = asyncio.create_task(opened.wait())
            await asyncio.wait({fresh, ready}, return_when=asyncio.FIRST_COMPLETED)
            if opened.is_set():
                if current:
                    self._release(current[0])  # la nueva ya está abierta: no hay hueco entre ambas
                current = (hold_id, fresh)
                self._up.set()
                await asyncio.wait({fresh, idle}, timeout=RENEW_SECONDS, return_when=asyncio.FIRST_COMPLETED)
            elif isinstance(error := fresh.exception(), Superseded):
                # Si hay una anterior abierta, basta con ella. Si no, se insiste hasta que llegue a esta instancia.
                waiting = {idle, current[1]} if current and not current[1].done() else {idle}
                timeout = RENEW_SECONDS if len(waiting) == 2 else 0.5
                await asyncio.wait(waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            else:
                logger.warning("No pude abrir la petición que me mantiene activo: %r", error)
                await asyncio.wait({idle}, timeout=RETRY_SECONDS)
            idle.cancel()
            ready.cancel()
        self._up.clear()
        if current:
            self._release(current[0])
            await asyncio.wait({current[1]}, timeout=5)
            current[1].cancel()

    async def _hold(self, client: httpx.AsyncClient, hold_id: str, opened: asyncio.Event) -> None:
        headers = {"x-cuvo-key": self._secret, "x-cuvo-instance": self._instance, "x-cuvo-hold": hold_id}
        async with client.stream("GET", f"{self._url}/awake", headers=headers) as response:
            if response.status_code == 409:
                raise Superseded
            response.raise_for_status()
            async for _ in response.aiter_raw():
                opened.set()

    def _release(self, hold_id: str) -> None:
        if event := self._holds.get(hold_id):
            event.set()

    # --- Lado servidor -------------------------------------------------------------------

    def check(self, headers) -> int:
        """Código HTTP con el que responder a una petición /awake."""
        if not hmac.compare_digest(headers.get("x-cuvo-key", "").encode(), self._secret.encode()):
            return 403
        return 200 if headers.get("x-cuvo-instance") == self._instance else 409

    async def serve(self, hold_id: str) -> AsyncIterator[bytes]:
        done = self._holds[hold_id] = asyncio.Event()
        try:
            while not done.is_set() and self._jobs:
                yield b"."
                try:
                    await asyncio.wait_for(done.wait(), HEARTBEAT_SECONDS)
                except TimeoutError:
                    pass
        finally:
            self._holds.pop(hold_id, None)
