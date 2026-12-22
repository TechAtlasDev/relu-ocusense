"""Herramientas propias del agente. Corren en el proceso del bot, así que validan todo lo que reciben."""

import asyncio
import base64
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import cloudinary.uploader
from claude_agent_sdk import create_sdk_mcp_server, tool

from app import demos
from app.claude.screenshot import DEVICES, capture
from app.config import settings
from app.projects import inside, is_env_file

SERVER = "cuvo"
MEDIA = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".svg", ".mp4", ".webm", ".mov"}
MAX_SEND_BYTES = 50 * 1024 * 1024  # límite de Telegram para bots


@dataclass
class ToolHost:
    """Lo que las herramientas necesitan del chat."""

    project: Path
    send_file: Callable[[Path, str], Awaitable[None]]
    confirm: Callable[[str], Awaitable[bool]]
    tell: Callable[[str], Awaitable[None]]


def _text(message: str, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "is_error": error}


def _project_file(host: ToolHost, raw: str) -> Path:
    path = inside(host.project, raw)
    if path is None or not path.is_file():
        raise ValueError(f"{raw} no existe dentro del proyecto.")
    if is_env_file(path.name) or ".git" in path.relative_to(host.project.resolve()).parts:
        raise ValueError(f"{raw} está protegido.")
    return path


def cloudinary_credentials() -> dict[str, str] | None:
    if not settings.CLOUDINARY_URL:
        return None
    url = urlsplit(settings.CLOUDINARY_URL.get_secret_value())
    if url.scheme != "cloudinary" or not (url.username and url.password and url.hostname):
        raise ValueError("CLOUDINARY_URL debe tener la forma cloudinary://api_key:api_secret@cloud_name")
    # hostname pasa a minúsculas; el nombre de la nube distingue mayúsculas.
    cloud = url.netloc.rsplit("@", 1)[1]
    return {"cloud_name": cloud, "api_key": unquote(url.username), "api_secret": unquote(url.password)}


