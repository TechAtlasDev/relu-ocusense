"""Demos públicas: qué se publica, qué no, y cómo se sirve."""

import httpx
import pytest

from app import demos
from app.claude import tools
from app.clock import default_zone
from app.config import settings
from app.reminders import Reminders
from app.vault import Vault
from tests.test_bot import OWNER, bot, names  # noqa: F401
from tests.test_cloud import Cloud


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_URL", "https://cuvo.test")
    monkeypatch.setattr(settings, "BACKUP_DIR", tmp_path / "bucket")
    return demos.configured()


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "ws/tienda"
    (folder / "dist/assets").mkdir(parents=True)
    (folder / "dist/index.html").write_text('<script src="./assets/a.js"></script><a href="//x.com">é</a>')
    (folder / "dist/assets/a.js").write_text("hola()")
    (folder / "dist/otra.html").write_text("otra")
    return folder


def code(url):
    return url.rstrip("/").rsplit("/", 1)[1]


def test_link_is_stable_secret_and_removable(site, project):
    assert site.url("tienda") is None
    url = site.publish(project, project / "dist")
    assert url.startswith("https://cuvo.test/demo/") and "tienda" not in url
    assert site.read(code(url), "")[0].startswith(b"<script") and site.read(code(url), "otra")[0] == b"otra"
    (project / "dist/index.html").write_text("versión 2")
    assert site.publish(project, project / "dist") == url
    assert site.read(code(url), "")[0].decode() == "versión 2"
    # Otro bot, con otro token, no comparte enlaces.
    assert demos.Demos(site._folder, "https://cuvo.test", "otro")._code("tienda") != code(url)
    assert site.remove("tienda") and site.read(code(url), "") is None and site.url("tienda") is None


def test_hidden_files_and_links_outside_never_go_public(site, project, tmp_path):
    (tmp_path / "privado.txt").write_text("x")
    (project / "dist/fuera.txt").symlink_to(tmp_path / "privado.txt")
    for name in (".env", "prod.env", ".oculto"):
        (project / "dist" / name).write_text("A=1")
    url = site.publish(project, project / "dist")
    assert [site.read(code(url), n) for n in ("fuera.txt", ".env", "prod.env", ".oculto")] == [None] * 4


@pytest.mark.parametrize(("name", "content", "reason"), [
    ("assets/a.js", 'const k = "sk-secreto-123"', "API_KEY"),
    ("index.html", '<script type="module" src="/assets/a.js"></script>', "--base=./"),
    ("package.json", "{}", "código fuente"),
])
def test_refuses_what_would_leak_or_break(site, project, name, content, reason):
    (project / ".env").write_text('API_KEY="sk-secreto-123"\nVITE_URL=https://api.test')
    (project / "dist/otra.html").write_text("https://api.test")  # las variables públicas sí pueden aparecer
    site.publish(project, project / "dist")
    (project / "dist" / name).write_text(content)
    with pytest.raises(ValueError, match=reason) as error:
        site.publish(project, project / "dist")
    assert "sk-secreto" not in str(error.value)


@pytest.mark.asyncio
async def test_first_publication_needs_confirmation(site, project):
    asked, answers = [], [False, True]

    async def confirm(question):
        asked.append(question)
        return answers.pop(0)

    captured = {}
    original = tools.create_sdk_mcp_server
    tools.create_sdk_mcp_server = lambda name, tools: captured.update({t.name: t.handler for t in tools})
    try:
        tools.build(tools.ToolHost(project, None, confirm, None, None, 1, None, Reminders(project), None, dict, None, default_zone, None))
    finally:
        tools.create_sdk_mcp_server = original
    publish = captured["publish_demo"]
    assert (await publish({"folder": "dist"}))["is_error"] and site.url("tienda") is None
    assert not (await publish({"folder": "dist"}))["is_error"]
    assert not (await publish({"folder": "dist"}))["is_error"] and len(asked) == 2, "actualizar no vuelve a preguntar"
    assert (await publish({"folder": "../.."}))["is_error"]
    await captured["remove_demo"]({})
    assert site.url("tienda") is None


@pytest.mark.asyncio
async def test_anyone_can_open_it_but_only_the_owner_removes_it(site, bot, project):  # noqa: F811
    site = demos.configured()  # con el token que usa el bot de la prueba
    url = site.publish(project, project / "dist")
    async with Cloud(bot, Vault(None, project, project)) as cloud, httpx.AsyncClient(base_url=cloud.url) as http:
        base = f"/demo/{code(url)}"
        page = await http.get(f"{base}/")
        assert page.status_code == 200 and "é" in page.text and page.headers["x-robots-tag"] == "noindex"
        assert "javascript" in (await http.get(f"{base}/assets/a.js")).headers["content-type"]
        for bad in (f"{base}/.env", f"{base}/%2e%2e/{code(url)}.zip", f"{base}/no", "/demo/%2e%2e/x", f"/demo/{'0' * 24}/"):
            assert (await http.get(bad)).status_code == 404, bad
        assert (await http.get(base)).status_code == 307, "sin barra final se redirige"

        await bot.text("/auth clave")
        bot.store.prefs(OWNER).project = "tienda"
        assert url in str(await bot.text("/demo"))
        await bot.press("undemo:tienda", user=8)
        assert (await http.get(f"{base}/")).status_code == 200
        await bot.press("undemo:tienda")
        assert (await http.get(f"{base}/")).status_code == 404
        assert "no tiene demo" in str(await bot.text("/demo"))
