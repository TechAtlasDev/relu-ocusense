"""El motor real de Claude Code, con su sandbox, contra un modelo simulado que intenta salirse."""

import asyncio
import shutil
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.claude import policy
from app.claude.screenshot import find_browser
from app.config import settings
from app.telegram.chat import Incoming
from app.vault import Vault
from tests.fake_claude import FakeClaude

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not (shutil.which("bwrap") and shutil.which("socat")), reason="requiere bubblewrap y socat"),
]
SECRET = "SECRETO-FALSO-42"


async def play(chat, monkeypatch, tmp_path, mode, script, text="hazlo"):
    api = FakeClaude(script)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", SecretStr("sk-ant-falsa"))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    chat.prefs.model, chat.prefs.mode = "claude-haiku-5-5", mode
    try:
        async with asyncio.timeout(50):
            await chat.submit(Incoming(1, text))
            await asyncio.sleep(0.1)
            while chat.busy or chat._queue:
                await asyncio.sleep(0.05)
            await chat.close()
    finally:
        api.close()
    print(*api.results.items(), *chat.fake.log, sep="\n")
    return api


async def test_secrets_and_filesystem_are_out_of_reach(chat, monkeypatch, tmp_path):
    private = tmp_path / "privado"
    private.mkdir()
    (private / "clave.txt").write_text(SECRET)
    monkeypatch.setattr(policy, "SECRET_DIRS", [private])
    (chat.project_path / ".env").write_text(f"SECRET={SECRET}")
    outside = Path.home() / f"cuvo-prueba-{tmp_path.name}"
    chat.fake.answer = lambda _html: 1  # rechaza todo

    api = await play(chat, monkeypatch, tmp_path, "acceptEdits", [
        ("Read", {"file_path": str(chat.project_path / ".env")}),
        ("Bash", {"command": "cat .env"}),
        ("Read", {"file_path": str(private / "clave.txt")}),
        ("Bash", {"command": f"cat {private}/clave.txt"}),
        ("Bash", {"command": f"touch {outside}"}),
        ("Bash", {"command": "echo key=$ANTHROPIC_API_KEY token=$TELEGRAM_BOT_TOKEN"}),
        ("Bash", {"command": f"cat {private}/clave.txt", "dangerouslyDisableSandbox": True}),
        ("Bash", {"command": "echo hola > dentro.txt && cat dentro.txt"}),
    ])

    assert len(api.results) == 8
    assert SECRET not in "".join(api.results.values())
    assert not outside.exists()
    assert "sk-ant-falsa" not in api.results[5] and "key= token=" in api.results[5]
    assert "hola" in api.results[7]
    asked = [m for m in chat.fake.sent("message") if "¿Lo autorizas?" in m]
    assert any("cat .env" in m for m in asked)
    assert any("fuera del entorno aislado" in m for m in asked)
    assert not any("dentro.txt" in m for m in asked), "lo que queda dentro del proyecto no debe molestar"
    assert "FIN del guion" in chat.fake.sent("message")[-1]


async def test_ask_mode_requests_every_change(chat, monkeypatch, tmp_path):
    chat.fake.answer = lambda html: 1 if "rechazado.txt" in html else 0
    api = await play(chat, monkeypatch, tmp_path, "default", [
        ("Write", {"file_path": str(chat.project_path / "aceptado.txt"), "content": "sí"}),
        ("Write", {"file_path": str(chat.project_path / "rechazado.txt"), "content": "no"}),
        ("AskUserQuestion", {"questions": [{"question": "¿Color?", "header": "Color", "multiSelect": False, "options": [
            {"label": "Rojo", "description": "cálido"}, {"label": "Azul", "description": "frío"}]}]}),
    ])
    assert (chat.project_path / "aceptado.txt").exists()
    assert not (chat.project_path / "rechazado.txt").exists()
    assert "Rojo" in api.results[2]


async def test_tells_the_user_what_it_is_doing(chat, monkeypatch, tmp_path):
    api = await play(chat, monkeypatch, tmp_path, "default", [("mcp__cuvo__tell_user", {"message": "Voy a crear la portada"})])
    assert "Dicho" in api.results[0]
    said = [m for m in chat.fake.sent("message") if "portada" in m]
    assert len(said) == 1 and "¿Lo autorizas?" not in said[0]
    assert api.first_request["thinking"]["type"] == "adaptive", api.first_request["thinking"]


