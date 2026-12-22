"""Capturas de una web con Chrome sin interfaz, servida solo mientras dura la captura."""

import asyncio
import shutil
import tempfile
import threading
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from app.claude.policy import isolated
from app.config import settings

DEVICES = {"mobile": (390, 844), "desktop": (1280, 800)}
BROWSERS = ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "brave")


def find_browser() -> str | None:
    return settings.CHROME_PATH or next((p for b in BROWSERS if (p := shutil.which(b))), None)


class _Handler(SimpleHTTPRequestHandler):
    """Sirve el proyecto, menos los archivos ocultos (.env, .git…) y lo que salga por enlaces."""

    def translate_path(self, path: str) -> str:
        root = Path(self.directory).resolve()
        parts = unquote(urlsplit(path).path).split("/")
        target = Path(super().translate_path(path))
        hidden = any(p.startswith(".") or p.endswith(".env") for p in parts)
        if hidden or not target.resolve().is_relative_to(root):
            return str(root / ".cuvo-no-existe")
        return str(target)

    def log_message(self, *_args) -> None:
        pass


@contextmanager
def _serve(directory: Path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(directory)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


async def capture(page: Path, device: str, output: Path, height: int | None = None) -> None:
    """Captura un HTML. La carpeta que lo contiene hace de raíz de la web."""
    browser = find_browser()
    if not browser:
        raise RuntimeError("No hay Chrome ni Chromium instalado. Configura CHROME_PATH.")
    width, default_height = DEVICES[device]
    height = min(max(height or default_height, 200), 6000)

    with _serve(page.parent) as base, tempfile.TemporaryDirectory(prefix="cuvo-chrome-") as profile:
        # Chrome maqueta a 500 px como mínimo aunque recorte la imagen: el iframe fuerza el ancho real.
        target = f"{base}/{quote(page.name)}"
        frame = Path(profile) / "frame.html"
        frame.write_text(
            f'<body style="margin:0;overflow:hidden"><iframe src="{target}" '
            f'style="border:0;display:block;width:{width}px;height:{height}px"></iframe>',
            "utf-8",
        )
        process = await asyncio.create_subprocess_exec(
            browser,
            "--headless=new",
            "--disable-dev-shm-usage",
            *([] if isolated() else ["--no-sandbox"]),  # Chrome necesita los mismos permisos que bwrap
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--force-device-scale-factor=2" if device == "mobile" else "--force-device-scale-factor=1",
            f"--user-data-dir={profile}/data",
            f"--window-size={width},{height}",
            "--virtual-time-budget=5000",
            f"--screenshot={output}",
            frame.as_uri(),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=45)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError("Chrome tardó demasiado en hacer la captura.") from None
    if not output.exists():
        raise RuntimeError(f"Chrome no generó la captura: {stderr.decode(errors='replace')[-300:]}")
