"""CuVo en Cloud Run: recibe a Telegram por webhook."""

import asyncio
import contextlib
import hmac
import logging
import os
import sys
from collections import deque
from pathlib import Path

ENV_FILE = Path.home() / ".config" / "cuvo" / "env"
SECRETS = (
    "TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLOUDINARY_URL", "ACCESS_KEY_HASH",
)
logger = logging.getLogger(__name__)


def hide_secrets() -> None:
    """Pasa los secretos del entorno a un archivo privado y reinicia el proceso sin ellos.

    Si no, cualquier comando del agente los heredaría o los leería en /proc.
    """
    if not (found := {name: value for name in SECRETS if (value := os.environ.pop(name, ""))}):
        return
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    ENV_FILE.touch(mode=0o600)
    ENV_FILE.write_text("".join(f"{name}='{value}'\n" for name, value in found.items()))
    os.environ["CUVO_ENV_FILE"] = str(ENV_FILE)
    os.execv(sys.executable, [sys.executable, *sys.argv])


def adopt_key(store, key_hash: str) -> None:
    """La clave llega como hash. Si cambia, hay que volver a vincular la cuenta de Telegram."""
    if key_hash and key_hash != store.data.key_hash:
        store.data.key_hash, store.data.owner_id, store.data.last_seen = key_hash, None, None
        store.data.accounts.clear()
        store.save()


def build_server(app, vault, awake, url: str):
    import httpx
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import PlainTextResponse, Response, StreamingResponse
    from starlette.routing import Route
    from telegram import Update
    from telegram.error import TelegramError

    from app import demos
    from app.awake import derive
    from app.config import UPDATES
    from app.telegram.bot import set_public_commands

    secret = derive(app.bot.token, "webhook")
    one_at_a_time = asyncio.Lock()
    seen: deque[int] = deque(maxlen=200)
    site = demos.configured()

    async def webhook(request: Request) -> Response:
        given = request.headers.get("x-telegram-bot-api-secret-token", "")
        if not hmac.compare_digest(given.encode(), secret.encode()):
            return Response(status_code=403)
        update = Update.de_json(await request.json(), app.bot)
        async with one_at_a_time:
            if update.update_id not in seen:  # Telegram reenvía lo que tarda en contestarse
                seen.append(update.update_id)
                await asyncio.to_thread(vault.claim)
                await app.process_update(update)
                try:  # de paso, por si algún despertador se perdió
                    await app.bot_data["cuvo"].ring()
                except (TelegramError, httpx.HTTPError):
                    logger.exception("No se pudieron revisar los recordatorios")
                await asyncio.to_thread(vault.sync_data)
        return Response()

    async def stay_awake(request: Request) -> Response:
        if (status := awake.check(request.headers)) != 200:
            return Response(status_code=status)
        return StreamingResponse(awake.serve(request.headers.get("x-cuvo-hold", "")), media_type="application/octet-stream")

    async def reminders(request: Request) -> Response:
        given = request.headers.get("x-cuvo-key", "")
        if not hmac.compare_digest(given.encode(), derive(app.bot.token, "reminders").encode()):
            return Response(status_code=403)
        async with one_at_a_time:
            await asyncio.to_thread(vault.claim)
            try:
                await app.bot_data["cuvo"].ring()
            except (TelegramError, httpx.HTTPError):
                logger.exception("Algún recordatorio no salió; Cloud Tasks lo reintentará")
                return Response(status_code=503)
            finally:
                await asyncio.to_thread(vault.sync_data)
        return Response()

    async def demo(request: Request) -> Response:
        path = demos.clean_path(request.path_params["path"])
        found = await asyncio.to_thread(site.read, request.path_params["code"], path) if site and path is not None else None
        headers = {"x-content-type-options": "nosniff", "x-robots-tag": "noindex", "cache-control": "no-cache"}
        if found is None:
            return PlainTextResponse("Esta demo no existe o ya se retiró.", 404, headers)
        return Response(found[0], media_type=found[1], headers=headers)

    async def health(_request: Request) -> Response:
        return PlainTextResponse("ok")

    @contextlib.asynccontextmanager
    async def lifespan(_server):
        await app.initialize()
        await app.start()
        await set_public_commands(app)
        await app.bot.set_webhook(f"{url}/telegram", secret_token=secret, allowed_updates=UPDATES, max_connections=1)
        logger.info("CuVo escucha en %s", url)
        yield
        await app.bot_data["cuvo"].close(restarting=True)
        await asyncio.to_thread(vault.sync_data)
        await app.stop()
        await app.shutdown()

    routes = [
        Route("/", health), Route("/health", health), Route("/awake", stay_awake),
        Route("/telegram", webhook, methods=["POST"]),
        Route("/reminders", reminders, methods=["POST"]),
        Route("/demo/{code}/{path:path}", demo),
    ]
    return Starlette(routes=routes, lifespan=lifespan)


def serve(settings) -> None:
    import uvicorn

    from app.awake import Awake, derive
    from app.claude.policy import isolated
    from app.reminders import cloud_alarm
    from app.state import StateStore
    from app.telegram.bot import create_app
    from app.vault import Vault

    vault = Vault(settings.BACKUP_DIR, settings.DATA_DIR, settings.WORKSPACE_DIR)
    vault.claim()
    store = StateStore(settings.DATA_DIR)
    adopt_key(store, settings.ACCESS_KEY_HASH)
    if not store.data.key_hash:
        raise SystemExit("Falta el secreto ACCESS_KEY_HASH. Guárdalo con deploy/set-secrets.sh")
    logger.info("Aislamiento de comandos: %s", "activo" if isolated() else "NO disponible, pediré permiso para cada uno")

    url = settings.WEBHOOK_URL.rstrip("/")
    token = settings.TELEGRAM_BOT_TOKEN.get_secret_value()

    async def main() -> None:
        awake = Awake(url, derive(token, "awake"))
        app = create_app(store, vault, awake)
        if settings.TASKS_QUEUE:
            app.bot_data["cuvo"].reminders.arm = cloud_alarm(settings.TASKS_QUEUE, url, derive(token, "reminders"))
        server = build_server(app, vault, awake, url)
        # Cloud Run da 10 segundos entre el aviso de apagado y el corte.
        config = uvicorn.Config(server, host="0.0.0.0", port=settings.PORT, timeout_graceful_shutdown=1, access_log=False)
        await uvicorn.Server(config).serve()

    asyncio.run(main())
