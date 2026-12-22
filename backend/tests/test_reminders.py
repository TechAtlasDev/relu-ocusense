"""Recordatorios: a qué hora tocan, que no se pierdan ni se repitan, y quién puede tocarlos."""

import time
from datetime import datetime

import httpx
import pytest
from telegram.error import NetworkError

from app.awake import derive
from app.claude import tools
from app.clock import default_zone
from app.reminders import Reminder, Reminders, cloud_alarm
from app.vault import Vault
from tests.test_bot import OWNER, STRANGER, bot, names  # noqa: F401
from tests.test_cloud import Cloud


def at(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=default_zone()).timestamp()


# 2026-12-22 es martes.
@pytest.mark.parametrize(("rule", "now", "expected"), [
    ({"time": "09:00"}, "2026-12-22 08:00", "2026-12-22 09:00"),
    ({"time": "09:00"}, "2026-12-22 09:00", "2026-12-23 09:00"),
    ({"time": "09:00", "days": [0]}, "2026-12-22 08:00", "2026-12-28 09:00"),
    ({"time": "09:00", "month_day": 31}, "2027-02-01 00:00", "2027-02-28 09:00"),
    ({"every": 120}, "2026-12-22 08:30", "2026-12-22 10:30"),
    ({"every": 120, "start": "09:00", "end": "18:00"}, "2026-12-22 17:00", "2026-12-23 09:00"),
    ({"every": 120, "start": "09:00", "end": "18:00"}, "2026-12-22 03:00", "2026-12-22 09:00"),
    ({"every": 60, "start": "09:00", "end": "18:00", "days": [0, 1, 2, 3, 4]}, "2026-12-25 17:30", "2026-12-28 09:00"),
])
def test_next_time(rule, now, expected):
    item = Reminder(1, "x", **rule)
    item.check()
    assert datetime.fromtimestamp(item.after(at(now), default_zone()), default_zone()) == datetime.fromtimestamp(at(expected), default_zone())


@pytest.mark.parametrize("rule", [
    {"time": "25:00"}, {"time": "9am"}, {"every": 1}, {"every": 60, "time": "09:00"}, {"every": 60, "start": "18:00", "end": "09:00"},
    {"every": 60, "start": "09:00"}, {"text": " "}, {"text": "x" * 1001}, {"month_day": 32, "time": "09:00"},
])
def test_rejects_impossible_rules(rule):
    with pytest.raises(ValueError):
        Reminder(**({"chat_id": 1, "text": "x"} | rule)).check()


class Desk:
    """Recordatorios con reloj y despertador de mentira."""

    def __init__(self, tmp_path, now="2026-12-22 08:00"):
        self.now, self.alarms, self.sent, self.fail = at(now), [], [], None
        self.box = Reminders(tmp_path, clock=lambda: self.now)

        async def arm(when):
            self.alarms.append(when)

        self.box.arm = arm

    async def send(self, _rid, item):
        if self.fail:
            raise self.fail
        self.sent.append(item.text)
        return True

    async def ring(self, when=None):
        self.now = when or self.alarms[-1]
        await self.box.deliver(self.send)


@pytest.mark.asyncio
async def test_repeats_every_day_without_duplicates(tmp_path):
    desk = Desk(tmp_path)
    desk.box.add(Reminder(1, "agua", time="09:00"))
    await desk.box.rearm()
    await desk.box.rearm()
    assert desk.alarms == [at("2026-12-22 09:00")], "un solo despertador"
    await desk.ring(desk.alarms[0] - 0.7)  # Cloud Tasks redondea al segundo
    await desk.ring(desk.now + 0.1)  # y puede llamar dos veces
    assert desk.sent == ["agua"] and desk.alarms[-1] == at("2026-12-23 09:00")
    # Tras una caída larga llega una vez, no una por cada día perdido.
    await desk.ring(at("2026-12-30 12:00"))
    assert desk.sent == ["agua"] * 2 and desk.alarms[-1] == at("2026-12-31 09:00")
    assert next(iter(Reminders(tmp_path).of(1).values())).next == at("2026-12-31 09:00")


@pytest.mark.asyncio
async def test_failures_are_retried_and_do_not_block_the_rest(tmp_path):
    desk = Desk(tmp_path)
    desk.box.add(Reminder(1, "una vez", next=desk.now + 60))
    desk.fail = NetworkError("sin red")
    with pytest.raises(NetworkError):
        await desk.ring(desk.now + 60)
    assert desk.box.of(1)
    desk.fail = None
    await desk.ring(desk.now + 10)
    assert desk.sent == ["una vez"] and desk.box.of(1) == {}


