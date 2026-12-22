"""Opciones que se pueden elegir desde Telegram."""

MODELS = {
    "claude-opus-5-6": "Opus 5.6",
    "claude-sonnet-5-6": "Sonnet 5.6",
    "claude-haiku-5-5": "Haiku 5.5",
    "claude-fable-5-2": "Fable 5.2",
}

EFFORTS = {
    "low": "Bajo",
    "medium": "Medio",
    "high": "Alto",
    "xhigh": "Muy alto",
    "max": "Máximo",
}

MODES = {
    "plan": ("🗺 Planificar", "Investiga y propone un plan antes de tocar nada."),
    "default": ("🖐 Preguntar", "Pide permiso para cada edición y cada comando."),
    "acceptEdits": ("⚖️ Equilibrado", "Edita y ejecuta dentro del proyecto. Pregunta si necesita salir de él."),
    "auto": ("🤖 Autónomo", "Un revisor automático decide por ti casi siempre. Úsalo con tareas de confianza."),
}
