"""Cloud Run: la copia, la instancia despierta y el webhook, con un servidor de verdad en local."""

import asyncio
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from app import awake as awake_module
from app.auth import AuthManager, AuthResult, hash_key
from app.awake import Awake, derive
from app.claude import policy
from app.cloud import adopt_key, build_server
from app.config import settings
from app.projects import Projects
from app.state import StateStore
from app.telegram import chat as chat_module
from app.telegram.chat import Chat, Incoming
from app.telegram.group_history import GroupHistory
from app.vault import Vault
from tests.test_bot import OWNER, bot, names  # noqa: F401


def machine(tmp_path, name, monkeypatch):
    """Una instancia nueva, con el disco vacío y el mismo bucket."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / name / "claude"))
    vault = Vault(tmp_path / "bucket", tmp_path / name / "data", tmp_path / "ws")
    vault.claim()
    return vault, Projects(tmp_path / "ws", vault)


def wipe(tmp_path):
    subprocess.run(["rm", "-rf", tmp_path / "ws"], check=True)


def test_a_new_instance_recovers_everything(tmp_path, monkeypatch):
    vault, projects = machine(tmp_path, "a", monkeypatch)
    path = projects.ensure("tienda")
    (path / "index.html").write_text("hola")
    (path / ".env").write_text("CLAVE=1")
    (path / ".env").chmod(0o600)
    (path / "node_modules/x").mkdir(parents=True)
    vault._conversations("tienda").mkdir(parents=True)
    (vault._conversations("tienda") / "s1.jsonl").write_text("charla")
    store = StateStore(tmp_path / "a/data")
    store.prefs(-5).project = "tienda"
    store.save()
    vault.save("tienda")
    vault.sync_data()

    wipe(tmp_path)
    vault, projects = machine(tmp_path, "b", monkeypatch)
    assert projects.list() == ["tienda"]
    assert StateStore(tmp_path / "b/data").prefs(-5).project == "tienda"
    path = projects.ensure("tienda")
    assert (path / "index.html").read_text() == "hola"
    assert (path / ".env").stat().st_mode & 0o777 == 0o600
    assert (path / ".git").is_dir() and not (path / "node_modules").exists()
    assert (vault._conversations("tienda") / "s1.jsonl").read_text() == "charla"


def test_two_instances_take_turns_without_losing_settings(tmp_path, monkeypatch):
    """Al desplegar conviven dos: lo que guarda una lo ve la otra, atienda quien atienda."""
    pair = []
    for name in "ab":
        vault, _ = machine(tmp_path, name, monkeypatch)
        store, history = StateStore(tmp_path / name / "data"), GroupHistory(tmp_path / name / "data")
        vault.on_reload += [store.reload, history.reload]
        pair.append((vault, store, history))
    for i in range(6):
        vault, store, history = pair[i % 2]
        vault.claim()
        assert len(store.data.chats) == i
        store.prefs(i + 1).project = f"p{i}"
        store.save()
        history.add(-1, "Ana", f"m{i}.", "hoy")
        vault.sync_data()
    vault, store, history = pair[0]
    vault.claim()
    assert [p.project for p in store.data.chats.values()] == [f"p{i}" for i in range(6)]
    assert history.take(-1).count("\n") == 5
    # Quien no ha recargado no pisa lo de la otra.
    pair[1][1].save()
    pair[1][0].sync_data()
    vault.sync_data()
    assert len(StateStore(tmp_path / "bucket/data").data.chats) == 6


def test_picks_up_work_finished_by_the_previous_instance(tmp_path, monkeypatch):
    vault, projects = machine(tmp_path, "a", monkeypatch)
    path = projects.ensure("tienda")
    assert not vault.refresh("tienda"), "sin cambios ajenos no se toca el disco"
    other = Vault(tmp_path / "bucket", tmp_path / "b/data", tmp_path / "ws2")
    Projects(tmp_path / "ws2", other).ensure("tienda")
    (tmp_path / "ws2/tienda/nuevo.txt").write_text("de la otra")
    other.save("tienda")
    assert vault.refresh("tienda") and (path / "nuevo.txt").read_text() == "de la otra"
    assert not vault.refresh("tienda")


def test_a_broken_copy_is_never_replaced_by_an_empty_project(tmp_path, monkeypatch):
    _, projects = machine(tmp_path, "a", monkeypatch)
    (tmp_path / "bucket/projects/tienda.tar.gz").write_bytes(b"roto")
    with pytest.raises(subprocess.CalledProcessError):
        projects.ensure("tienda")
    assert (tmp_path / "bucket/projects/tienda.tar.gz").read_bytes() == b"roto"


def test_key_and_session_survive_restarts_until_the_key_changes(tmp_path):
    store = StateStore(tmp_path)
    adopt_key(store, hash_key("una"))
    assert AuthManager(store, 3600).login(7, "una") is AuthResult.OK
    again = StateStore(tmp_path)
    adopt_key(again, hash_key("una"))
    assert AuthManager(again, 3600).is_authenticated(7)
    adopt_key(again, hash_key("otra"))
    assert not AuthManager(again, 3600).is_authenticated(7) and again.data.owner_id is None


def test_secrets_leave_the_process_environment(tmp_path):
    code = (
        "import os, sys; sys.path.insert(0, os.getcwd())\n"
        "from app import cloud; cloud.hide_secrets()\n"
        "from app.config import settings\n"
        "print(settings.TELEGRAM_BOT_TOKEN.get_secret_value(), b'123:abc' in open('/proc/self/environ','rb').read())"
    )
    script = tmp_path / "s.py"
    script.write_text(code)
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "TELEGRAM_BOT_TOKEN": "123:abc"}
    out = subprocess.run(
        [sys.executable, script], env=env, capture_output=True, text=True, check=False, cwd=Path(__file__).parent.parent
    )
    assert out.stdout.split() == ["123:abc", "False"], out.stderr
    assert (tmp_path / ".config/cuvo/env").stat().st_mode & 0o777 == 0o600


def test_without_isolation_every_command_needs_approval(monkeypatch):
    monkeypatch.setattr(policy, "isolated", lambda: False)
    assert policy.sandbox(True) == {"enabled": False}
    assert policy.review("Bash", {"command": "ls"}, Path("/tmp"))[0] == "ask"


class Cloud:
    """El servidor en un puerto local, como lo vería Cloud Run."""

    def __init__(self, bot, vault):  # noqa: F811
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.awake = Awake(self.url, "clave")
        self.secret = derive(bot.app.bot.token, "webhook")
        server = build_server(bot.app, vault, self.awake, self.url)
        self.server = uvicorn.Server(uvicorn.Config(server, port=self.port, log_level="warning", timeout_graceful_shutdown=1))

    async def __aenter__(self):
        self.task = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.02)
        return self

    async def __aexit__(self, *_):
        self.server.should_exit = True
        await self.task


async def eventually(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "no llegó a cumplirse"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_webhook_only_accepts_telegram_and_ignores_repeats(bot, tmp_path):  # noqa: F811
    vault = Vault(tmp_path / "bucket", settings.DATA_DIR, settings.WORKSPACE_DIR)
    vault.claim()
    async with Cloud(bot, vault) as cloud, httpx.AsyncClient() as http:
        registered = next(p for n, p in bot.calls if n == "setWebhook")
        assert registered["url"] == f"{cloud.url}/telegram" and registered["secret_token"] == cloud.secret
        update = {"update_id": 1, "message": {
            "message_id": 1, "date": 1, "text": "/auth clave", "chat": {"id": OWNER, "type": "private"},
            "from": {"id": OWNER, "is_bot": False, "first_name": "Ana"},
            "entities": [{"type": "bot_command", "offset": 0, "length": 5}],
        }}
        bot.calls.clear()
        for headers in ({}, {"x-telegram-bot-api-secret-token": "falso"}):
            assert (await http.post(f"{cloud.url}/telegram", json=update, headers=headers)).status_code == 403
        assert bot.calls == []
        for _ in range(2):
            headers = {"x-telegram-bot-api-secret-token": cloud.secret}
            assert (await http.post(f"{cloud.url}/telegram", json=update, headers=headers)).status_code == 200
        assert names(bot.calls).count("deleteMessage") == 1
        assert StateStore(tmp_path / "bucket/data").data.owner_id == OWNER
        assert (await http.get(f"{cloud.url}/awake")).status_code == 403


@pytest.mark.asyncio
async def test_stays_awake_exactly_while_there_is_work(bot, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(awake_module, "RENEW_SECONDS", 0.2)
    async with Cloud(bot, Vault(None, tmp_path, tmp_path)) as cloud:
        awake = cloud.awake
        await awake.enter()
        assert awake._holds
        first = set(awake._holds)
        end = time.monotonic() + 0.7
        while time.monotonic() < end:  # se renueva sin quedarse nunca sin petición abierta
            assert awake._holds
            await asyncio.sleep(0.005)
        assert not first & set(awake._holds)
        await awake.enter()
        awake.leave()
        await asyncio.sleep(0.05)
        assert awake._holds, "queda otro trabajo en marcha"
        awake.leave()
        await eventually(lambda: not awake._holds)
        # Trabajo que llega justo mientras se cierra la última petición.
        for _ in range(30):
            await awake.enter()
            assert awake._holds
            awake.leave()
            await asyncio.sleep(0)
        await eventually(lambda: not awake._holds and awake._task.done())


@pytest.mark.asyncio
async def test_insists_until_the_request_reaches_its_own_instance(bot, tmp_path, monkeypatch):  # noqa: F811
    async with Cloud(bot, Vault(None, tmp_path, tmp_path)) as cloud:
        real, answers = cloud.awake.check, [409, 409]  # las dos primeras caen en otra instancia
        monkeypatch.setattr(cloud.awake, "check", lambda headers: answers.pop() if answers else real(headers))
        await asyncio.wait_for(cloud.awake.enter(), 4)
        assert not answers and cloud.awake._holds
        cloud.awake.leave()
        await eventually(lambda: not cloud.awake._holds)


@pytest.mark.asyncio
async def test_a_turn_holds_the_instance_until_the_copy_is_saved(chat, tmp_path, monkeypatch):
    events = []

    class Spy(Awake):
        async def enter(self):
            events.append("despierta")

        def leave(self):
            events.append("descansa")

    async def ask(*_):
        events.append("trabaja")
        await asyncio.sleep(0.05)

    chat._awake = Spy()
    monkeypatch.setattr(Chat, "_ask", ask)
    monkeypatch.setattr(chat._projects.vault, "save", lambda _p: events.append("copia"))
    await chat.submit(Incoming(1, "hola"))
    await eventually(lambda: "descansa" in events)
    await chat.close()
    # El trabajo suelta la instancia antes que la copia, pero siempre queda alguien sujetándola hasta el final.
    assert events.index("trabaja") < events.index("copia") and events[-2:] == ["copia", "descansa"]
    held = [sum({"despierta": 1, "descansa": -1}.get(e, 0) for e in events[: i + 1]) for i in range(len(events))]
    assert held[-1] == 0 and all(n > 0 for n in held[:-1])


def test_only_uploads_what_changed(tmp_path, monkeypatch):
    vault, projects = machine(tmp_path, "a", monkeypatch)
    path = projects.ensure("tienda")
    talk = vault._conversations("tienda")
    talk.mkdir(parents=True)
    copies = tmp_path / "bucket/projects/tienda.tar.gz", tmp_path / "bucket/conversations/tienda.tar.gz"
    (talk / "s1.jsonl").write_text("uno")
    vault.save("tienda")
    project, version = copies[0].stat().st_mtime_ns, (tmp_path / "bucket/projects/tienda.version").read_text()
    vault.save("tienda")
    assert (tmp_path / "bucket/projects/tienda.version").read_text() == version, "sin cambios no se sube nada"
    (talk / "s1.jsonl").write_text("uno y dos")
    (path / "node_modules").mkdir()
    vault.save("tienda")
    assert copies[0].stat().st_mtime_ns == project, "hablar no vuelve a subir el proyecto"
    (path / "web.html").write_text("hola")
    vault.save("tienda")
    assert copies[0].stat().st_mtime_ns != project
    # Al recuperarlo tampoco se vuelve a subir, y la conversación es la última.
    wipe(tmp_path)
    vault, projects = machine(tmp_path, "b", monkeypatch)
    projects.ensure("tienda")
    assert (vault._conversations("tienda") / "s1.jsonl").read_text() == "uno y dos"
    before = copies[0].stat().st_mtime_ns
    vault.save("tienda")
    assert copies[0].stat().st_mtime_ns == before


def test_the_copy_is_prepared_on_disk_and_leaves_nothing_behind(tmp_path, monkeypatch):
    """En Cloud Run /tmp ocupa memoria: una copia grande podría dejar sin ella a los agentes."""
    vault, projects = machine(tmp_path, "a", monkeypatch)
    (projects.ensure("tienda") / "a.txt").write_text("hola")
    vault._conversations("tienda").mkdir(parents=True)
    (vault._conversations("tienda") / "s1.jsonl").write_text("charla")
    prepared, listed, copy = [], [], shutil.copyfile

    def spy(source, target):
        prepared.append(Path(source))
        listed.append(projects.list())
        return copy(source, target)

    monkeypatch.setattr("app.vault.shutil.copyfile", spy)
    vault.save("tienda")
    assert len(prepared) == 2 and all(p.is_relative_to(tmp_path / "ws") for p in prepared)
    assert listed == [["tienda"], ["tienda"]]  # la carpeta temporal no aparece como proyecto
    assert [p.name for p in (tmp_path / "ws").iterdir()] == ["tienda"]


def test_restores_copies_made_before_conversations_went_apart(tmp_path, monkeypatch):
    vault, projects = machine(tmp_path, "a", monkeypatch)
    path = projects.ensure("tienda")
    talk = vault._conversations("tienda")
    talk.mkdir(parents=True)
    (talk / "s1.jsonl").write_text("vieja")
    subprocess.run(["tar", "-czf", tmp_path / "bucket/projects/tienda.tar.gz", "-C", path.parent, "./tienda",
                    "-C", talk.parent, f"./{talk.name}"], check=True)
    wipe(tmp_path)
    vault, projects = machine(tmp_path, "b", monkeypatch)
    projects.ensure("tienda")
    assert (vault._conversations("tienda") / "s1.jsonl").read_text() == "vieja"


@pytest.mark.asyncio
async def test_a_slow_copy_does_not_delay_the_next_message(chat, tmp_path, monkeypatch):
    vault = Vault(tmp_path / "bucket", tmp_path / "data", chat._projects.root)
    vault.claim()
    chat._projects.vault = vault
    chat._projects.ensure("general")
    release, copying, turns = threading.Event(), threading.Event(), []

    def slow(*_):
        copying.set()
        assert release.wait(10)
        return False

    async def ask(*_):
        turns.append(time.monotonic())

    monkeypatch.setattr(vault, "_upload", slow)
    monkeypatch.setattr(Chat, "_ask", ask)
    try:
        await chat.submit(Incoming(1, "hola"))
        await eventually(copying.is_set)
        async with asyncio.timeout(2):  # lo mismo que hace el webhook con cada mensaje
            await asyncio.to_thread(vault.claim)
            await chat.refresh()
            await chat.submit(Incoming(2, "otra"))
            await asyncio.to_thread(vault.sync_data)
            await eventually(lambda: len(turns) == 2)
    finally:
        release.set()
        await chat.close()


@pytest.mark.asyncio
async def test_says_so_when_waking_up_takes_long(chat, monkeypatch):
    monkeypatch.setattr(chat_module, "RESTORE_NOTICE_SECONDS", 0.05)
    monkeypatch.setattr(chat._projects.vault, "refresh", lambda _p: time.sleep(0.2))
    await chat.refresh()
    assert "recupero el proyecto" in chat.fake.sent("message")[-1]
