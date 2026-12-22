"""El bot completo con la librería real de Telegram y la red simulada."""

import json

import pytest
import pytest_asyncio
from pydantic import SecretStr
from telegram import Update
from telegram.request import HTTPXRequest

from app.auth import hash_key
from app.config import settings
from app.state import Account, StateStore
from app.telegram.bot import check_webhook, create_app
from app.telegram.chat import Chat

OWNER, STRANGER = 7, 8


class Harness:
    def __init__(self, app, calls, monkeypatch):
        self.app, self.calls, self.cuvo = app, calls, app.bot_data["cuvo"]
        self.submitted = []
        self._id = 0

        async def submit(chat, incoming):
            notes, chat._notes = chat._notes, []
            self.submitted.append(incoming)
            self.received.append((chat.chat_id, chat.prefs.project, "\n".join([*notes, incoming.text])))

        self.received = []
        monkeypatch.setattr(Chat, "submit", submit)

    async def _feed(self, **payload):
        self._id += 1
        self.calls.clear()
        await self.app.process_update(Update.de_json({"update_id": self._id, **payload}, self.app.bot))
        return self.calls

    async def text(self, text, user=OWNER, chat_type="private", group=-5, title="Mi Tienda", **extra):
        entities = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}] if text.startswith("/") else []
        chat = {"id": user if chat_type == "private" else group, "type": chat_type, "title": title}
        sender = {"id": user, "is_bot": False, "first_name": "Ana<b>" if user == OWNER else "Beto"}
        body = {"text": text, "entities": entities} if text else {}
        return await self._feed(message={"message_id": self._id, "date": 1, "chat": chat, "from": sender, **body, **extra})

    async def group(self, text, user=OWNER, **extra):
        return await self.text(text, user, chat_type="supergroup", **extra)

    async def joined(self, user=OWNER, group=-5, title="Mi Tienda"):
        me = {"id": 1, "is_bot": True, "first_name": "CuVo"}
        return await self._feed(my_chat_member={
            "chat": {"id": group, "type": "supergroup", "title": title}, "date": 1,
            "from": {"id": user, "is_bot": False, "first_name": "Ana"},
            "old_chat_member": {"status": "left", "user": me}, "new_chat_member": {"status": "member", "user": me},
        })

    async def press(self, data, user=OWNER, group=None):
        chat = {"id": group, "type": "supergroup"} if group else {"id": user, "type": "private"}
        sender = {"id": user, "is_bot": False, "first_name": "Ana"}
        message = {"message_id": 1, "date": 1, "chat": chat, "text": "x"}
        return await self._feed(callback_query={"id": "1", "from": sender, "chat_instance": "1", "data": data, "message": message})


