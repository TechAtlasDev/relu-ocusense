"""La hora de cada chat: quién la elige, a quién afecta y qué pasa con los avisos que ya había."""

import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.claude import tools
from app.claude.session import Prompt
from app.clock import COUNTRIES, MORE, find_zone, now_text, place
from app.reminders import Reminder
from app.state import StateStore
from tests.test_bot import OWNER, STRANGER, bot  # noqa: F401

MADRID, LIMA = ZoneInfo("Europe/Madrid"), ZoneInfo("America/Lima")


@pytest.mark.parametrize(("text", "zone"), [
    ("España", "Europe/Madrid"), ("espana", "Europe/Madrid"), (" MÉXICO ", "America/Mexico_City"), ("Berlin", "Europe/Berlin"),
    ("new york", "America/New_York"), ("Europe/Madrid", "Europe/Madrid"), ("suiza", "Europe/Zurich"),
    ("Narnia", None), ("", None), ("../../secreto", None),
])
def test_finds_places(text, zone):
    assert find_zone(text) == zone


def test_every_offered_country_exists():
    now = datetime(2026, 12, 22, 20, 0, tzinfo=ZoneInfo("UTC")).timestamp()
    for name in [*COUNTRIES, *MORE.values()]:
        assert find_zone(name) == name and place(ZoneInfo(name))
    assert now_text(MADRID, now) == "martes 2026-12-22 21:00, hora de España (Europe/Madrid)"
    assert now_text(LIMA, now).startswith("martes 2026-12-22 15:00, hora de Perú")


@pytest.mark.asyncio
async def test_each_account_has_its_own_and_groups_follow_the_owner(bot):  # noqa: F811
    await bot.text("/auth clave")
    store = bot.store
    for chat_id in (STRANGER, -5, -6):
        store.prefs(chat_id)
    assert "Aún no me has dicho dónde estás" in str(await bot.text("/hora"))
    assert "hora de España" in str(await bot.text("/hora España"))
    assert store.zone(OWNER) == store.zone(-5) == MADRID and store.zone(STRANGER) == LIMA
    await bot.cuvo.chat(-6).set_zone("America/Bogota")
    await bot.press("clock:America/Santiago")
    await bot.press("clock:Narnia/Nada")
    await bot.press("clock:Europe/Paris", STRANGER)
    saved = StateStore(store.path.parent)
    assert [saved.zone(c).key for c in (OWNER, -5, -6, STRANGER)] == [
        "America/Santiago", "America/Santiago", "America/Bogota", "America/Lima",
    ]
    assert "No conozco ese lugar" in str(await bot.text("/hora Narnia"))


@pytest.mark.asyncio
async def test_reminders_move_to_the_new_country(bot):  # noqa: F811
    await bot.text("/auth clave")
    box, armed = bot.cuvo.reminders, []

    async def arm(when):
        armed.append(when)

    box.arm = arm
    later = time.time() + 40 * 24 * 3600
    daily, once = box.add(Reminder(OWNER, "a las 9", time="09:00")), box.add(Reminder(OWNER, "una vez", next=later))
    group, other = box.add(Reminder(-5, "grupo", time="09:00")), box.add(Reminder(STRANGER, "otro", time="09:00"))
    await bot.cuvo.chat(OWNER).set_zone("Europe/Madrid")
    items = box._items
    for rid, zone in ((daily, MADRID), (group, MADRID), (other, LIMA)):
        assert datetime.fromtimestamp(items[rid].next, zone).strftime("%H:%M") == "09:00"
        assert 0 < items[rid].next - time.time() <= 25 * 3600
    assert items[once].next == later and armed[-1] == min(i.next for i in items.values())
    shown = str(await bot.text("/recordatorios"))
    assert "Hora de España" in shown and "a las 09:00" in shown


@pytest.mark.asyncio
async def test_claude_is_told_the_time_and_can_fix_the_country(chat, monkeypatch):
    found = {}
    monkeypatch.setattr(tools, "create_sdk_mcp_server", lambda name, tools: found.update({t.name: t.handler for t in tools}))

    async def arm(_when):
        pass

    chat._reminders.arm = arm
    tools.build(tools.ToolHost(
        chat.project_path, None, None, None, chat._memory, 1, chat.update, chat._reminders, chat.schedule,
        chat.deletable, chat.delete_sent, chat.zone, chat.set_zone,
    ))
    assert (await found["set_timezone"]({"timezone": "Narnia"}))["is_error"]
    # El chat de la fixture puede ser un grupo o un privado: lo que importa es que cambie el suyo.
    assert "hora de España" in str(await found["set_timezone"]({"timezone": "Europe/Madrid"}))
    assert chat.zone() == MADRID
    await found["set_reminder"]({"text": "x", "at": "2027-06-01 09:00"})
    assert next(iter(chat._reminders.of(1).values())).next == datetime(2027, 6, 1, 9, tzinfo=MADRID).timestamp()
    assert Prompt("hola", now="las 9").content()[0]["text"] == "[Ahora: las 9]" and len(Prompt("hola").content()) == 1
