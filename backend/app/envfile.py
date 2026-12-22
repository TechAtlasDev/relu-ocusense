"""Lectura y fusión de archivos .env sin revelar sus valores."""

import re
from dataclasses import dataclass
from pathlib import Path

from app.projects import Projects, is_env_file
from app.state import write_private

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")

MIN_SECRET_LENGTH = 8
# Estas variables están hechas para acabar en el navegador.
PUBLIC_PREFIXES = ("VITE_", "PUBLIC_", "NEXT_PUBLIC_", "REACT_APP_")


@dataclass
class EnvChange:
    added: list[str]
    updated: list[str]


def parse(text: str) -> dict[str, str]:
    """Devuelve {NOMBRE: línea original}. Admite valores entre comillas de varias líneas."""
    entries: dict[str, str] = {}
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        match = _LINE.match(lines[i])
        if not match:
            i += 1
            continue
        name, value = match.group(1), match.group(2).strip()
        block = [f"{name}={value}"]
        quote = value[:1]
        if quote in ("'", '"') and value.count(quote) == 1:
            closing = next((j for j in range(i + 1, len(lines)) if quote in lines[j]), None)
            if closing is not None:
                block += lines[i + 1 : closing + 1]
                i = closing
        entries[name] = "\n".join(block)
        i += 1
    return entries


def names(path: Path) -> list[str]:
    return list(parse(path.read_text("utf-8"))) if path.exists() else []


def secrets(project: Path) -> dict[str, str]:
    """Valores de los .env del proyecto que no deben acabar en ningún otro sitio."""
    found = {}
    for env in project.glob(".env*"):
        if env.is_file() and is_env_file(env.name):
            for name, line in parse(env.read_text("utf-8", "replace")).items():
                value = line.partition("=")[2].strip().strip("'\"")
                if len(value) >= MIN_SECRET_LENGTH and not name.startswith(PUBLIC_PREFIXES):
                    found[name] = value
    return found


def merge(project: Path, incoming: str, filename: str = ".env") -> EnvChange:
    """Fusiona las variables en el .env del proyecto (0600) y lo deja fuera de git."""
    target = project / filename
    if target.is_symlink():
        raise ValueError(f"{filename} es un enlace simbólico; no lo sobrescribo.")
    new = parse(incoming)
    if not new:
        raise ValueError("No encontré variables con el formato NOMBRE=valor.")
    current = parse(target.read_text("utf-8")) if target.exists() else {}
    change = EnvChange(
        added=[n for n in new if n not in current],
        updated=[n for n in new if n in current and new[n] != current[n]],
    )
    Projects.protect_secrets(project)
    write_private(target, "\n".join((current | new).values()) + "\n")
    return change
