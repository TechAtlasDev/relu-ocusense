"""Lo que CuVo recuerda siempre: instrucciones del usuario, globales o de un chat, y skills.

Todo queda en un solo JSON dentro de DATA_DIR, así que viaja al bucket con el resto de ajustes.
"""

import json
import re
import secrets
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.projects import slugify
from app.state import write_private

GLOBAL = "global"
MAX_TEXT, MAX_NOTES = 500, 20
MAX_BODY, MAX_FILES_SIZE, MAX_SKILLS = 20_000, 100_000, 30
# Claude Code ejecuta estas marcas al abrir la skill, antes de que nadie pueda revisarlas.
_RUNS_ON_LOAD = re.compile(r"!`|^\s*```!", re.MULTILINE)


@dataclass
class Skill:
    name: str
    description: str
    body: str
    project: str | None = None  # None = disponible en todos
    files: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.description = " ".join(self.description.split())
        if not self.name or slugify(self.name) != self.name:
            raise ValueError("El nombre solo admite minúsculas, números y guiones.")
        if not self.description or len(self.description) > 400:
            raise ValueError("La descripción es obligatoria y admite hasta 400 caracteres.")
        if not self.body.strip() or len(self.body) > MAX_BODY:
            raise ValueError(f"Las instrucciones son obligatorias y admiten hasta {MAX_BODY} caracteres.")
        if _RUNS_ON_LOAD.search(self.body):
            raise ValueError("Una skill no puede ejecutar comandos al abrirse (!`…`). Escribe el comando como un paso.")
        if sum(map(len, self.files.values())) > MAX_FILES_SIZE:
            raise ValueError(f"Los archivos de una skill no pueden sumar más de {MAX_FILES_SIZE // 1000} KB.")

    def readable(self) -> str:
        """Todo lo que contiene, para que el usuario vea qué aprueba."""
        files = "".join(f"\n\n--- {name} ---\n{content}" for name, content in self.files.items())
        return f"{self.name}\n{self.description}\n\n{self.body.strip()}{files}"


class Memory:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "memory.json"
        self.reload()

    def reload(self) -> None:
        raw = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        self._notes: dict[str, dict[str, str]] = raw.get("notes", {})  # «global» o id del chat -> {id: texto}
        self._skills = {name: Skill(**skill) for name, skill in raw.get("skills", {}).items()}

    def _save(self) -> None:
        skills = {name: asdict(skill) for name, skill in self._skills.items()}
        write_private(self.path, json.dumps({"notes": self._notes, "skills": skills}, indent=2, ensure_ascii=False))

    # --- Instrucciones -----------------------------------------------------------------

    def notes(self, scope: int | str) -> dict[str, str]:
        return dict(self._notes.get(str(scope), {}))

    def find(self, note_id: str, chat_id: int) -> tuple[str, str] | None:
        """(ámbito, texto) de una instrucción que afecte a este chat."""
        return next(((s, t[note_id]) for s in (str(chat_id), GLOBAL) if note_id in (t := self._notes.get(s, {}))), None)

    @staticmethod
    def check_note(text: str) -> str:
        text = " ".join(text.split())
        if not text or len(text) > MAX_TEXT:
            raise ValueError(f"Una instrucción admite entre 1 y {MAX_TEXT} caracteres. Si es más larga, conviértela en una skill.")
        return text

    def add(self, scope: int | str, text: str, replaces: str = "") -> str:
        text, notes = self.check_note(text), self._notes.setdefault(str(scope), {})
        if replaces not in notes and len(notes) >= MAX_NOTES:
            raise ValueError(f"Ya hay {MAX_NOTES} instrucciones ahí. Borra o junta alguna antes.")
        note_id = replaces if replaces in notes else secrets.token_hex(3)
        notes[note_id] = text
        self._save()
        return note_id

    def remove(self, note_id: str, chat_id: int) -> str | None:
        if not (found := self.find(note_id, chat_id)):
            return None
        del self._notes[found[0]][note_id]
        self._save()
        return found[1]

    def migrate(self, old: int, new: int) -> None:
        if str(old) in self._notes:
            self._notes[str(new)] = self._notes.pop(str(old))
            self._save()

    def brief(self, chat_id: int) -> str:
        """Lo que Claude debe tener presente en este chat, o vacío."""
        sections = [
            f"## {title}\n" + "\n".join(f"- [{note_id}] {text}" for note_id, text in notes.items())
            for title, notes in (("En todos los chats", self.notes(GLOBAL)), ("Solo en este chat", self.notes(chat_id)))
            if notes
        ]
        intro = (
            "# Instrucciones permanentes de tu usuario\n"
            "Mandan sobre tus preferencias por defecto, y las de este chat sobre las globales. El código entre corchetes "
            "sirve para `remember` y `forget`; no lo menciones."
        )
        return "\n".join([intro, *sections]) if sections else ""

    # --- Skills ------------------------------------------------------------------------

    def skill(self, name: str) -> Skill | None:
        return self._skills.get(name)

    def skills(self, project: str) -> list[Skill]:
        return [s for _, s in sorted(self._skills.items()) if s.project in (None, project)]

    def save_skill(self, skill: Skill) -> None:
        if skill.name not in self._skills and len(self._skills) >= MAX_SKILLS:
            raise ValueError(f"Ya hay {MAX_SKILLS} skills. Borra alguna antes.")
        self._skills[skill.name] = skill
        self._save()

    def remove_skill(self, name: str) -> bool:
        existed = self._skills.pop(name, None) is not None
        if existed:
            self._save()
        return existed


def write_plugin(folder: Path, skills: list[Skill]) -> None:
    """Deja las skills en `folder` como un plugin de Claude Code.

    Se rehace desde el JSON cada vez que se abre una sesión: si algo cambiara estos archivos, no duraría.
    """
    shutil.rmtree(folder, ignore_errors=True)
    (folder / ".claude-plugin").mkdir(parents=True)
    (folder / ".claude-plugin/plugin.json").write_text(json.dumps({"name": "cuvo", "version": "1.0.0"}))
    for skill in skills:
        home = folder / "skills" / skill.name
        (home / "archivos").mkdir(parents=True)
        body = skill.body.strip()
        if skill.files:
            for name, content in skill.files.items():
                (home / "archivos" / name).write_text(content, "utf-8")
            body += f"\n\n# Archivos de esta skill\nEstán en `{home / 'archivos'}`: {', '.join(skill.files)}. Son de solo lectura."
        # Un texto JSON es también YAML válido: nada de la descripción puede añadir campos.
        description = json.dumps(skill.description, ensure_ascii=False)
        (home / "SKILL.md").write_text(f"---\nname: {skill.name}\ndescription: {description}\n---\n\n{body}\n", "utf-8")
