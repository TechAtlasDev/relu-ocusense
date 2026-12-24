"""Una conversación de Claude ligada a un proyecto."""

import base64
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, HookMatcher, Message, ResultMessage
from claude_agent_sdk.types import CanUseTool

from app.claude import policy, tools
from app.config import settings
from app.memory import Skill, write_plugin

logger = logging.getLogger(__name__)
SYSTEM_PROMPT = (Path(__file__).parent / "defaults.md").read_text("utf-8")


@dataclass
class Prompt:
    text: str
    images: list[tuple[str, bytes]] = field(default_factory=list)  # (tipo MIME, contenido)
    now: str = ""  # la hora local, como la leerá Claude

    def content(self) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode()}}
            for mime, data in self.images
        ]
        if self.now:
            blocks.append({"type": "text", "text": f"[Ahora: {self.now}]"})
        return [*blocks, {"type": "text", "text": self.text}]


def build_options(
    host: tools.ToolHost, can_use_tool: CanUseTool, model: str, effort: str, mode: str, resume: str | None,
    instructions: str, skills: list[Skill],
) -> ClaudeAgentOptions:
    server, tool_names = tools.build(host)
    # Fuera del proyecto: los comandos aislados pueden leerlas, pero no cambiarlas.
    plugin = host.project.resolve().parent / ".skills" / str(host.chat_id)
    write_plugin(plugin, skills)
    env = {
        "CLAUDE_AGENT_SDK_CLIENT_APP": "cuvo",
        **policy.GIT_ENV,
        "TZ": host.zone().key,  # para que `date` y los programas den también la hora del usuario
        # El turno acaba cuando Claude responde: lo que siguiera en segundo plano se perdería al apagarse el servidor.
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    }
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        if secret := getattr(settings, name):
            env[name] = secret.get_secret_value()
    return ClaudeAgentOptions(
        cwd=host.project,
        model=model,
        effort=effort,
        thinking={"type": "adaptive", "display": "summarized"},  # sin esto llega vacío y no se ve qué piensa
        permission_mode=mode,
        resume=resume,
        system_prompt={"type": "preset", "preset": "claude_code", "append": instructions},
        mcp_servers={tools.SERVER: server},
        allowed_tools=[*tool_names, "WebSearch", f"Read(/{plugin}/**)"],
        plugins=[{"type": "local", "path": str(plugin)}],
        skills=[f"cuvo:{s.name}" for s in skills],
        can_use_tool=can_use_tool,
        hooks={"PreToolUse": [HookMatcher(hooks=[policy.pre_tool_hook(host.project)])]},
        sandbox=policy.sandbox(auto_allow=mode != "default"),
        # Ni ajustes, ni hooks, ni conectores del usuario o de un repo clonado: podrían saltarse las aprobaciones.
        setting_sources=[],
        strict_mcp_config=True,
        env=env,
        max_buffer_size=20 * 1024 * 1024,  # las capturas viajan en base64
        stderr=lambda line: logger.debug("claude: %s", line),
    )


class ClaudeSession:
    def __init__(self, options: ClaudeAgentOptions):
        self._client = ClaudeSDKClient(options)
        self._connected = False

    async def ask(self, prompt: Prompt) -> AsyncIterator[Message]:
        if not self._connected:
            await self._client.connect()
            self._connected = True

        async def stream() -> AsyncIterator[dict[str, Any]]:
            yield {"type": "user", "message": {"role": "user", "content": prompt.content()}, "parent_tool_use_id": None}

        await self._client.query(stream())
        async for message in self._client.receive_response():
            yield message
            if isinstance(message, ResultMessage):
                return

    async def interrupt(self) -> None:
        if self._connected:
            await self._client.interrupt()

    async def close(self) -> None:
        if self._connected:
            self._connected = False
            await self._client.disconnect()
