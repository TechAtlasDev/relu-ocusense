"""La hora de cada chat. Telegram no dice en qué país está el usuario: lo elige con /hora o se lo dice a CuVo."""

import time
import unicodedata
from datetime import datetime
from functools import cache
from zoneinfo import ZoneInfo, available_timezones

from app.config import settings

DAY_NAMES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
COUNTRIES = {
    "America/Lima": ("🇵🇪", "Perú"),
    "Europe/Madrid": ("🇪🇸", "España"),
    "America/Mexico_City": ("🇲🇽", "México"),
    "America/Bogota": ("🇨🇴", "Colombia"),
    "America/Argentina/Buenos_Aires": ("🇦🇷", "Argentina"),
    "America/Santiago": ("🇨🇱", "Chile"),
    "America/Guayaquil": ("🇪🇨", "Ecuador"),
    "America/La_Paz": ("🇧🇴", "Bolivia"),
    "America/Caracas": ("🇻🇪", "Venezuela"),
    "America/Montevideo": ("🇺🇾", "Uruguay"),
    "America/Asuncion": ("🇵🇾", "Paraguay"),
    "America/Sao_Paulo": ("🇧🇷", "Brasil"),
    "America/Panama": ("🇵🇦", "Panamá"),
    "America/Costa_Rica": ("🇨🇷", "Costa Rica"),
    "America/Guatemala": ("🇬🇹", "Guatemala"),
    "America/Santo_Domingo": ("🇩🇴", "Rep. Dominicana"),
    "America/New_York": ("🇺🇸", "EE. UU. (este)"),
    "America/Los_Angeles": ("🇺🇸", "EE. UU. (oeste)"),
}

# Sin botón, pero también se reconocen por su nombre en español.
MORE = {
    "Alemania": "Europe/Berlin", "Bélgica": "Europe/Brussels", "Canarias": "Atlantic/Canary", "Cuba": "America/Havana",
    "El Salvador": "America/El_Salvador", "Francia": "Europe/Paris", "Honduras": "America/Tegucigalpa",
    "Inglaterra": "Europe/London", "Irlanda": "Europe/Dublin", "Italia": "Europe/Rome", "Japón": "Asia/Tokyo",
    "Nicaragua": "America/Managua", "Países Bajos": "Europe/Amsterdam", "Portugal": "Europe/Lisbon",
    "Puerto Rico": "America/Puerto_Rico", "Reino Unido": "Europe/London", "República Dominicana": "America/Santo_Domingo",
    "Suecia": "Europe/Stockholm", "Suiza": "Europe/Zurich",
}


def default_zone(_chat_id: int = 0) -> ZoneInfo:
    return ZoneInfo(settings.TIMEZONE)


def _plain(text: str) -> str:
    letters = unicodedata.normalize("NFKD", text.replace("_", " ").casefold())
    return " ".join("".join(c for c in letters if not unicodedata.combining(c)).split())


@cache
def _names() -> dict[str, str]:
    zones = sorted(z for z in available_timezones() if "/" in z and not z.startswith(("Etc/", "posix/", "right/", "SystemV/")))
    cities = {_plain(z.rsplit("/", 1)[1]): z for z in zones}
    return cities | {_plain(z): z for z in zones} | {_plain(name): z for z, (_, name) in COUNTRIES.items()} | {
        _plain(name): z for name, z in MORE.items()
    }


def find_zone(text: str) -> str | None:
    """Zona horaria de un país de la lista, de una ciudad o de su nombre oficial («Europe/Madrid»)."""
    return _names().get(_plain(text))


def place(zone: ZoneInfo) -> str:
    return COUNTRIES[zone.key][1] if zone.key in COUNTRIES else zone.key.rsplit("/", 1)[-1].replace("_", " ")


def now_text(zone: ZoneInfo, now: float | None = None) -> str:
    moment = datetime.fromtimestamp(time.time() if now is None else now, zone)
    return f"{DAY_NAMES[moment.weekday()]} {moment:%Y-%m-%d %H:%M}, hora de {place(zone)} ({zone.key})"