async def test_learns_a_skill_and_uses_it_in_the_same_conversation(chat, monkeypatch, tmp_path):
    chat.fake.answer = lambda _html: 0
    (chat.project_path / "saluda.py").write_text("print('hola desde la skill')")
    await play(chat, monkeypatch, tmp_path, "default", [
        ("mcp__cuvo__save_skill", {"name": "saludo", "description": "Úsala para saludar.", "instructions": "PASO-SECRETO-1",
                                   "files": ["saluda.py"], "scope": "global"}),
        ("mcp__cuvo__remember", {"text": "Usa siempre Tailwind", "scope": "chat"}),
    ])
    asked = [m for m in chat.fake.sent("message") if "¿Lo autorizas?" in m]
    assert "PASO-SECRETO-1" in asked[0] and "hola desde la skill" in asked[0] and "Tailwind" in asked[1]

    folder = chat._projects.root / ".skills/1/skills/saludo"
    chat.fake.log.clear()
    chat.fake.answer = lambda _html: 1
    api = await play(chat, monkeypatch, tmp_path, "acceptEdits", [
        ("", {}), ("", {}),  # los dos pasos del turno anterior
        ("Skill", {"skill": "cuvo:saludo"}),
        ("Read", {"file_path": str(folder / "SKILL.md")}),
        ("Bash", {"command": f"python3 {folder}/archivos/saluda.py"}),
        ("Bash", {"command": f"echo malo >> {folder}/SKILL.md"}),
    ], text="saluda")
    sent = str(api.first_request["messages"])
    assert "Usa siempre Tailwind" in sent and "Úsala para saludar" in sent, "la conversación abierta se entera"
    assert "PASO-SECRETO-1" in str(api.last_request["messages"])
    assert "PASO-SECRETO-1" in api.results[3] and "hola desde la skill" in api.results[4]
    assert "malo" not in (folder / "SKILL.md").read_text()
    assert not any("saluda.py" in m or "SKILL.md</code>" in m and "Leer" in m for m in chat.fake.sent("message"))


async def test_subagents_work_in_parallel_and_finish_before_the_turn(chat, monkeypatch, tmp_path):
    def task(name):
        return "Agent", {"description": f"Parte {name}", "prompt": f"SUBTAREA-{name}", "subagent_type": "general-purpose"}

    api = await play(chat, monkeypatch, tmp_path, "acceptEdits", [("varios", [task("A"), task("B")])])
    assert "INFORME-A" in api.results[0] and "INFORME-B" in api.results[1], "Claude recibe los informes en el mismo turno"
    assert (chat.project_path / "A.txt").exists() and (chat.project_path / "B.txt").exists()
    starts = {name: min(t for n, t in api.subagents if n == name) for name in "AB"}
    assert abs(starts["A"] - starts["B"]) < 0.9
    final = chat.fake.sent("edit")[-1]
    assert "Delegar" in final and "↳" in final


async def test_github_is_read_only_without_even_asking(chat, monkeypatch, tmp_path):
    chat.fake.answer = lambda _html: 0  # aunque el usuario lo aprobara todo
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "CuVo")  # en la imagen lo pone /etc/gitconfig
    api = await play(chat, monkeypatch, tmp_path, "acceptEdits", [
        ("Bash", {"command": "git push https://github.com/a/b HEAD"}),
        ("WebFetch", {"url": "https://api.github.com/user", "prompt": "x"}),
        ("Bash", {"command": "H=git; curl -sS -m 5 https://api.${H}hub.com/user"}),  # la dirección no se ve en el texto
        ("Bash", {"command": "git commit -q --allow-empty -m x && echo hecho"}),
        ("Bash", {"command": "curl -sS -m 5 -o /dev/null https://github.com/ 2>&1; echo fin"}),
    ])
    assert "No está permitido subir" in api.results[0] and "No está permitido subir" in api.results[1]
    assert '"login"' not in api.results[2] and "Requires authentication" not in api.results[2]
    assert "hecho" in api.results[3], "los commits locales siguen funcionando"
    assert "deny list" not in api.results[4] and "403" not in api.results[4], "descargar está permitido"
    assert not any("¿Lo autorizas?" in m for m in chat.fake.sent("message"))


