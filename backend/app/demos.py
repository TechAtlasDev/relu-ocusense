"""Demos públicas de los proyectos, servidas por el propio bot en /demo/<código>/.

Cada demo es un zip en el bucket: sigue disponible aunque la instancia se apague, y se retira borrando un archivo.
"""

import mimetypes
import re
import tempfile
import threading
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from app import envfile
from app.awake import derive
from app.config import settings
from app.projects import is_env_file

MAX_FILES = 3000
MAX_BYTES = 50 * 1024 * 1024
MIN_SECRET_LENGTH = 8
# Estas variables están hechas para acabar en el navegador.
PUBLIC_PREFIXES = ("VITE_", "PUBLIC_", "NEXT_PUBLIC_", "REACT_APP_")
_ABSOLUTE_LINK = re.compile(rb"""<(?:script|link|img|a|source|video)\b[^>]*?\b(?:src|href)=["']?(/(?!/)[^"'\s>]*)""", re.IGNORECASE)
_CODE = re.compile(r"[0-9a-f]{24}")


class Demos:
    def __init__(self, folder: Path, base_url: str, token: str):
        self._folder, self._url, self._token = folder, base_url.rstrip("/"), token
        self._open: dict[str, tuple[tuple[int, int], zipfile.ZipFile]] = {}
        self._lock = threading.Lock()

    def _code(self, project: str) -> str:
        # Siempre el mismo para un proyecto, y nadie puede deducirlo sin el token del bot.
        return derive(self._token, f"demo:{project}")[:24]

    def _archive(self, code: str) -> Path:
        return self._folder / f"{code}.zip"

    def url(self, project: str) -> str | None:
        code = self._code(project)
        return f"{self._url}/demo/{code}/" if self._archive(code).exists() else None

    def remove(self, project: str) -> bool:
        archive = self._archive(self._code(project))
        existed = archive.exists()
        archive.unlink(missing_ok=True)
        return existed

    def publish(self, project: Path, folder: Path) -> str:
        """Publica `folder`, que debe estar dentro de `project`. Lanza ValueError si no conviene publicarla."""
        files = _collect(folder)
        _check(project, folder, files)
        self._folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile() as tmp:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as bundle:
                for file in files:
                    bundle.write(file, file.relative_to(folder).as_posix())
            tmp.seek(0)
            # El objeto aparece completo al cerrarlo: quien visite la demo nunca ve una a medias.
            self._archive(self._code(project.name)).write_bytes(tmp.read())
        return self.url(project.name) or ""

    def read(self, code: str, path: str) -> tuple[bytes, str] | None:
        """Contenido y tipo de un archivo publicado, o None si no existe."""
        if not _CODE.fullmatch(code):
            return None
        path = path.strip("/")
        with self._lock:
            bundle = self._bundle(code)
            if bundle is None:
                return None
            for name in (path, f"{path}/index.html".lstrip("/"), f"{path}.html"):
                try:
                    content = bundle.read(name)
                except KeyError:
                    continue
                kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
                return content, f"{kind}; charset=utf-8" if kind.startswith("text/") else kind
        return None

    def _bundle(self, code: str) -> zipfile.ZipFile | None:
        try:
            info = self._archive(code).stat()
        except FileNotFoundError:
            self._open.pop(code, None)
            return None
        version = (info.st_mtime_ns, info.st_size)
        if code not in self._open or self._open[code][0] != version:
            if len(self._open) >= 5:
                self._open.pop(next(iter(self._open)))
            copy = tempfile.TemporaryFile()  # noqa: SIM115  (se cierra con el zip que la usa)
            copy.write(self._archive(code).read_bytes())
            self._open[code] = version, zipfile.ZipFile(copy)
        return self._open[code][1]


def _collect(folder: Path) -> list[Path]:
    root = folder.resolve()
    files, total = [], 0
    for path in sorted(folder.rglob("*")):
        parts = path.relative_to(folder).parts
        if any(p.startswith(".") or p == "node_modules" or is_env_file(p) for p in parts):
            continue
        if not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        files.append(path)
        total += path.stat().st_size
        if len(files) > MAX_FILES or total > MAX_BYTES:
            raise ValueError(f"La demo supera {MAX_FILES} archivos o {MAX_BYTES // 1024**2} MB. Publica solo la carpeta compilada.")
    return files


def _check(project: Path, folder: Path, files: list[Path]) -> None:
    if folder / "index.html" not in files:
        raise ValueError("Esa carpeta no tiene index.html.")
    if folder / "package.json" in files:
        raise ValueError("Esa carpeta es el código fuente. Compila la app y publica el resultado, por ejemplo dist.")
    secrets = {}
    for env in project.glob(".env*"):
        if env.is_file() and is_env_file(env.name):
            for name, line in envfile.parse(env.read_text("utf-8", "replace")).items():
                value = line.partition("=")[2].strip().strip("'\"")
                if len(value) >= MIN_SECRET_LENGTH and not name.startswith(PUBLIC_PREFIXES):
                    secrets[name] = value.encode()
    for file in files:
        content = file.read_bytes()
        shown = file.relative_to(folder)
        for name, value in secrets.items():
            if value in content:
                raise ValueError(f"{shown} contiene el valor secreto de {name}. Quítalo del código que va al navegador.")
        if file.suffix in (".html", ".htm") and (link := _ABSOLUTE_LINK.search(content)):
            raise ValueError(
                f"{shown} usa la ruta absoluta {link.group(1).decode(errors='replace')}, que no funciona en una demo. "
                "Usa rutas relativas; con Vite, compila con `vite build --base=./`."
            )


def clean_path(raw: str) -> str | None:
    """Ruta pedida por un navegador, o None si intenta salirse o ver archivos ocultos."""
    parts = PurePosixPath(unquote(raw)).parts
    return None if any(p.startswith(".") for p in parts) else "/".join(parts)


def configured() -> Demos | None:
    """Solo hay demos en la nube: una PC no tiene dirección pública."""
    if not (settings.WEBHOOK_URL and settings.BACKUP_DIR):
        return None
    return Demos(settings.BACKUP_DIR / "demos", settings.WEBHOOK_URL, settings.TELEGRAM_BOT_TOKEN.get_secret_value())
