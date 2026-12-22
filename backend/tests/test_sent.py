"""Borrar mensajes propios: que se apunten todos, y que nunca se toque uno ajeno, viejo o en uso."""

import json
import time

import pytest
from telegram.error import BadRequest
from telegram.request import HTTPXRequest

from app.claude import tools
from app.telegram.sent import DELETABLE_SECONDS, SentLog
from app.telegram.ui import LiveStatus
from tests.test_bot import OWNER, STRANGER, bot, names  # noqa: F401


def deleted(calls):
    found = []
    for name, params in calls:
        if name == "deleteMessages":
            ids = params["message_ids"]
            found += json.loads(ids) if isinstance(ids, str) else ids
        elif name == "deleteMessage":
            found.append(int(params["message_id"]))
    return found


@pytest.fixture
def numbered(bot, monkeypatch):  # noqa: F811
    """Cada mensaje enviado con su propio número, como hace Telegram."""
    answer, count = HTTPXRequest.do_request, iter(range(100, 1000))

    async def do_request(self, url, method, request_data=None, **kwargs):
        status, body = await answer(self, url, method, request_data, **kwargs)
        if url.endswith("/sendMessage"):
            text = request_data.parameters["text"]
            result = {"message_id": next(count), "date": 1, "chat": {"id": 1, "type": "private"}, "text": text}
            body = json.dumps({"ok": True, "result": result}).encode()
        return status, body

    monkeypatch.setattr(HTTPXRequest, "do_request", do_request)
    return bot


async def say(bot, *texts, chat_id=OWNER):  # noqa: F811
    return [(await bot.app.bot.send_message(chat_id, text)).message_id for text in texts]


@pytest.mark.asyncio
async def test_everything_sent_is_noted_and_survives_a_restart(numbered):
    one, two = await say(numbered, "hola", "x" * 200)
    await say(numbered, "otro chat", chat_id=-5)
    log = SentLog(numbered.store.path.parent)
    assert list(log.of(OWNER)) == [one, two] and log.of(OWNER)[one].text == "hola" and len(log.of(OWNER)[two].text) == 80
    await numbered.app.bot.delete_message(OWNER, one)
    assert list(SentLog(numbered.store.path.parent).of(OWNER)) == [two]


def test_media_albums_and_expired_messages(tmp_path):
    now = [time.time()]
    log = SentLog(tmp_path, clock=lambda: now[0])
    log.observe("sendMediaGroup", {"chat_id": 1}, [{"message_id": 1, "photo": []}, {"message_id": 2, "caption": "plano", "document": {}}])
    log.observe("sendChatAction", {"chat_id": 1}, True)
    log.observe("editMessageText", {"chat_id": 1, "message_id": 1}, {"text": "nuevo"})
    assert [m.text for m in log.of(1).values()] == ["nuevo", "[archivo] plano"]
    now[0] += DELETABLE_SECONDS + 1
    assert log.of(1) == {}
    log.add(1, 3, "hoy")
    assert "plano" not in (tmp_path / "enviados" / "1.json").read_text("utf-8")


@pytest.mark.asyncio
async def test_command_and_buttons(numbered):
    await numbered.text("/auth clave")
    numbered.cuvo.sent.forget(OWNER, list(numbered.cuvo.sent.of(OWNER)))
    ids = await say(numbered, "a", "b", "c", "d")
    assert deleted(await numbered.text("/borrar 1")) == ids[-1:]
    assert deleted(await numbered.text("/borrar 1", STRANGER)) == []
    assert "wipe:all" in str(await numbered.text("/borrar"))
    menu = max(numbered.cuvo.sent.of(OWNER))
    numbered.cuvo.sent.add(OWNER, 1, "el menú que se pulsa")  # el arnés pulsa siempre en el mensaje 1
    numbered.cuvo.sent.forget(OWNER, [menu])
    assert deleted(await numbered.press("wipe:none")) == [1]
    assert deleted(await numbered.press("wipe:all", STRANGER)) == []
    assert deleted(await numbered.press("wipe:1")) == [ids[2], 1]
    assert deleted(await numbered.press("wipe:all")) == [*ids[:2], 1]
    assert "No pude borrar nada" in str(await numbered.text("/borrar 3"))