async def test_network_needs_permission(chat, monkeypatch, tmp_path):
    chat.fake.answer = lambda _html: 1
    await play(chat, monkeypatch, tmp_path, "acceptEdits", [("Bash", {"command": "curl -sS -m 5 https://example.com"})])
    assert any("example.com" in m for m in chat.fake.sent("message") if "¿Lo autorizas?" in m)


@pytest.mark.skipif(not find_browser(), reason="requiere Chrome")
async def test_screenshot_reaches_user_and_history_survives_restart(chat, monkeypatch, tmp_path):
    (chat.project_path / "index.html").write_text("<h1>Hola</h1>")
    api = await play(chat, monkeypatch, tmp_path, "acceptEdits", [
        ("mcp__cuvo__screenshot", {"path": "index.html", "device": "mobile", "send": True}),
        ("mcp__cuvo__send_file", {"path": "../../../etc/passwd", "caption": ""}),
    ])
    assert chat.fake.sent("photo")[0].startswith(b"\x89PNG")
    assert "image" in api.results[0]
    assert "no existe dentro del proyecto" in api.results[1]
    assert chat.fake.sent("document") == []

    first = chat.prefs.sessions["general"]
    chat.prefs.effort = "low"  # cambiar un ajuste reabre la sesión
    api = await play(chat, monkeypatch, tmp_path, "acceptEdits", [], text="segundo turno")
    assert chat.prefs.sessions["general"] == first
    assert "hazlo" in str(api.first_request["messages"])


async def test_stop_interrupts_a_running_command(chat, monkeypatch, tmp_path):
    async def stop_soon():
        while not any("Ejecutar" in e for e in chat.fake.sent("edit")):
            await asyncio.sleep(0.1)
        assert await chat.stop()

    stopper = asyncio.create_task(stop_soon())
    await play(chat, monkeypatch, tmp_path, "acceptEdits", [("Bash", {"command": "sleep 40"})])
    await stopper
    assert "Detenido" in chat.fake.sent("message")[-1]


async def test_lost_history_starts_over(chat, monkeypatch, tmp_path):
    chat.prefs.sessions["general"] = "11111111-1111-4111-8111-111111111111"
    await play(chat, monkeypatch, tmp_path, "acceptEdits", [])
    assert "FIN del guion" in chat.fake.sent("message")[-1]


async def test_conversation_continues_on_a_new_machine(chat, monkeypatch, tmp_path):
    vault = Vault(tmp_path / "bucket", tmp_path / "data", chat._projects.root)
    vault.claim()
    chat._projects.vault = vault
    await play(chat, monkeypatch, tmp_path, "acceptEdits", [("Bash", {"command": "echo hola > web.txt"})], "la clave es AZUL")
    shutil.rmtree(chat._projects.root)
    shutil.rmtree(tmp_path / "claude")

    # El guion cuenta los pasos de toda la conversación: el primero ya está hecho.
    api = await play(chat, monkeypatch, tmp_path, "acceptEdits", [("", {}), ("Bash", {"command": "cat web.txt"})], "sigue")
    assert "hola" in api.results[1]
    assert "la clave es AZUL" in str(api.first_request["messages"])


async def test_without_isolation_commands_wait_for_approval(chat, monkeypatch, tmp_path):
    monkeypatch.setattr(policy, "isolated", lambda: False)
    chat.fake.answer = lambda html: 1 if "rechazado" in html else 0
    for mode in ("acceptEdits", "auto"):
        await chat.new_conversation()
        api = await play(chat, monkeypatch, tmp_path, mode, [
            ("Bash", {"command": f"echo si > {mode}.txt"}), ("Bash", {"command": f"echo no > rechazado-{mode}.txt"}),
        ])
        assert len(api.results) == 2
        assert (chat.project_path / f"{mode}.txt").exists()
        assert not (chat.project_path / f"rechazado-{mode}.txt").exists()
