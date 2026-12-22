"""Administración: python -m app.cli keygen | reset-owner"""

import argparse

from app.auth import generate_key, hash_key
from app.config import settings
from app.state import StateStore, acquire_lock


def main() -> None:
    parser = argparse.ArgumentParser(prog="cuvo")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("keygen", help="Genera una clave de acceso nueva e invalida la anterior")
    sub.add_parser("reset-owner", help="Desvincula la cuenta de Telegram actual")
    args = parser.parse_args()

    _lock = acquire_lock(settings.DATA_DIR)
    store = StateStore(settings.DATA_DIR)
    store.data.last_seen = None
    store.data.accounts.clear()
    if args.command == "keygen":
        key = generate_key()
        store.data.key_hash = hash_key(key)
        store.save()
        print(f"\nTu clave de acceso (no se vuelve a mostrar):\n\n  {key}\n")
        print("En Telegram envía /auth y después la clave.")
    else:
        store.data.owner_id = None
        store.save()
        print("Listo: la próxima cuenta que use la clave quedará vinculada.")


if __name__ == "__main__":
    main()