async def _run(*args: str, cwd: Path) -> str:
    process = await asyncio.create_subprocess_exec(
        *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    output, _ = await asyncio.wait_for(process.communicate(), timeout=120)
    text = output.decode(errors="replace").strip()
    if process.returncode:
        raise RuntimeError(text[-800:] or f"{args[0]} terminó con código {process.returncode}")
    return text


def build(host: ToolHost) -> tuple[Any, list[str]]:
    """Devuelve el servidor MCP del proyecto y los nombres de sus herramientas."""

    @tool("tell_user", "Escribe al usuario en el chat mientras trabajas: qué entendiste, qué haces, por qué o qué encontraste. "
          "No espera respuesta ni sustituye a tu mensaje final.", {"message": str})
    async def tell_user(args: dict[str, Any]) -> dict[str, Any]:
        await host.tell(args["message"])
        return _text("Dicho.")

    @tool("send_file", "Envía un archivo del proyecto al usuario por Telegram. Las imágenes se ven en el chat.",
          {"path": str, "caption": str})
    async def send_file(args: dict[str, Any]) -> dict[str, Any]:
        path = _project_file(host, args["path"])
        if path.stat().st_size > MAX_SEND_BYTES:
            return _text("El archivo supera los 50 MB que admite Telegram.", error=True)
        await host.send_file(path, args.get("caption", ""))
        return _text("Enviado.")

    @tool(
        "screenshot",
        "Captura una página HTML del proyecto (por ejemplo index.html o dist/index.html) y te la muestra. "
        "La carpeta del archivo hace de raíz de la web. Con send=true también se envía al usuario.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "device": {"type": "string", "enum": list(DEVICES)},
                "height": {"type": "integer", "description": "Alto en px, hasta 6000, para ver más página."},
                "send": {"type": "boolean"},
            },
            "required": ["path", "device"],
        },
    )
    async def screenshot(args: dict[str, Any]) -> dict[str, Any]:
        page = _project_file(host, args["path"])
        if page.suffix.lower() not in (".html", ".htm"):
            return _text("Solo puedo capturar archivos HTML.", error=True)
        folder = host.project / ".cuvo" / "capturas"
        folder.mkdir(parents=True, exist_ok=True)
        output = folder / f"{args['device']}-{uuid.uuid4().hex[:8]}.png"
        await capture(page, args["device"], output, args.get("height"))
        if args.get("send"):
            await host.send_file(output, "📱 Móvil" if args["device"] == "mobile" else "🖥 Escritorio")
        image = base64.b64encode(output.read_bytes()).decode()
        return {"content": [{"type": "image", "data": image, "mimeType": "image/png"}]}

    @tool(
        "create_github_repo",
        "Crea un repositorio en el GitHub del usuario a partir del proyecto y sube los commits. "
        "Necesita al menos un commit. El usuario lo confirma antes.",
        {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "description": {"type": "string"},
                "public": {"type": "boolean", "description": "Solo si el usuario lo ha pedido."},
            },
            "required": ["name"],
        },
    )
    async def create_github_repo(args: dict[str, Any]) -> dict[str, Any]:
        name = args["name"]
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}", name):
            return _text("Nombre de repositorio inválido.", error=True)
        try:
            await _run("git", "rev-parse", "--verify", "HEAD", cwd=host.project)
        except RuntimeError:
            return _text("El proyecto aún no tiene commits. Haz uno primero.", error=True)
        # Todo el historial, no solo el último commit: es lo que se va a subir.
        history = await _run("git", "log", "--all", "--name-only", "--format=", cwd=host.project)
        if leaked := sorted({f for f in history.splitlines() if f and is_env_file(Path(f).name)}):
            return _text(f"No lo subo: el historial de git contiene {', '.join(leaked)}.", error=True)
        visibility = "public" if args.get("public") else "private"
        label = "PÚBLICO 🌍" if visibility == "public" else "privado 🔒"
        if not await host.confirm(f"Crear el repositorio {label} «{name}» en GitHub y subir este proyecto"):
            return _text("El usuario no lo ha autorizado.", error=True)
        output = await _run(
            "gh", "repo", "create", name, f"--{visibility}", "--source=.", "--push",
            f"--description={args.get('description', '')}", cwd=host.project,
        )
        return _text(output)

    tools = [tell_user, send_file, screenshot, create_github_repo]

    if credentials := cloudinary_credentials():

        @tool(
            "upload_to_cloudinary",
            "Sube una imagen o un vídeo del proyecto a Cloudinary y devuelve su URL pública optimizada.",
            {"path": str},
        )
        async def upload_to_cloudinary(args: dict[str, Any]) -> dict[str, Any]:
            path = _project_file(host, args["path"])
            if path.suffix.lower() not in MEDIA:
                return _text("Solo se pueden subir imágenes y vídeos.", error=True)
            result = await asyncio.to_thread(
                cloudinary.uploader.upload,
                str(path),
                folder=f"cuvo/{host.project.name}",
                resource_type="auto",
                use_filename=True,
                unique_filename=True,
                **credentials,
            )
            url = result["secure_url"]
            return _text(f"Optimizada: {url.replace('/upload/', '/upload/f_auto,q_auto/', 1)}\nOriginal: {url}")

        tools.append(upload_to_cloudinary)

    if site := demos.configured():

        @tool(
            "publish_demo",
            "Publica una carpeta del proyecto con index.html (por ejemplo dist) en un enlace público y permanente, "
            "o actualiza la que ya hay en ese mismo enlace. La primera vez el usuario lo confirma.",
            {"folder": str},
        )
        async def publish_demo(args: dict[str, Any]) -> dict[str, Any]:
            folder = inside(host.project, args["folder"])
            if folder is None or not folder.is_dir():
                return _text("Esa carpeta no existe dentro del proyecto.", error=True)
            project = host.project.resolve()
            if not await asyncio.to_thread(site.url, project.name):
                question = f"Publicar una demo de «{project.name}» que podrá ver cualquiera que tenga el enlace"
                if not await host.confirm(question):
                    return _text("El usuario no lo ha autorizado.", error=True)
            try:
                return _text(await asyncio.to_thread(site.publish, project, folder))
            except ValueError as err:
                return _text(str(err), error=True)

        @tool("remove_demo", "Retira la demo pública de este proyecto. Su enlace deja de funcionar.", {})
        async def remove_demo(_args: dict[str, Any]) -> dict[str, Any]:
            removed = await asyncio.to_thread(site.remove, host.project.resolve().name)
            return _text("Demo retirada." if removed else "Este proyecto no tiene ninguna demo.")

        tools += [publish_demo, remove_demo]

    server = create_sdk_mcp_server(name=SERVER, tools=tools)
    return server, [f"mcp__{SERVER}__{t.name}" for t in tools]
