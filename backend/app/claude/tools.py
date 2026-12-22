"""Herramientas propias del agente. Corren en el proceso del bot, así que validan todo lo que reciben."""

import asyncio
import base64
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

import cloudinary.uploader
from claude_agent_sdk import create_sdk_mcp_server, tool

from app import demos, envfile
from app.claude.screenshot import DEVICES, capture
from app.clock import find_zone, now_text, place
from app.config import settings
from app.memory import GLOBAL, Memory, Skill
from app.projects import inside, is_env_file
from app.reminders import DAYS, Reminder, Reminders

SERVER = "cuvo"
MEDIA = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".svg", ".mp4", ".webm", ".mov"}
MAX_SEND_BYTES = 50 * 1024 * 1024  # límite de Telegram para bots


@dataclass
class ToolHost:
    """Lo que las herramientas necesitan del chat."""

    project: Path
    send_file: Callable[[Path, str], Awaitable[None]]
    confirm: Callable[..., Awaitable[bool]]
    tell: Callable[[str], Awaitable[None]]
    memory: Memory
    chat_id: int
    update: Callable[[Callable[[], Any]], Awaitable[Any]]  # aplica un cambio en los ajustes y lo guarda
    reminders: Reminders
    schedule: Callable[[Reminder], Awaitable[str]]
    sent: Callable[[], dict[int, Any]]  # los mensajes propios que se pueden borrar
    delete_sent: Callable[[list[int]], Awaitable[int]]
    zone: Callable[[], ZoneInfo]
    set_zone: Callable[[str], Awaitable[None]]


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

    tools = [tell_user, send_file, screenshot]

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

    tools += _memory_tools(host)
    tools += _message_tools(host)
    tools.append(_zone_tool(host))
    if host.reminders.arm:
        tools += _reminder_tools(host)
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


def _memory_tools(host: ToolHost) -> list[Any]:
    """Nada de esto se guarda sin que el usuario vea el texto exacto y lo confirme: influye en todo lo que venga después."""
    refused = "El usuario no lo ha autorizado. No insistas."

    def no_secrets(text: str) -> None:
        for name, value in envfile.secrets(host.project).items():
            if value in text:
                raise ValueError(f"Contiene el valor secreto de {name}. Nómbrala, pero sin su valor.")

    @tool(
        "remember",
        "Guarda una instrucción permanente del usuario, para este chat o para todos. Él la confirma. "
        "Con `replaces` sustituye a otra por su código.",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "scope": {"type": "string", "enum": ["chat", "global"]},
                "replaces": {"type": "string"},
            },
            "required": ["text", "scope"],
        },
    )
    async def remember(args: dict[str, Any]) -> dict[str, Any]:
        try:
            text = host.memory.check_note(args["text"])
            no_secrets(text)
            old, scope = args.get("replaces", ""), host.chat_id if args["scope"] == "chat" else GLOBAL
            if old and old not in host.memory.notes(scope):
                raise ValueError("No hay ninguna instrucción con ese código en ese ámbito.")
            where = "en este chat" if args["scope"] == "chat" else "en TODOS tus chats"
            detail = f"Antes: {host.memory.notes(scope)[old]}\nAhora: {text}" if old else text
            if not await host.confirm(f"Recordar siempre {where}:", detail):
                return _text(refused, error=True)
            note_id = await host.update(lambda: host.memory.add(scope, text, old))
        except ValueError as err:
            return _text(str(err), error=True)
        return _text(f"Guardada con el código {note_id}.")

    @tool("forget", "Borra una instrucción permanente por su código. El usuario lo confirma.", {"id": str})
    async def forget(args: dict[str, Any]) -> dict[str, Any]:
        if not (found := host.memory.find(args["id"], host.chat_id)):
            return _text("No hay ninguna instrucción con ese código.", error=True)
        if not await host.confirm("Olvidar esta instrucción:", found[1]):
            return _text(refused, error=True)
        await host.update(lambda: host.memory.remove(args["id"], host.chat_id))
        return _text("Olvidada.")

    @tool(
        "save_skill",
        "Crea o reemplaza una skill: una forma de hacer una tarea que se repite. El usuario la revisa entera y la confirma. "
        "Se puede usar desde el siguiente mensaje.",
        {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Minúsculas, números y guiones."},
                "description": {"type": "string", "description": "Qué hace y cuándo usarla. Es lo único que verás hasta abrirla."},
                "instructions": {"type": "string", "description": "Los pasos, en Markdown."},
                "files": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Archivos de texto del proyecto que lleva consigo, como scripts o plantillas.",
                },
                "scope": {"type": "string", "enum": ["project", "global"]},
            },
            "required": ["name", "description", "instructions", "scope"],
        },
    )
    async def save_skill(args: dict[str, Any]) -> dict[str, Any]:
        try:
            files = {}
            for raw in args.get("files") or []:
                path = _project_file(host, raw)
                if path.name in files:
                    raise ValueError(f"Hay dos archivos llamados {path.name}.")
                files[path.name] = path.read_text("utf-8")
            project = host.project.resolve().name
            skill = Skill(args["name"], args["description"], args["instructions"],
                          None if args["scope"] == "global" else project, files)
            no_secrets(skill.readable())
            old = host.memory.skill(skill.name)
            if old and old.project not in (None, project):
                raise ValueError(f"Ya hay una skill con ese nombre en el proyecto {old.project}. Elige otro.")
            where = "todos tus proyectos" if skill.project is None else f"el proyecto {project}"
            if not await host.confirm(f"{'Reemplazar' if old else 'Crear'} esta skill para {where}:", skill.readable()):
                return _text(refused, error=True)
            await host.update(lambda: host.memory.save_skill(skill))
        except UnicodeDecodeError:
            return _text("Una skill solo puede llevar archivos de texto.", error=True)
        except ValueError as err:
            return _text(str(err), error=True)
        return _text("Skill guardada. Estará disponible desde el siguiente mensaje.")

    @tool("delete_skill", "Borra una skill. El usuario lo confirma.", {"name": str})
    async def delete_skill(args: dict[str, Any]) -> dict[str, Any]:
        name = args["name"].removeprefix(f"{SERVER}:")
        if name not in {s.name for s in host.memory.skills(host.project.resolve().name)}:
            return _text("No existe esa skill.", error=True)
        if not await host.confirm(f"Borrar la skill «{name}». No se puede deshacer."):
            return _text(refused, error=True)
        await host.update(lambda: host.memory.remove_skill(name))
        return _text("Borrada.")

    return [remember, forget, save_skill, delete_skill]


