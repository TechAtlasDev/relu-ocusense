"""Panel de ajustes: un solo mensaje que se transforma al pulsar."""

from html import escape

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.claude.catalog import EFFORTS, MODELS, MODES
from app.clock import COUNTRIES, now_text, place
from app.config import settings
from app.memory import GLOBAL, Memory
from app.projects import Projects, slugify
from app.reminders import Reminders
from app.state import Account, ChatPrefs, StateStore
from app.telegram.ui import shorten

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


def memory(store: Memory, chat_id: int) -> View:
    """Instrucciones permanentes. En un grupo las globales no se muestran: las verían todos."""
    shared, own = store.notes(GLOBAL), store.notes(chat_id)
    in_group = chat_id < 0
    groups = [("💬 Solo en este chat", own)] if in_group else [("🌍 En todos los chats", shared), ("💬 Solo en este chat", own)]
    size = min(400, 3000 // max(1, sum(len(notes) for _, notes in groups)))
    lines, buttons = ["🧠 <b>Lo que recuerdo siempre</b>"], []
    for title, notes in groups:
        lines.append(f"\n<b>{title}</b>")
        for note_id, text in notes.items():
            buttons.append(_button(f"🗑 {len(buttons) + 1}", f"forget:{note_id}"))
            lines.append(f"{len(buttons)}. {escape(shorten(text, size))}")
        if not notes:
            lines.append("<i>Nada todavía.</i>")
    if in_group and shared:
        lines.append(f"\n🌍 También sigo {len(shared)} de todos los chats. Míralas en privado.")
    lines.append(
        "\nPara añadir, dime «recuerda que…» o escribe:\n<code>/contexto usa siempre Tailwind</code>\n"
        "<code>/contexto global háblame de tú</code>"
    )
    return "\n".join(lines), InlineKeyboardMarkup([buttons[i : i + 5] for i in range(0, len(buttons), 5)])


def skills(store: Memory, project: str) -> View:
    available = store.skills(project)
    size = min(300, 3000 // max(1, len(available)))
    lines = [
        f"🧩 <b>{escape(s.name)}</b> {'🌍' if s.project is None else '📁'}\n{escape(shorten(s.description, size))}" for s in available
    ]
    text = "🧩 <b>Lo que he aprendido a hacer</b>\n🌍 en todos los proyectos · 📁 solo en este\n\n" + "\n\n".join(lines)
    if not available:
        text = "🧩 <b>Todavía no tengo skills.</b>"
    text += "\n\nPara crear una, dime «convierte lo que acabamos de hacer en una skill»."
    rows = [[_button(f"📄 {s.name}"[:40], f"skill:show:{s.name}"), _button("🗑", f"skill:ask:{s.name}")] for s in available]
    return text, InlineKeyboardMarkup(rows)


def delete_skill(name: str) -> View:
    rows = [[_button("🗑 Sí, borrar", f"skill:delete:{name}"), _button("‹ Volver", "skill:list")]]
    return f"🧩 ¿Borro la skill <b>{escape(name)}</b>? No se puede deshacer.", InlineKeyboardMarkup(rows)


def clock(store: StateStore, chat_id: int) -> View:
    zone, chosen = store.zone(chat_id), store.chosen_zone(chat_id)
    lines = [f"🕐 <b>{escape(now_text(zone).rsplit(' (', 1)[0])}</b>"]
    if not chosen:
        lines.append("Aún no me has dicho dónde estás: Telegram no me lo cuenta. ¿En qué país?")
    lines.append("Si no sale en la lista, dime tu ciudad o escribe <code>/hora Berlin</code>.")
    lines.append("Vale solo para este grupo." if chat_id < 0 else "Vale para este chat y, si es tu cuenta principal, para tus grupos.")
    buttons = [
        _button(f"{'✅ ' if name == chosen else ''}{flag} {country}", f"clock:{name}") for name, (flag, country) in COUNTRIES.items()
    ]
    return "\n\n".join(lines), InlineKeyboardMarkup([buttons[i : i + 2] for i in range(0, len(buttons), 2)])


def reminders(store: Reminders, chat_id: int) -> View:
    items, zone = store.of(chat_id), store.zone(chat_id)
    size = min(200, 2500 // max(1, len(items)))
    lines = [
        f"{i}. <b>{escape(shorten(item.text, size))}</b>\n{item.describe()} · próximo: {item.when(zone)}"
        for i, item in enumerate(items.values(), 1)
    ] or ["<i>No hay ninguno.</i>"]
    if store.arm:
        lines.append(f"🕐 Hora de {escape(place(zone))}. Cámbiala con /hora.")
        lines.append("Para crear uno, dime «recuérdame a las 9 am…» o «cada 2 horas dime que…».")
    else:
        lines.append("⚠️ Los avisos no están activados en este servidor.")
    buttons = [_button(f"🗑 {i}", f"reminder:delete:{rid}") for i, rid in enumerate(items, 1)]
    return "⏰ <b>Avisos de este chat</b>\n\n" + "\n\n".join(lines), InlineKeyboardMarkup(
        [buttons[i : i + 5] for i in range(0, len(buttons), 5)]
    )


def accounts(approved: dict[int, Account]) -> View:
    lines = [f"• {escape(a.name)} · <code>{user_id}</code>" for user_id, a in approved.items()] or ["<i>Solo esta.</i>"]
    text = (
        "👥 <b>Otras cuentas con acceso</b>\n" + "\n".join(lines) + "\n\nPara añadir una, envía /auth y tu clave desde ella: "
        "te llegará aquí un botón para aprobarla. Al retirarla deja de poder usarme al momento."
    )
    rows = [[_button(f"🗑 Retirar a {a.name}"[:60], f"account:remove:{user_id}")] for user_id, a in approved.items()]
    return text, InlineKeyboardMarkup(rows)


def apply(field: str, value: str, prefs: ChatPrefs, projects: Projects) -> bool:
    """Guarda una elección tras comprobar que era una de las ofrecidas."""
    if field == "project":
        valid = slugify(value) == value and value in projects.list()
    else:
        valid = value in {"model": MODELS, "effort": EFFORTS, "mode": MODES}.get(field, {})
    if valid:
        setattr(prefs, field, value)
    return valid
