import os
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
UPDATES = ["message", "callback_query", "my_chat_member"]


class Settings(BaseSettings):
    """Configuración del bot. Se lee de backend/.env, o de los secretos de Cloud Run, y nunca se exporta al entorno del agente."""

    TELEGRAM_BOT_TOKEN: SecretStr = SecretStr("")
    # Opcional: si falta, el SDK usa la sesión de `claude` iniciada en esta máquina.
    ANTHROPIC_API_KEY: SecretStr | None = None
    # Para la nube: lo genera `claude setup-token` y usa los límites de tu plan.
    CLAUDE_CODE_OAUTH_TOKEN: SecretStr | None = None
    # Opcional: cloudinary://<api_key>:<api_secret>@<cloud_name>
    CLOUDINARY_URL: SecretStr | None = None

    # Cloud Run: URL pública del servicio, carpeta donde está montado el bucket y hash de la clave de /auth.
    WEBHOOK_URL: str = ""
    BACKUP_DIR: Path | None = None
    ACCESS_KEY_HASH: str = Field("", pattern=r"^([0-9a-f]{64})?$")
    PORT: int = 8080
    # Cola de Cloud Tasks que despierta al bot: projects/…/locations/…/queues/cuvo. Sin ella no hay recordatorios en la nube.
    TASKS_QUEUE: str = ""

    WORKSPACE_DIR: Path = Path.home() / "CuVo"
    DATA_DIR: Path = Path.home() / ".local" / "share" / "cuvo"

    # Horas sin actividad tras las que hay que repetir /auth.
    SESSION_IDLE_HOURS: float = 12
    # Minutos que una aprobación espera respuesta antes de rechazarse.
    APPROVAL_TIMEOUT_MINUTES: float = 30
    # Quita el webhook del token. Desconecta cualquier otro servicio que lo use.
    TAKE_OVER_WEBHOOK: bool = False
    # Ruta de Chrome/Chromium para las capturas; vacío = detectar.
    CHROME_PATH: str = ""
    # Zona horaria de los recordatorios.
    TIMEZONE: str = "America/Lima"
    LOG_LEVEL: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=os.environ.get("CUVO_ENV_FILE", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    @field_validator("WORKSPACE_DIR", "DATA_DIR")
    @classmethod
    def _expand_home(cls, value: Path) -> Path:
        return value.expanduser()


settings = Settings()
