"""Límites del agente: sandbox del sistema operativo y protección de secretos."""

import re
import shutil
import subprocess
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from app.config import BACKEND_DIR, settings
from app.projects import is_env_file

PACKAGE_REGISTRIES = ["registry.npmjs.org", "pypi.org", "files.pythonhosted.org"]
# GitHub es solo de lectura por decisión del usuario: clonar y descargar sí, publicar nunca, ni con una clave pegada en el chat.
GITHUB_READ = ["github.com", "codeload.github.com", "*.githubusercontent.com"]
# Aquí se crean repositorios, versiones y archivos; y el servidor de metadatos da la identidad de la cuenta de Google Cloud.
FORBIDDEN_HOSTS = ["api.github.com", "uploads.github.com", "metadata.google.internal", "169.254.169.254"]
NO_PUBLISH = (
    "No está permitido subir código ni usar la cuenta del servidor. Clonar y descargar repositorios públicos sí: "
    "usa git clone o curl. No busques otra vía para subirlo."
)
_PUBLISH = re.compile(
    r"\bgit(?:\s+(?:-[cC]\s+\S+|--?[\w-]+(?:=\S+)?))*\s+(?:subtree\s+)?(?:push|send-pack)\b"
    r"|\breceive-pack\b"
    rf"|(?<![\w.-])(?:{'|'.join(map(re.escape, FORBIDDEN_HOSTS))})(?![\w-])"
    r"|(?:^|[;&|(`\n])\s*(?:\w+=\S*\s+)*(?:\S*/)?gh(?=\s|$)",  # el comando gh
    re.IGNORECASE,
)
# Segunda barrera: git manda cualquier subida a GitHub a una dirección que no existe, aunque la lance un script.
_NOWHERE = "url.https://subir-no-permitido.invalid/.pushInsteadOf"
_REMOTES = ["https://github.com/", "http://github.com/", "git@github.com:", "ssh://git@github.com/", "git://github.com/"]
GIT_ENV = {"GIT_CONFIG_COUNT": str(len(_REMOTES)), "GIT_TERMINAL_PROMPT": "0"} | {
    name: value for i, remote in enumerate(_REMOTES)
    for name, value in ((f"GIT_CONFIG_KEY_{i}", _NOWHERE), (f"GIT_CONFIG_VALUE_{i}", remote))
}
PATH_FIELDS = ("file_path", "path", "notebook_path")

# Carpetas con credenciales que ninguna herramienta de archivos debe abrir.
_HOME = Path.home()
SECRET_DIRS = [
    BACKEND_DIR,
    settings.DATA_DIR.expanduser(),
    *([settings.BACKUP_DIR] if settings.BACKUP_DIR else []),
    *(
        _HOME / d
        for d in (".ssh", ".aws", ".gnupg", ".config/gh", ".config/gcloud", ".config/cuvo", ".docker", ".kube", ".mozilla")
    ),
    _HOME / ".claude" / ".credentials.json",
    _HOME / ".claude.json",
    _HOME / ".netrc",
    _HOME / ".npmrc",
    _HOME / ".git-credentials",
]

_ENV_IN_COMMAND = re.compile(
    r"""(?:^|[\s/"'=<>(:*])          # empieza una ruta
        [\w.-]*\.env(?:\.[\w-]+)*     # .env, .env.local, prod.env
        (?=$|[\s"';|&)<>*:])""",
    re.VERBOSE,
)
# Comodines que alcanzarían un .env sin nombrarlo: `cat .e*`, `cat .??v`
_DOTFILE_GLOB = re.compile(r"""(?:^|[\s/"'=<])\.(?:e\w*[*?\[]|[?\[])""")


@cache
def isolated() -> bool:
    """Si este sistema permite el sandbox de comandos. Algunos contenedores no lo permiten."""
    if not (shutil.which("bwrap") and shutil.which("socat")):
        return False
    probe = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-all", "true"]
    return subprocess.run(probe, check=False, capture_output=True, timeout=20).returncode == 0


def sandbox(auto_allow: bool) -> dict[str, Any]:
    if not isolated():
        return {"enabled": False}  # review() pide permiso para cada comando
    return {
        "enabled": True,
        "failIfUnavailable": True,
        "autoAllowBashIfSandboxed": auto_allow,
        "network": {
            "allowedDomains": [*PACKAGE_REGISTRIES, *GITHUB_READ],
            "deniedDomains": FORBIDDEN_HOSTS,
        },
        "filesystem": {"denyRead": [str(p) for p in SECRET_DIRS if p.exists()]},
        "credentials": {"envVars": [{"name": n, "mode": "deny"} for n in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")]},
    }


def mentions_env_file(command: str) -> bool:
    if _DOTFILE_GLOB.search(command):
        return True
    for match in _ENV_IN_COMMAND.finditer(command):
        token = match.group().strip(" \t\n\"'=<>(:*").rsplit("/", 1)[-1]
        if token != "process.env" and is_env_file(token):
            return True
    return False


def review(tool: str, args: dict[str, Any], cwd: Path) -> tuple[str, str] | None:
    """Decisión previa a los permisos normales: ("deny" | "ask", motivo) o None."""
    if tool in ("Bash", "Monitor", "WebFetch") and _PUBLISH.search(f"{args.get('command', '')}{args.get('url', '')}"):
        return "deny", NO_PUBLISH
    if tool in ("Bash", "Monitor"):
        if mentions_env_file(str(args.get("command", ""))):
            return "ask", "El comando menciona un archivo .env, que contiene secretos."
        if not isolated():
            return "ask", "Aquí los comandos no se pueden aislar, así que apruebas cada uno."
        return None

    for field in PATH_FIELDS:
        if not (raw := args.get(field)):
            continue
        path = (cwd / Path(str(raw)).expanduser()).resolve()
        if is_env_file(path.name) or is_env_file(Path(str(raw)).name):
            return "deny", "Los .env están protegidos. Usa los nombres de las variables o pide al usuario que use /env."
        if any(path.is_relative_to(secret.resolve()) for secret in SECRET_DIRS):
            return "deny", "Esa ruta contiene credenciales y está protegida."

    if tool in ("Grep", "Glob") and ".env" in f"{args.get('glob', '')} {args.get('pattern', '') if tool == 'Glob' else ''}":
        return "deny", "Los .env están protegidos."
    return None


def pre_tool_hook(cwd: Path) -> Callable:
    async def hook(data: dict[str, Any], _tool_use_id: str | None, _context: Any) -> dict[str, Any]:
        verdict = review(data.get("tool_name", ""), data.get("tool_input") or {}, cwd)
        if verdict is None:
            return {}
        decision, reason = verdict
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": decision,
                "permissionDecisionReason": reason,
            }
        }

    return hook