@pytest.mark.asyncio
async def test_replying_points_at_one_message(numbered):
    await numbered.text("/auth clave")
    chat = {"id": OWNER, "type": "private"}
    mine = {"message_id": 20, "date": int(time.time()) - 60, "chat": chat, "text": "de antes",
            "from": {"id": numbered.app.bot.id, "is_bot": True, "first_name": "CuVo"}}
    await numbered.text("borra esto", reply_to_message=mine)
    assert "[Responde a tu mensaje 20: de antes]" in numbered.submitted[-1].text
    assert deleted(await numbered.text("/borrar", reply_to_message=mine)) == [20]
    old = mine | {"message_id": 21, "date": 1}
    assert deleted(await numbered.text("/borrar", reply_to_message=old)) == []
    theirs = mine | {"message_id": 22, "from": {"id": STRANGER, "is_bot": False, "first_name": "Beto"}}
    calls = await numbered.text("/borrar", reply_to_message=theirs)
    assert deleted(calls) == [] and "no es mío" in str(calls)


@pytest.mark.asyncio
async def test_claude_deletes_only_its_own_and_never_what_is_in_use(numbered, monkeypatch):
    found = {}
    monkeypatch.setattr(tools, "create_sdk_mcp_server", lambda name, tools: found.update({t.name: t.handler for t in tools}))
    chat = numbered.cuvo.chat(OWNER)
    tools.build(tools.ToolHost(
        chat.project_path, None, None, None, chat._memory, OWNER, chat.update, chat._reminders, chat.schedule,
        chat.deletable, chat.delete_sent, chat.zone, chat.set_zone,
    ))
    one, two, three = await say(numbered, "uno", "dos", "tres")
    foreign, = await say(numbered, "del grupo", chat_id=-5)
    chat._status = LiveStatus(numbered.app.bot, OWNER)
    await chat._status._post()
    status = chat._status.message_id
    listed = str(await found["list_my_messages"]({}))
    assert f"[{one}]" in listed and "dos" in listed and f"[{status}]" not in listed and "del grupo" not in listed

    numbered.calls.clear()
    answer = await found["delete_my_messages"]({"ids": [two, two, foreign, status, 9999]})
    assert deleted(numbered.calls) == [two] and "Borrados: 1. 3 no" in str(answer)
    assert (await found["delete_my_messages"]({"ids": [two]}))["is_error"]
    assert (await found["delete_my_messages"]({}))["is_error"]
    assert (await found["delete_my_messages"]({"ids": [one], "all": True}))["is_error"]
    numbered.calls.clear()
    await found["delete_my_messages"]({"all": True})
    assert deleted(numbered.calls) == [one, three]
    assert list(numbered.cuvo.sent.of(OWNER)) == [status] and list(numbered.cuvo.sent.of(-5)) == [foreign]


@pytest.mark.asyncio
async def test_one_stubborn_message_does_not_save_the_rest(numbered, monkeypatch):
    ids = await say(numbered, "a", "b", "c")
    single = type(numbered.app.bot).delete_message

    async def refuse(*_args, **_kwargs):
        raise BadRequest("message can't be deleted")

    async def delete(self, chat_id, message_id, **kwargs):
        if message_id == ids[1]:
            raise BadRequest("message can't be deleted")
        return await single(self, chat_id, message_id, **kwargs)

    monkeypatch.setattr(type(numbered.app.bot), "delete_messages", refuse)
    monkeypatch.setattr(type(numbered.app.bot), "delete_message", delete)
    assert await numbered.cuvo.chat(OWNER).delete_sent(ids) == 2
