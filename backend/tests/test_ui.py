import pytest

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