def _message_tools(host: ToolHost) -> list[Any]:
    @tool("list_my_messages", "Tus mensajes de este chat que aún se pueden borrar (48 horas), del más antiguo al más reciente, "
          "con su número, hora y comienzo. No incluye el estado del trabajo en curso.", {})
    async def list_my_messages(_args: dict[str, Any]) -> dict[str, Any]:
        lines = [f"- [{mid}] {datetime.fromtimestamp(m.at, host.zone()):%d/%m %H:%M} {m.text}" for mid, m in host.sent().items()]
        return _text("\n".join([f"Ahora: {now_text(host.zone())}", *(lines or ["No hay ninguno."])]))

    @tool(
        "delete_my_messages",
        "Borra mensajes TUYOS de este chat, solo cuando el usuario lo pide. No se puede deshacer. Da los números en `ids`, "
        "o `all` si pide borrarlos todos.",
        {
            "type": "object",
            "properties": {
                "ids": {"type": "array", "items": {"type": "integer"}},
                "all": {"type": "boolean"},
            },
        },
    )
    async def delete_my_messages(args: dict[str, Any]) -> dict[str, Any]:
        ids = args.get("ids") or []
        if bool(ids) == bool(args.get("all")):
            return _text("Indica `ids` o `all`, una de las dos cosas.", error=True)
        wanted = ids or list(host.sent())
        deleted = await host.delete_sent(wanted)
        missing = len(set(wanted)) - deleted
        note = f" {missing} no: no son tuyos, ya no existen o tienen más de 48 horas." if missing else ""
        return _text(f"Borrados: {deleted}.{note}", error=not deleted)

    return [list_my_messages, delete_my_messages]


