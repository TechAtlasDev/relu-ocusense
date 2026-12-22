import logging
import os

from app import cloud

if __name__ == "__main__" and os.environ.get("K_SERVICE"):  # la define Cloud Run
    cloud.hide_secrets()  # antes de importar app.config, que los lee

from app.config import UPDATES, settings
from app.state import StateStore, acquire_lock
from app.telegram.bot import create_app


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=settings.LOG_LEVEL.upper())
    # httpx registra las URL completas, y las de Telegram llevan el token.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)

    if not settings.TELEGRAM_BOT_TOKEN.get_secret_value():
        raise SystemExit("Falta TELEGRAM_BOT_TOKEN")
    if settings.WEBHOOK_URL:
        cloud.serve(settings)
        return
    _lock = acquire_lock(settings.DATA_DIR)
    store = StateStore(settings.DATA_DIR)
    if not store.data.key_hash:
        raise SystemExit("Aún no hay clave de acceso. Genérala con: make key")
    create_app(store).run_polling(allowed_updates=UPDATES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
