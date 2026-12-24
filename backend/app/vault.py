"""Copia de proyectos, conversaciones y ajustes en un bucket: el disco de Cloud Run se borra en cada reinicio."""

import contextlib
import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import uuid
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from app.state import write_private

logger = logging.getLogger(__name__)

# Se regeneran con un comando y pesan demasiado para copiarlas en cada turno.
REBUILDABLE = ["node_modules", ".venv", "venv", "__pycache__", ".next", ".turbo", ".cache", ".pytest_cache"]


class Vault:
    """Sin `bucket` no hace nada: es el caso de una PC, cuyo disco ya es permanente."""

    def __init__(self, bucket: Path | None, data_dir: Path, workspace: Path):
        self.bucket, self._data, self._workspace = bucket, data_dir, workspace.expanduser().resolve()
        self._id = uuid.uuid4().hex
        self._seen: dict[str, str] = {}  # proyecto -> versión de la copia que hay en disco
        self._synced: dict[Path, str] = {}  # archivo -> contenido que ya está en el bucket
        self._saved: dict[Path, str] = {}  # copia -> huella de la carpeta que contiene
        self._saving: set[str] = set()
        self._lock = threading.RLock()  # ajustes
        self._project_locks: defaultdict[str, threading.RLock] = defaultdict(threading.RLock)
        self.on_reload: list[Callable[[], None]] = []

    # --- Ajustes e historial de grupos -------------------------------------------------

    def claim(self) -> bool:
        """Antes de leer o cambiar ajustes: los recarga si la última en escribirlos fue otra instancia.

        Cloud Run puede tener dos a la vez durante unos minutos, por ejemplo al desplegar. Devuelve si recargó.
        """
        if not self.bucket:
            return False
        leader = self.bucket / "leader"
        with self._lock:
            if leader.exists() and leader.read_text() == self._id:
                return False
            (self.bucket / "projects").mkdir(parents=True, exist_ok=True)
            saved = self.bucket / "data"
            sources = {p.relative_to(saved): p for p in saved.rglob("*.json")} if saved.is_dir() else {}
            for path in self._data.rglob("*.json") if self._data.is_dir() else []:
                if path.relative_to(self._data) not in sources:
                    path.unlink()
            self._synced = {}
            for name, source in sources.items():
                target = self._data / name
                self._synced[target] = source.read_text("utf-8")
                write_private(target, self._synced[target])
            leader.write_text(self._id)
            for reload in self.on_reload:
                reload()
            return True

    def sync_data(self) -> None:
        """Sube los ajustes que hayan cambiado desde claim(). Si otra instancia escribió después, no la pisa."""
        if not self.bucket or not self._data.is_dir():
            return
        with self._lock:
            current = {p: p.read_text("utf-8") for p in self._data.rglob("*.json") if not p.name.startswith(".")}
            if current == self._synced or (self.bucket / "leader").read_text() != self._id:
                return
            for path, content in current.items():
                if self._synced.get(path) != content:
                    target = self.bucket / "data" / path.relative_to(self._data)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, "utf-8")
            for path in self._synced.keys() - current.keys():
                (self.bucket / "data" / path.relative_to(self._data)).unlink(missing_ok=True)
            self._synced = current

    # --- Proyectos ---------------------------------------------------------------------

    def projects(self) -> list[str]:
        return [p.name.removesuffix(".tar.gz") for p in (self.bucket / "projects").glob("*.tar.gz")] if self.bucket else []

    def _paths(self, project: str) -> tuple[Path, Path]:
        assert self.bucket
        return self.bucket / "projects" / f"{project}.tar.gz", self.bucket / "projects" / f"{project}.version"

    def _conversations(self, project: str) -> Path:
        """Carpeta donde Claude Code guarda las conversaciones de ese directorio."""
        config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        return config / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(self._workspace / project))

    def save(self, project: str) -> None:
        """Sube lo que haya cambiado: la conversación casi siempre, el proyecto solo si se tocó algún archivo.

        No usa el candado de los ajustes: copiar un proyecto grande tarda minutos y no debe frenar los mensajes.
        """
        folder = self._workspace / project
        if not self.bucket or not folder.is_dir():
            return
        archive, version = self._paths(project)
        with self._project_locks[project]:
            self._saving.add(project)
            try:
                # Primero la conversación, que pesa poco: si algo se corta, al menos no se pierde.
                changed = self._upload(self._conversations(project), self._talk(project))
                changed = self._upload(folder, archive) or changed
                if changed:
                    self._seen[project] = uuid.uuid4().hex
                    version.write_text(self._seen[project])
            finally:
                self._saving.discard(project)

    def _talk(self, project: str) -> Path:
        assert self.bucket
        return self.bucket / "conversations" / f"{project}.tar.gz"

    def _upload(self, folder: Path, archive: Path) -> bool:
        if not folder.is_dir():
            return False
        current = _fingerprint(folder)  # antes de copiar: lo que cambie mientras tanto irá en la siguiente
        if self._saved.get(archive) == current and archive.exists():
            return False
        # En el disco de los proyectos: en Cloud Run /tmp es memoria, y una copia puede pesar más de 1 GB.
        with tempfile.TemporaryDirectory(prefix=".copia-", dir=self._workspace) as tmp:
            local = Path(tmp) / "copia.tar.gz"
            command = ["tar", "--use-compress-program=gzip -1", "-cf", str(local), "--ignore-failed-read", "--warning=no-file-changed"]
            command += [f"--exclude={name}" for name in REBUILDABLE]
            done = subprocess.run([*command, "-C", str(folder.parent), f"./{folder.name}"], check=False, capture_output=True, text=True)
            if done.returncode > 1:  # 1 = algún archivo cambió mientras se copiaba
                raise RuntimeError(f"No se pudo copiar {folder.name}: {done.stderr[-300:]}")
            archive.parent.mkdir(parents=True, exist_ok=True)
            # El objeto solo aparece en el bucket al cerrarlo: nunca queda una copia a medias.
            shutil.copyfile(local, archive)
        self._saved[archive] = current
        return True

    def refresh(self, project: str) -> bool:
        """Trae la copia si otra instancia guardó una más nueva. Devuelve si cambió el disco."""
        if not self.bucket or project in self._saving:  # si la estoy guardando, la buena es la mía
            return False
        archive, version = self._paths(project)
        with self._project_locks[project]:
            if not archive.exists():
                return False
            latest = version.read_text() if version.exists() else ""
            folder = self._workspace / project
            if folder.exists() and self._seen.get(project) == latest:
                return False
            self._workspace.mkdir(parents=True, exist_ok=True)
            conversations, talk = self._conversations(project), self._talk(project)
            with tempfile.TemporaryDirectory(prefix=".restaurar-", dir=self._workspace) as tmp:
                # Las copias antiguas llevan la conversación dentro; si hay una aparte, es más nueva y la sustituye.
                for source in (archive, talk):
                    if source.exists():
                        target = Path(tmp) / source.parent.name
                        target.mkdir()
                        subprocess.run(["tar", "-xzf", str(source), "-C", str(target)], check=True, capture_output=True)
                _replace(Path(tmp) / archive.parent.name / project, folder)
                for origin in (talk, archive):
                    if (restored := Path(tmp) / origin.parent.name / conversations.name).is_dir():
                        _replace(restored, conversations)
                        break
            self._saved[archive] = _fingerprint(folder)
            if talk.exists():
                self._saved[talk] = _fingerprint(conversations)
            self._seen[project] = latest
            return True


def _fingerprint(folder: Path) -> str:
    """Cambia si cambia cualquier archivo que se copie. Mira fechas y tamaños, no el contenido: es casi instantáneo."""
    digest = hashlib.sha256()
    for base, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in REBUILDABLE)
        for name in [*dirs, *sorted(files)]:
            path = os.path.join(base, name)
            with contextlib.suppress(FileNotFoundError):
                info = os.lstat(path)
                when = 0 if stat.S_ISDIR(info.st_mode) else info.st_mtime_ns
                size = 0 if stat.S_ISDIR(info.st_mode) else info.st_size
                digest.update(f"{os.path.relpath(path, folder)}\0{size}\0{when}\0{info.st_mode}\n".encode(errors="surrogateescape"))
    return digest.hexdigest()


def _replace(source: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(source, target)
