# 🛠️ Backend Técnico - CuVo Bot ⚡🤖

Documentación técnica y arquitectura de código para el backend del bot de Telegram **CuVo ⚡🤖**.

---

## 📌 Arquitectura del Backend

El backend está construido en **Python 3.12+** utilizando una arquitectura orientada a grafos con **LangGraph** y la API de **Google Gemini** (`gemini-3.6-flash`), integrada asíncronamente con la **Telegram Bot API**.

```mermaid
graph TD
    Telegram[📱 Telegram Bot API] <--> Handlers[📥 app/handlers/general.py]
    Handlers <--> HistoryBuffer[📦 app/services/group_history.py: Últimos 50 mensajes]
    Handlers <--> LLMService[⚡ app/services/llm.py: Streaming]
    LLMService <--> LangGraph[🧠 app/services/agent.py: StateGraph ReAct]
    LangGraph <--> Tools[⚙️ app/tools/: Calculadora / Búsqueda Web / Lector Web]
```

---

## ⚙️ Componentes Clave del Código

| Directorio / Archivo | Función Principal |
| :--- | :--- |
| **`main.py`** | Punto de entrada del bot (FastAPI + Webhook de Telegram). |
| **`app/config.py`** | Gestión de configuración y secretos mediante `pydantic-settings`. |
| **`app/services/agent.py`** | Grafo `StateGraph` de LangGraph, memoria persistente por usuario/chat (`MemorySaver`) y prompt del sistema de CuVo. |
| **`app/services/group_history.py`** | `GroupHistoryManager`: Buffer circular en memoria con los últimos 50 mensajes por grupo. |
| **`app/services/llm.py`** | Servicio que invoca el grafo en modo streaming (`astream`) y emite las deltas y eventos de uso de herramientas. |
| **`app/handlers/general.py`** | Manejador de eventos de Telegram. Administra la detección de menciones/replies en grupos, inyección de contexto y streaming. |
| **`app/tools/calculator.py`** | Herramienta `@tool` `calculate_expression` para cálculos matemáticos. |
| **`app/tools/browser.py`** | Herramientas `@tool` `search_web` (DuckDuckGo) y `read_webpage` (extracción limpia de contenido web). |
| **`app/utils/formatter.py`** | Formateador y balanceador de sintaxis Markdown para evitar errores de renderizado en Telegram. |

---

## 👥 Comportamiento en Grupos de Telegram

- **Buffer de contexto:** CuVo registra en memoria los últimos **50 mensajes** enviados en cada grupo (`[HH:MM] @usuario: mensaje`).
- **Filtrado pasivo:** Si los usuarios conversan entre sí sin mencionar a CuVo, el bot almacena los mensajes sin responder.
- **Invocación inteligente:** Cuando un usuario menciona a CuVo (`@CuVoBot`, `cuvo` o mediante respuesta/reply directa), CuVo inyecta automáticamente el historial reciente previo como contexto y emite su respuesta informada.

> **Importante:** Para que Telegram envíe todos los mensajes del grupo al webhook, debes deshabilitar el Privacy Mode en [@BotFather](https://t.me/botfather) (`/setprivacy` -> seleccionar el bot -> `Disable`).

---

## 🧪 Pruebas Automatizadas

El backend incluye una suite completa de unit tests con `pytest` y `pytest-asyncio`.

```bash
# Ejecutar todas las pruebas
uv run pytest

# Ejecutar un módulo específico
uv run pytest tests/test_group_history.py -v
```

---

## 🐳 Contenedor Docker para Cloud Run

El archivo `Dockerfile` en este directorio compila una imagen ligera basada en `python:3.12-slim` e instala las dependencias en el sistema con `uv pip install --system`.

- **Puerto Expuesto:** `8080` (configurado mediante la variable `PORT`).
- **Comando de Ejecución:** `python main.py`.