@pytest_asyncio.fixture
async def bot(tmp_path, monkeypatch):
    calls, files = [], {}

    async def do_request(_self, url, method, request_data=None, **_):
        name = url.rsplit("/", 1)[-1]
        if "/file/" in url:
            return 200, files["content"]
        params = request_data.parameters if request_data else {}
        calls.append((name, params))
        chat = {"id": 1, "type": "private"}
        result = {
            "getMe": {"id": 1, "is_bot": True, "first_name": "CuVo", "username": "cuvo_bot"},
            "getWebhookInfo": {"url": files.get("webhook", ""), "has_custom_certificate": False, "pending_update_count": 0},
            "getChatMember": {"status": "member", "user": {"id": 1, "is_bot": True, "first_name": "CuVo"}},
            "getFile": {"file_id": "f", "file_unique_id": "u", "file_path": "documents/x"},
            "sendMessage": {"message_id": 50, "date": 1, "chat": chat, "text": "ok"},
            "editMessageText": {"message_id": 50, "date": 1, "chat": chat, "text": "ok"},
        }.get(name, True)
        return 200, json.dumps({"ok": True, "result": result}).encode()

    monkeypatch.setattr(HTTPXRequest, "do_request", do_request)
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", SecretStr("1:falso"))
    monkeypatch.setattr(settings, "WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    store = StateStore(tmp_path / "data")
    store.data.key_hash = hash_key("clave")
    app = create_app(store)
    await app.initialize()
    harness = Harness(app, calls, monkeypatch)
    harness.files, harness.store = files, store
    yield harness
    await app.shutdown()


def names(calls):
    return [name for name, _ in calls]


@pytest.mark.asyncio
async def test_nothing_reaches_the_agent_before_auth(bot):
    assert await bot.text("hola", STRANGER) == []
    assert await bot.text("/nuevo malo", STRANGER) == []
    assert "sendDocument" not in names(await bot.press("set:mode:auto", STRANGER))
    assert "Usa /auth" in str(await bot.text("/start", STRANGER))
    assert bot.submitted == [] and bot.store.data.chats == {} and bot.cuvo.projects.list() == []


@pytest.mark.asyncio
async def test_auth_deletes_the_key_and_opens_the_chat(bot):
    await bot.text("/auth")
    calls = await bot.text("clave")
    assert names(calls)[0] == "deleteMessage"
    assert "Ana&lt;b&gt;" in str(calls)
    await bot.text("hazme una web")
    assert [i.text for i in bot.submitted] == ["hazme una web"]
    # Otra cuenta no entra solo con la clave.
    await bot.text("/auth clave", STRANGER)
    await bot.text("déjame entrar", STRANGER)
    assert len(bot.submitted) == 1
    await bot.text("/salir")
    await bot.text("sigues ahí?")
    assert len(bot.submitted) == 1


@pytest.mark.asyncio
async def test_settings_panel(bot):
    await bot.text("/auth clave")
    assert "claude-sonnet-5-6" in str(await bot.text("/modelo"))
    for data in ("set:model:claude-sonnet-5-6", "set:effort:max", "set:mode:plan"):
        await bot.press(data)
    await bot.press("set:mode:bypassPermissions")
    await bot.press("set:project:../../etc")
    state = StateStore(bot.store.path.parent).prefs(OWNER)
    assert (state.model, state.effort, state.mode, state.project) == ("claude-sonnet-5-6", "max", "plan", "general")
    await bot.text("/nuevo Mi Web")
    assert bot.store.prefs(OWNER).project == "mi-web"
    for view in ("home", "project", "effort", "mode"):
        assert "editMessageText" in names(await bot.press(f"view:{view}"))


@pytest.mark.asyncio
async def test_env_values_never_come_back(bot):
    await bot.text("/auth clave")
    calls = await bot.text("/env TOKEN=valor-secreto")
    bot.files["content"] = b"OTRA=valor-secreto-2\n"
    document = {"file_id": "f", "file_unique_id": "u", "file_name": ".env", "file_size": 20}
    calls = [*calls, *await bot.text("", document=document), *await bot.text("/env")]
    assert names(calls).count("deleteMessage") == 2
    assert "TOKEN" in str(calls) and "OTRA" in str(calls) and "valor-secreto" not in str(calls)
    assert bot.submitted == []
    assert (settings.WORKSPACE_DIR / "general/.env").read_text() == "TOKEN=valor-secreto\nOTRA=valor-secreto-2\n"


@pytest.mark.asyncio
async def test_photos_reach_claude_as_images(bot):
    await bot.text("/auth clave")
    bot.files["content"] = b"\xff\xd8foto"
    await bot.text("", photo=[{"file_id": "f", "file_unique_id": "u", "width": 9, "height": 9}], caption="como esta")
    incoming = bot.submitted[0]
    assert incoming.images == [("image/jpeg", b"\xff\xd8foto")]
    assert "como esta" in incoming.text and ".cuvo/recibidos/foto-u.jpg" in incoming.text


@pytest.mark.asyncio
async def test_refuses_to_steal_a_token_in_use(bot):
    await check_webhook(bot.app)
    bot.files["webhook"] = "https://otro.run.app/webhook"
    with pytest.raises(SystemExit):
        await check_webhook(bot.app)


@pytest.mark.asyncio
async def test_second_account_enters_only_after_the_owner_approves(bot):
    await bot.text("/auth clave")
    calls = await bot.text("/auth clave", STRANGER)
    assert names(calls)[0] == "deleteMessage"
    asked = [p for n, p in calls if n == "sendMessage" and p["chat_id"] == OWNER]
    assert len(asked) == 1 and f"account:yes:{STRANGER}" in str(asked) and "Beto" in str(asked)

    await bot.press(f"account:yes:{STRANGER}", STRANGER)  # no puede aprobarse a sí misma
    await bot.text("hola", STRANGER)
    assert bot.submitted == []
    assert "Hola, Beto" in str(await bot.press(f"account:yes:{STRANGER}"))
    await bot.text("hola", STRANGER)
    await bot.group("cuvo, hola", STRANGER)
    assert [c for c, *_ in bot.received] == [STRANGER, -5]

    # Aprobada manda igual, pero no gestiona cuentas.
    assert "desde la principal" in str(await bot.text("/cuentas", STRANGER))
    bot.store.data.accounts["9"] = Account("Otro", 0, approved=True)
    await bot.press("account:remove:9", STRANGER)
    assert "9" in bot.store.data.accounts
    assert "sigue dentro" in str(await bot.text("/salir", STRANGER))
    await bot.text("/auth clave", STRANGER)

    assert "Beto" in str(await bot.text("/cuentas"))
    await bot.press(f"account:remove:{STRANGER}")
    await bot.text("sigo?", STRANGER)
    await bot.group("cuvo, sigo?", STRANGER)
    assert len(bot.received) == 2


@pytest.mark.asyncio
async def test_rejecting_never_removes_an_approved_account(bot):
    await bot.text("/auth clave")
    await bot.text("/auth clave", STRANGER)
    assert "alguien tiene tu clave" in str(await bot.press(f"account:no:{STRANGER}"))
    assert "caducó" in str(await bot.press(f"account:yes:{STRANGER}"))
    await bot.text("/auth clave", STRANGER)
    await bot.press(f"account:yes:{STRANGER}")
    await bot.press(f"account:no:{STRANGER}")  # botón viejo
    assert bot.cuvo.auth.is_trusted(STRANGER)
