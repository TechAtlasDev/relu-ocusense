import os
import subprocess
from pathlib import Path

import pytest

from app import envfile
from app.claude import policy
from app.projects import Projects, inside, is_env_file, slugify


def test_env_merge_keeps_existing_and_reports_only_names(tmp_path):
    project = Projects(tmp_path).ensure("web")
    envfile.merge(project, "A=1\nB=2\n")
    change = envfile.merge(project, 'export B=3\n# comentario\nC="x=y"\nPEM="linea1\nlinea2"\n')
    assert (change.added, change.updated) == (["C", "PEM"], ["B"])
    assert (project / ".env").read_text() == 'A=1\nB=3\nC="x=y"\nPEM="linea1\nlinea2"\n'
    assert (project / ".env").stat().st_mode & 0o777 == 0o600
    assert ".env" in (project / ".gitignore").read_text().splitlines()


def test_env_rejects_garbage_and_symlinks(tmp_path):
    project = Projects(tmp_path / "ws").ensure("web")
    with pytest.raises(ValueError):
        envfile.merge(project, "hola qué tal")
    victim = tmp_path / "victima"
    victim.write_text("intacta")
    (project / ".env").symlink_to(victim)
    with pytest.raises(ValueError):
        envfile.merge(project, "A=1")
    assert victim.read_text() == "intacta"


def test_project_names_cannot_escape(tmp_path):
    projects = Projects(tmp_path / "ws")
    for bad in ("../fuera", "/etc", "", "a/b", "Con Espacios"):
        with pytest.raises(ValueError):
            projects.path(bad)
    assert slugify("Mi Página Ñandú!") == "mi-pagina-nandu"


def test_inside_follows_symlinks(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    (root / "atajo").symlink_to("/etc")
    assert inside(root, "a.txt") == root / "a.txt"
    assert inside(root, "../x") is None
    assert inside(root, "atajo/passwd") is None


@pytest.mark.parametrize("name,secret", [
    (".env", True), (".env.local", True), ("prod.env", True), (".env.example", False), ("env.ts", False), ("environment", False),
])
def test_is_env_file(name, secret):
    assert is_env_file(name) is secret


@pytest.mark.parametrize("command,sensitive", [
    ("cat .env", True), ("cat ./app/.env.local|head", True), ("source '.env'", True), ("cat .e*", True),
    ("git add -f .env", True), ("grep X <.env", True), ("cp .env.example .env", True),
    ("cat .env.example", False), ("grep process.env src/a.ts", False), ("echo import.meta.env.VITE_X", False),
    ("npm run build", False), ("sed 's/.*//' a.txt", False),
])
def test_commands_touching_env_files(command, sensitive):
    assert policy.mentions_env_file(command) is sensitive


def test_file_tools_cannot_open_credentials(tmp_path):
    def verdict(tool, **args):
        result = policy.review(tool, args, tmp_path)
        return result and result[0]

    assert verdict("Read", file_path=".env") == "deny"
    assert verdict("Read", file_path=str(Path.home() / ".ssh/id_ed25519")) == "deny"
    assert verdict("Read", file_path="~/.claude/.credentials.json") == "deny"
    assert verdict("Grep", pattern="KEY", glob=".env*") == "deny"
    assert verdict("Read", file_path="src/index.ts") is None
    assert verdict("Grep", pattern="process.env") is None


@pytest.mark.parametrize(("tool", "args", "blocked"), [
    ("Bash", {"command": "gh repo create x --push"}, True),
    ("Bash", {"command": "cd web && GH_TOKEN=x gh api user"}, True),
    ("Bash", {"command": "git push git@github.com:yo/x.git"}, True),
    ("Bash", {"command": "cd a && git -C web -c user.name=x --no-pager push origin main"}, True),
    ("Bash", {"command": "git subtree push --prefix dist origin main"}, True),
    ("Bash", {"command": "curl -X POST https://api.github.com/user/repos", "dangerouslyDisableSandbox": True}, True),
    ("WebFetch", {"url": "http://metadata.google.internal/computeMetadata/v1/project/"}, True),
    ("Bash", {"command": "git clone --depth 1 https://github.com/a/b .cuvo/b"}, False),
    ("Bash", {"command": "curl https://raw.githubusercontent.com/a/b/main/SKILL.md"}, False),
    ("WebFetch", {"url": "https://github.com/a/b"}, False),
    ("Bash", {"command": "git commit -m 'no push yet' && git stash push && echo weigh gh.txt"}, False),
])
def test_github_can_be_read_but_never_published_to(tmp_path, monkeypatch, tool, args, blocked):
    monkeypatch.setattr(policy, "isolated", lambda: True)
    assert policy.review(tool, args, tmp_path) == (("deny", policy.NO_PUBLISH) if blocked else None)


def test_git_itself_refuses_to_publish_to_github(tmp_path):
    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, env=os.environ | policy.GIT_ENV, capture_output=True, text=True, check=False)

    git("init", "-q")
    for url in ("https://github.com/yo/x", "git@github.com:yo/x.git"):
        git("remote", "remove", "origin")
        git("remote", "add", "origin", url)
        assert "no-permitido.invalid" in git("remote", "get-url", "--push", "origin").stdout
        assert git("remote", "get-url", "origin").stdout.strip() == url