@pytest.mark.asyncio
async def test_far_away_dates_are_armed_in_stages(tmp_path):
    desk = Desk(tmp_path)
    desk.box.add(Reminder(1, "cumple", next=at("2027-06-01 09:00")))
    await desk.box.rearm()
    for _ in range(10):
        if desk.sent:
            break
        assert desk.alarms[-1] - desk.now < 30 * 24 * 3600
        await desk.ring()
    assert desk.sent == ["cumple"] and desk.now == at("2027-06-01 09:00")


@pytest.mark.asyncio
async def test_claude_tool_schedules_or_says_it_failed(chat, monkeypatch):
    found = {}
    monkeypatch.setattr(tools, "create_sdk_mcp_server", lambda name, tools: found.update({t.name: t.handler for t in tools}))
    host = tools.ToolHost(chat.project_path, None, None, None, chat._memory, 1, chat.update, chat._reminders, chat.schedule, chat.deletable, chat.delete_sent, chat.zone, chat.set_zone)
    tools.build(host)
    assert "set_reminder" not in found, "sin despertador no se ofrece"

    async def arm(_when):
        if broken:
            raise httpx.ConnectError("caído")

    broken, chat._reminders.arm = False, arm
    tools.build(host)
    done = await found["set_reminder"]({"text": "Estira", "time": "09:00", "days": ["lun", "mié"]})
    assert "lunes, miércoles" in str(done) and "a las 09:00" in str(done)
    assert (await found["set_reminder"]({"text": "x", "at": "2020-01-01 09:00"}))["is_error"]
    assert (await found["set_reminder"]({"text": "x", "time": "09:00", "in_minutes": 5}))["is_error"]
    assert "Estira" in str(await found["list_reminders"]({}))
    broken, chat._reminders._armed = True, 0
    assert "NO quedó guardado" in str(await found["set_reminder"]({"text": "x", "in_minutes": 5}))
    assert [i.text for i in chat._reminders.of(1).values()] == ["Estira"]
    await found["cancel_reminder"]({"id": next(iter(chat._reminders.of(1)))})
    assert chat._reminders.of(1) == {}


@pytest.mark.asyncio
async def test_buttons_and_list(bot):  # noqa: F811
    await bot.text("/auth clave")
    box = bot.cuvo.reminders

    async def arm(_when):
        pass

    box.arm = arm
    rid = box.add(Reminder(OWNER, "agua <b>", every=60))
    box.add(Reminder(-5, "del grupo", every=60))
    shown = str(await bot.text("/recordatorios"))
    assert "agua &lt;b&gt;" in shown and "cada 1 h" in shown and "del grupo" not in shown

    box._items[rid].next = time.time() - 1
    bot.calls.clear()
    await bot.cuvo.ring()
    sent = str(bot.calls)
    assert names(bot.calls) == ["sendMessage"] and "⏰ agua <b>" in sent and f"reminder:stop:{rid}" in sent
    await bot.press("reminder:snooze:10")
    assert len(box.of(OWNER)) == 2
    await bot.press(f"reminder:stop:{rid}", STRANGER)
    assert rid in box.of(OWNER)
    await bot.press(f"reminder:stop:{rid}")
    assert rid not in box.of(OWNER) and len(box.of(-5)) == 1


@pytest.mark.asyncio
async def test_only_the_alarm_can_ring_and_nothing_is_lost_on_restart(bot, tmp_path):  # noqa: F811
    bucket, data = tmp_path / "bucket", bot.store.path.parent
    vault = Vault(bucket, data, tmp_path / "ws")
    vault.claim()
    box = bot.cuvo.reminders
    armed = []

    async def arm(when):
        armed.append(when)

    box.arm = arm
    box.add(Reminder(OWNER, "agua", time="09:00"))
    next(iter(box.of(OWNER).values())).next = time.time() - 1
    async with Cloud(bot, vault) as cloud, httpx.AsyncClient(base_url=cloud.url) as http:
        bot.calls.clear()
        assert (await http.post("/reminders")).status_code == 403 and "sendMessage" not in names(bot.calls)
        key = {"x-cuvo-key": derive(bot.app.bot.token, "reminders")}
        for _ in range(2):
            assert (await http.post("/reminders", headers=key)).status_code == 200
        assert names(bot.calls).count("sendMessage") == 1
    assert len(armed) == 1 and armed[0] > time.time()
    assert next(iter(Reminders(bucket / "data").of(OWNER).values())).next == armed[0]


@pytest.mark.asyncio
async def test_cloud_alarm_request(monkeypatch):
    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, json={"access_token": "t"})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: client(transport=httpx.MockTransport(answer)))
    await cloud_alarm("projects/p/locations/l/queues/cuvo", "https://cuvo.test", "s")(at("2026-12-22 09:00"))
    body = seen[1].read().decode()
    assert seen[1].url.path == "/v2/projects/p/locations/l/queues/cuvo/tasks" and seen[1].headers["authorization"] == "Bearer t"
    assert "2026-12-22T14:00:00Z" in body and "https://cuvo.test/reminders" in body