def _zone_tool(host: ToolHost) -> Any:
    @tool("set_timezone", "Guarda la zona horaria del usuario cuando te dice en qué país o ciudad está. Usa el nombre oficial, como "
          "Europe/Madrid. Si el país tiene varias, pregunta la ciudad. En su chat privado vale también para sus grupos; en un "
          "grupo, solo para ese grupo.", {"timezone": str})
    async def set_timezone(args: dict[str, Any]) -> dict[str, Any]:
        name = find_zone(args["timezone"])
        if name is None:
            return _text("No conozco esa zona. Usa un nombre oficial, como America/Bogota.", error=True)
        await host.set_zone(name)
        return _text(f"Guardada. Ahora es {now_text(host.zone())}. Los avisos que se repiten a una hora ya siguen la de allí; "
                     "los de una sola vez conservan su momento: si hay alguno, revísalo con `list_reminders`.")

    return set_timezone


def _reminder_tools(host: ToolHost) -> list[Any]:
    @tool(
        "set_reminder",
        "Programa un mensaje para el usuario en este chat, aunque no estés trabajando. Elige UNA forma: `in_minutes` o `at` para "
        "una sola vez; `time` para repetir a una hora (cada día, o solo en `days` o `month_day`); `every_minutes` para repetir cada "
        "cierto tiempo, con `start` y `end` si solo es en un horario. Solo envía el texto: no ejecuta tareas.",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Lo que leerá el usuario, tal cual."},
                "in_minutes": {"type": "integer", "minimum": 1},
                "at": {"type": "string", "description": "Fecha y hora local: YYYY-MM-DD HH:MM"},
                "time": {"type": "string", "description": "HH:MM, 24 horas"},
                "days": {"type": "array", "items": {"type": "string", "enum": DAYS}},
                "month_day": {"type": "integer", "minimum": 1, "maximum": 31},
                "every_minutes": {"type": "integer", "minimum": 5},
                "start": {"type": "string", "description": "HH:MM"},
                "end": {"type": "string", "description": "HH:MM"},
            },
            "required": ["text"],
        },
    )
    async def set_reminder(args: dict[str, Any]) -> dict[str, Any]:
        try:
            if sum(bool(args.get(name)) for name in ("in_minutes", "at", "time", "every_minutes")) != 1:
                raise ValueError("Indica exactamente una de estas: in_minutes, at, time o every_minutes.")
            item = Reminder(
                host.chat_id, args["text"], time=args.get("time", ""), days=sorted({DAYS.index(d) for d in args.get("days") or []}),
                month_day=args.get("month_day") or 0, every=args.get("every_minutes") or 0,
                start=args.get("start", ""), end=args.get("end", ""),
            )
            if args.get("in_minutes"):
                item.next = time.time() + args["in_minutes"] * 60
            elif args.get("at"):
                try:
                    item.next = datetime.strptime(args["at"], "%Y-%m-%d %H:%M").replace(tzinfo=host.zone()).timestamp()
                except ValueError:
                    raise ValueError("Escribe la fecha así: 2026-12-31 09:00.") from None
            rid = await host.schedule(item)
        except ValueError as err:
            return _text(str(err), error=True)
        return _text(f"Programado con el código {rid}: {item.describe()}. Próximo aviso: {item.when(host.zone())}, "
                     f"hora de {place(host.zone())}. Confírmaselo al usuario.")

    @tool("list_reminders", "Los recordatorios de este chat, con sus códigos, y la hora actual.", {})
    async def list_reminders(_args: dict[str, Any]) -> dict[str, Any]:
        lines = [f"- [{r}] {i.describe()}; próximo: {i.when(host.zone())}. Texto: {i.text}" for r, i in host.reminders.of(host.chat_id).items()]
        return _text("\n".join([f"Ahora: {now_text(host.zone())}", *(lines or ["No hay ninguno."])]))

    @tool("cancel_reminder", "Borra un recordatorio de este chat por su código. Para cambiar uno, bórralo y crea otro.", {"id": str})
    async def cancel_reminder(args: dict[str, Any]) -> dict[str, Any]:
        item = await host.update(lambda: host.reminders.remove(args["id"], host.chat_id))
        return _text(f"Borrado: {item.text}" if item else "No hay ninguno con ese código.", error=item is None)

    return [set_reminder, list_reminders, cancel_reminder]
