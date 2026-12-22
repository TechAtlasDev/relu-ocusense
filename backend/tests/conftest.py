import asyncio
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import settings
from app.projects import Projects
from app.state import StateStore
from app.telegram.chat import Chat


class FakeBot:
    """Telegram de mentira: registra lo que se envía y pulsa los botones según `answer`."""

    def __init__(self):
        self.log: list[tuple] = []
        self.answer = lambda html: None  # valor del botón que se pulsa, o None para no responder
        self.interactions = None
        self._id = 100

    def sent(self, kind: str) -> list:
        return [entry[1] for entry in self.log if entry[0] == kind]

    async def send_message(self, _chat_id, text, reply_markup=None, **_):
        self._id += 1
        self.log.append(("message", text))
        data = reply_markup.inline_keyboard[0][0].callback_data if reply_markup else ""
        if data.startswith("ask:") and (value := self.answer(text)) is not None:
            query = SimpleNamespace(
                data=f"ask:{data.split(':')[1]}:{value}", answer=AsyncMock(), edit_message_reply_markup=AsyncMock()
            )
            loop = asyncio.get_running_loop()
            loop.call_soon(lambda: loop.create_task(self.interactions.on_button(query)))
        return SimpleNamespace(message_id=self._id)

    async def edit_message_text(self, text, *_, **__):
        self.log.append(("edit", text))
        return True

    async def delete_message(self, _chat_id, message_id):
        self.log.append(("delete", message_id))
        return True

    async def send_photo(self, _chat_id, content, **_):
        self.log.append(("photo", content))
        return True

    async def send_document(self, _chat_id, _content, filename=None, **_):
        self.log.append(("document", filename))
        return True

    async def set_message_reaction(self, _chat_id, _message_id, reaction):
        self.log.append(("reaction", reaction))
        return True

    async def send_chat_action(self, *_):
        return True


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", None)
    monkeypatch.setattr(settings, "CLOUDINARY_URL", None)
    bot = FakeBot()
    chat = Chat(bot, 1, StateStore(tmp_path / "data"), Projects(tmp_path / "ws"), defaultdict(asyncio.Lock))
    bot.interactions = chat.interactions
    chat.fake = bot
    return chat
