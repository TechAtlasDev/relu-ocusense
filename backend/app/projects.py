"""Carpetas de proyecto dentro del espacio de trabajo."""

import re
import subprocess
import unicodedata
from pathlib import Path

from app.vault import Vault

INBOX = ".cuvo/recibidos"
GITIGNORE = [".env", ".env.*", "*.env", "!.env.example", ".cuvo/", "node_modules/"]


def slugify(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:48].strip("-")


class Projects:
    def __init__(self, root: Path, vault: Vault | None = None):
        self.root = root.expanduser().resolve()
        self.vault = vault or Vault(None, root, root)

    def path(self, name: str) -> Path:
        if not name or slugify(name) != name:
            raise ValueError(f"Nombre de proyecto inválido: {name!r}")
        return self.root / name

    def list(self) -> list[str]:
        found = self.root.iterdir() if self.root.is_dir() else []
        dirs = [d for d in found if d.is_dir() and not d.is_symlink() and slugify(d.name) == d.name]
        names = [d.name for d in sorted(dirs, key=lambda d: d.stat().st_mtime, reverse=True)]
        return names + sorted(set(self.vault.projects()) - set(names))

    def ensure(self, name: str) -> Path:
        """Crea el proyecto si no existe, con git y los secretos ya ignorados."""
        path = self.path(name)
        created = not path.exists() and not self.vault.refresh(name)
        path.mkdir(parents=True, exist_ok=True)
        if not (path / ".git").exists():
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True, capture_output=True)
        self.protect_secrets(path)
        if created:
            self.vault.save(name)
        return path

    @staticmethod
    def protect_secrets(path: Path) -> None:
        gitignore = path / ".gitignore"
        current = gitignore.read_text("utf-8") if gitignore.exists() else ""
        lines = {line.strip() for line in current.splitlines()}
        missing = [rule for rule in GITIGNORE if rule not in lines]
        if missing:
            prefix = current if not current or current.endswith("\n") else current + "\n"
            gitignore.write_text(prefix + "\n".join(missing) + "\n", "utf-8")


def inside(root: Path, candidate: str | Path) -> Path | None:
    """Ruta real de `candidate` si queda dentro de `root`, siguiendo enlaces simbólicos."""
    root = root.resolve()
    full = (root / Path(candidate).expanduser()).resolve()
    return full if full.is_relative_to(root) else None


def is_env_file(name: str) -> bool:
    """`.env`, `.env.local`, `prod.env`… pero no las plantillas sin secretos."""
    name = name.lower()
    if name.endswith((".example", ".sample", ".template")):
        return False
    return name == ".env" or name.startswith(".env.") or name.endswith(".env")
