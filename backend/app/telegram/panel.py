"""Panel de ajustes: un solo mensaje que se transforma al pulsar."""

from html import escape

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.claude.catalog import EFFORTS, MODELS, MODES
from app.config import settings
from app.projects import Projects, slugify
from app.state import ChatPrefs

MAX_PROJECTS = 20
View = tuple[str, InlineKeyboardMarkup]


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def _choices(field: str, options: dict[str, str], current: str, columns: int) -> list[list[InlineKeyboardButton]]:
    buttons = [_button(("● " if k == current else "") + text, f"set:{field}:{k}") for k, text in options.items()]
    return [buttons[i : i + columns] for i in range(0, len(buttons), columns)]


def home(prefs: ChatPrefs) -> View:
    account = "clave de API" if settings.ANTHROPIC_API_KEY else "tu cuenta de Claude"
    text = (
        "⚙️ <b>Ajustes de este chat</b>\n\n"
        f"📁 Proyecto: <b>{escape(prefs.project)}</b>\n"
        f"🧠 Modelo: <b>{escape(MODELS.get(prefs.model, prefs.model))}</b>\n"
        f"🎚 Esfuerzo: <b>{EFFORTS.get(prefs.effort, prefs.effort)}</b>\n"
        f"Modo: <b>{MODES[prefs.mode][0]}</b>\n"
        f"☁️ Cloudinary: {'conectado' if settings.CLOUDINARY_URL else 'sin configurar'}\n"
        f"🔑 Claude: {account}"
    )
    rows = [
        [_button("📁 Proyecto", "view:project"), _button("🧠 Modelo", "view:model")],
        [_button("🎚 Esfuerzo", "view:effort"), _button("🔐 Modo", "view:mode")],
        [_button("🧹 Nueva conversación", "clear")],
    ]
    return text, InlineKeyboardMarkup(rows)


def view(name: str, prefs: ChatPrefs, projects: Projects) -> View:
    if name == "model":
        text, rows = "🧠 <b>Modelo</b>", _choices("model", MODELS, prefs.model, 2)
    elif name == "effort":
        text = "🎚 <b>Esfuerzo</b>\nMás esfuerzo piensa mejor las tareas difíciles, pero tarda y gasta más."
        rows = _choices("effort", EFFORTS, prefs.effort, 3)
    elif name == "mode":
        text = "🔐 <b>Modo de permisos</b>\n\n" + "\n".join(f"<b>{label}</b>: {info}" for label, info in MODES.values())
        rows = _choices("mode", {k: label for k, (label, _) in MODES.items()}, prefs.mode, 2)
    elif name == "project":
        names = projects.list()[:MAX_PROJECTS]
        text = "📁 <b>Proyectos</b>\nCada uno tiene su carpeta y su conversación.\n\nPara crear otro: <code>/nuevo nombre</code>"
        rows = _choices("project", {n: n for n in names}, prefs.project, 2)
    else:
        return home(prefs)
    return text, InlineKeyboardMarkup([*rows, [_button("‹ Ajustes", "view:home")]])


def apply(field: str, value: str, prefs: ChatPrefs, projects: Projects) -> bool:
    """Guarda una elección tras comprobar que era una de las ofrecidas."""
    if field == "project":
        valid = slugify(value) == value and value in projects.list()
    else:
        valid = value in {"model": MODELS, "effort": EFFORTS, "mode": MODES}.get(field, {})
    if valid:
        setattr(prefs, field, value)
    return valid
