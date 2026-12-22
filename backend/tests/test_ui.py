import asyncio

import pytest
from claude_agent_sdk import ResultMessage

from app.telegram import ui
from app.telegram.chat import Chat, Incoming
from app.telegram.ui import LiveStatus, describe_tool, split_markdown
from app.utils.formatter import markdown_to_telegram_v2


def test_split_reopens_code_blocks_and_loses_nothing():
    code = "\n".join(f"linea {i}" for i in range(400))
    chunks = split_markdown(f"Intro\n```python\n{code}\n```\nFin", limit=1000)
    assert len(chunks) > 1
    assert all(c.count("```") % 2 == 0 and len(c) <= 1010 for c in chunks)
    assert all(f"linea {i}" in "\n".join(chunks) for i in range(400))
    assert split_markdown("x" * 2500, limit=1000) == ["x" * 1000, "x" * 1000, "x" * 500]


def test_money_and_shell_variables_are_not_latex():
    assert markdown_to_telegram_v2("cuesta $5 y luego $10") == "cuesta $5 y luego $10"
    assert "`" not in markdown_to_telegram_v2("usa $HOME y $PATH")


def test_backslashes_in_code_are_escaped():
    assert markdown_to_telegram_v2(r"`a\b`") == r"`a\\b`"


def test_tool_labels_escape_nothing_dangerous():
    assert describe_tool("Read", {"file_path": "/a/b/index.html"}) == ("📖 Leer", "index.html")
    assert describe_tool("Inventada", {}) == ("🔧 Usar", "Inventada")


@pytest.mark.asyncio
async def test_status_collapses_with_steps_escaped(chat):
    status = LiveStatus(chat.fake, 1)
    await status.start()
    for i in range(300):
        status.step("Bash", {"command": f"echo <b>{i}</b>"})
    await status.finish("✅", "listo")
    final = chat.fake.sent("edit")[-1]
    assert len(final) < 4096
    assert "&lt;b&gt;299" in final and "<b>299" not in final


@pytest.mark.asyncio
async def test_progress_goes_to_the_chat_and_status_stays_below(chat, monkeypatch):
    monkeypatch.setattr(ui, "GROUP_TICK_SECONDS", 0.05)
    monkeypatch.setattr(ui, "GROUP_SAY_SECONDS", 0.3)
    status = LiveStatus(chat.fake, -1)
    await status.start()
    await status.say("Voy a rehacer el menú")
    kinds = [(kind, str(value)) for kind, value in chat.fake.log]
    assert "menú" in kinds[1][1] and "Leyendo" in kinds[2][1] and kinds[3] == ("delete", "101")
    # Lo que llega seguido se junta en un solo mensaje, sin perder nada.
    await status.say("uno")
    await status.say("dos")
    assert not any("uno" in m for m in chat.fake.sent("message"))
    await asyncio.sleep(0.5)
    assert [m for m in chat.fake.sent("message") if "uno" in m and "dos" in m]
    await status.say("último")
    status.step("mcp__cuvo__tell_user", {"message": "x"})
    await status.finish("✅", "listo")
    assert "último" in chat.fake.sent("message")[-1] and status.step_count == 0


@pytest.mark.asyncio
async def test_a_message_during_work_gets_an_answer(chat, monkeypatch):
    release = asyncio.Event()

    async def ask(self, _prompt, _project, status):
        status.step("Write", {"file_path": "index.html"})
        await release.wait()
        return ResultMessage("success", 1, 1, False, 1, "s", result="ok")

    monkeypatch.setattr(Chat, "_ask", ask)
    await chat.submit(Incoming(1, "haz una web"))
    await asyncio.sleep(0.05)
    assert chat.fake.sent("reaction") == ["👀"]
    await chat.submit(Incoming(2, "¿cómo vas?"))
    answer = chat.fake.sent("message")[-1]
    assert "Anotado" in answer and "index.html" in answer
    release.set()
    await asyncio.sleep(0.1)
    await chat.close()
