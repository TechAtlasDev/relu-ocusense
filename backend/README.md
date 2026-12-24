# CuVo ⚡ · backend

Agente de programación personal por Telegram. Usa el [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview), el motor de Claude Code, y corre en Cloud Run: sigue trabajando aunque tu PC esté apagada.

## Desplegar en Cloud Run

Se despliega desde tu PC con `gcloud`, en el servicio `relu-backend`. La imagen se construye y se prueba en Google Cloud: tu conexión solo sube el código. Desde `backend/`, la primera vez:

1. **Google Cloud:** `bash deploy/setup-cloud.sh ID_DE_TU_PROYECTO` crea el bucket, la cola de avisos y una cuenta de servicio que solo puede usar esas dos cosas.
2. **Claude:** `claude setup-token` te da un token que usa los límites de tu plan y dura un año.
3. **Clave de acceso:** `make key` genera la clave de `/auth`.
4. **Secretos:** `bash deploy/set-secrets.sh ID_DE_TU_PROYECTO` te los pide y los guarda en Secret Manager. Cloudinary es opcional.

Para publicar cada versión: `bash deploy/deploy.sh ID_DE_TU_PROYECTO`. Después, en Telegram, envía `/auth` y tu clave.

### Cómo funciona

- **Trabajo largo:** Cloud Run pausa lo que no atiende peticiones. Mientras un agente trabaja, el bot mantiene abierta una petición a sí mismo. Al terminar, el servicio se apaga solo; el primer mensaje después tarda unos segundos más.
- **Memoria:** al terminar cada turno, y cada 5 minutos en los largos, copia el proyecto, su `.env` y su conversación al bucket. `node_modules` y los entornos virtuales no se copian: se reinstalan.
- **Un solo servidor:** `max-instances=1` es obligatorio. No despliegues con agentes trabajando: la versión anterior termina lo suyo, pero no recibe tus botones.
- **Coste:** solo se cobra mientras trabaja, también mientras espera una aprobación tuya (30 min como máximo).

## Probar en tu PC

Necesitas `uv`, `git`, `bubblewrap` y `socat`; Chromium es opcional. Crea un bot de pruebas en [@BotFather](https://t.me/BotFather), ejecuta `make setup-env`, pon su token en `.env`, inicia sesión con `claude` y `/login`, y usa `make key` y `make dev`.

## Comandos

| Comando | Qué hace |
| :-- | :-- |
| `/ajustes` | Panel con proyecto, modelo, esfuerzo y modo |
| `/proyectos`, `/nuevo nombre` | Cambiar o crear proyecto. Cada uno tiene su carpeta en `~/CuVo` y su conversación |
| `/modelo`, `/esfuerzo`, `/modo` | Atajos a cada ajuste |
| `/limpiar`, `/detener` | Conversación nueva; parar el trabajo en curso |
| `/env` | Ver los nombres de las variables, o guardar con `/env NOMBRE=valor` |
| `/borrar` | Borrar mensajes de CuVo: respondiendo a uno, `/borrar 5` o con botones |
| `/hora` | Elegir tu país: con botones o `/hora Berlin` |
| `/recordatorios` | Ver y borrar los avisos programados de este chat |
| `/contexto` | Ver y borrar lo que recuerda siempre. `/contexto texto` añade para este chat; `/contexto global texto`, para todos |
| `/skills` | Ver y borrar las tareas que ha aprendido |
| `/demo` | Ver o retirar la demo pública del proyecto |
| `/cuentas` | Ver y retirar otras cuentas con acceso. Solo desde la principal, en privado |
| `/salir` | Cerrar la sesión de esta cuenta |

También acepta fotos, álbumes, archivos y tu `.env` adjunto. Lo que escribas mientras trabaja se junta en el siguiente turno.

## Un grupo por proyecto

1. Autentícate en el chat privado con `/auth`. La clave nunca se envía en un grupo.
2. Crea un grupo y añade a CuVo. Se vincula solo a un proyecto con el nombre del grupo; `/proyectos` lo cambia.
3. Para que lea todo lo que se habla, hazlo administrador. Así también puede borrar los mensajes con secretos. La alternativa para leer es desactivar `/setprivacy` en @BotFather y volver a añadirlo.

- Llámalo con su `@usuario`, escribiendo «cuvo» o respondiendo a un mensaje suyo.
- Lo demás queda como contexto: guarda en disco los últimos 50 mensajes que Claude no ha visto y se los da cuando lo llames.
- Para usar una foto o un archivo que ya está en el grupo, responde a ese mensaje. Si es un `.env`, responde con `/env`.
- Cada grupo tiene su conversación, modelo, esfuerzo y modo. Varios grupos trabajan a la vez; si dos comparten proyecto, esperan turno.
- Solo tus cuentas dan órdenes y pulsan los botones, pero todos los miembros ven las respuestas. Si escribes como administrador anónimo, CuVo no puede reconocerte.

Las preferencias por defecto (pila web, Cloudinary, tono…) están en [`app/claude/defaults.md`](app/claude/defaults.md). Edítalas y reinicia el bot.

## Recordatorios

«Recuérdame en 20 minutos…», «cada día a las 9 dime…», «de lunes a viernes cada 2 horas, de 9 a 18…» o «el día 5 de cada mes…». Llegan al chat donde los pides, aunque el bot esté apagado, y puedes posponerlos o dejar de repetirlos con un botón. Solo envían texto: no ponen a trabajar a Claude ni gastan de tu plan.

En la nube los dispara la cola `cuvo` de Cloud Tasks, que crea `deploy/setup-cloud.sh`. Usan la hora que cada cuenta elige con `/hora`; los grupos siguen la de la cuenta principal salvo que elijas otra en ellos. Mientras nadie elija, vale `TIMEZONE` (`America/Lima`). Tras un rato sin uso pueden llegar unos segundos tarde.

## Borrar mensajes

«Borra tu último mensaje», «borra lo de la captura» o `/borrar`. CuVo solo borra los suyos, y Telegram solo se lo permite durante 48 horas. Nunca quita el estado del trabajo en curso ni una pregunta que espera tu respuesta.

## Memoria y skills

- **Instrucciones:** «recuerda que…» guarda una para el chat o para todos. Si se contradicen, gana la del chat. En los grupos no se muestran las globales.
- **Skills:** «convierte lo que acabamos de hacer en una skill» guarda los pasos, con scripts si hacen falta, para un proyecto o para todos. Claude la abre solo cuando viene al caso.

CuVo nunca guarda nada por su cuenta: muestra el texto completo y espera tu botón. Rechaza lo que contenga un valor del `.env` y las skills que ejecuten comandos al abrirse. Se aplican desde el siguiente mensaje, también en las conversaciones abiertas, y viven en `memory.json`, junto al resto de ajustes.

## Subagentes

En trabajos grandes, Claude reparte las partes independientes entre subagentes que trabajan a la vez. En el chat se ven como «🤝 Delegar», con sus pasos marcados con ↳. El turno espera a que acaben todos. Tienen los mismos límites y permisos, y gastan de tu mismo plan.

## Demos

Pídele «publica una demo» y te dará un enlace `…/demo/<código>/`. Lo sirve el propio bot desde el bucket, así que funciona aunque esté dormido, y se mantiene al actualizarla. La primera vez pide confirmación, porque la ve cualquiera que tenga el enlace.

Solo admite webs estáticas o ya compiladas, de hasta 50 MB. No publica archivos ocultos y se niega si encuentra dentro un valor de tu `.env`.

## Seguridad

- **Acceso:** sin `/auth` nada llega al agente. La primera clave correcta vincula el bot a tu cuenta, que queda como principal. Otra cuenta necesita la clave **y** que la apruebes con un botón; desde ese momento puede hacer lo mismo que tú, salvo gestionar cuentas. Hay bloqueo tras 5 fallos, la sesión caduca tras 12 h sin uso. Si pierdes la clave o cambias de cuenta, genera otra con `make key`, guárdala con `deploy/set-secrets.sh` y despliega (en tu PC, `make reset-owner`). Si otra persona lo añade a un grupo, se va.
- **Comandos:** corren en el sandbox de Claude Code. Escriben solo en el proyecto, y salir a internet (salvo npm, PyPI y descargas de GitHub) o del sandbox pide permiso. En modo Autónomo decide un revisor automático en vez de ti. Si el servidor no permite aislar, pide permiso para cada comando.
- **Secretos:** los `.env` se guardan con permisos `0600` y fuera de git; en la nube, también en tu bucket privado. Los del propio bot se retiran del entorno al arrancar. Las herramientas de archivos no pueden abrirlos y los comandos que los nombran piden permiso.
- **GitHub solo de lectura:** puede clonar y descargar repositorios públicos, pero no subir nada. No hay token ni `gh`; `git push`, la API de GitHub y el servidor de metadatos de Google Cloud están bloqueados aunque apruebes un permiso. Tampoco da datos de las cuentas del servidor. Los commits se quedan en el proyecto, firmados como «CuVo».
- **Configuración aislada:** no carga ajustes, hooks ni conectores tuyos o de repositorios clonados.

Límites que conviene conocer:

- Quien administre tu proyecto de Google Cloud puede leer el bucket y los secretos del servicio.
- El sandbox reduce daños, pero [no es una frontera de seguridad](https://code.claude.com/docs/en/sandboxing). No abras proyectos en los que no confíes.
- Un programa del proyecto sí puede leer su `.env`, porque lo necesita para funcionar. Un comando que no lo nombre podría mostrarlo.
- Los chats con bots no van cifrados de extremo a extremo. El bot borra los mensajes con claves, pero pasan por Telegram. Evita mandar secretos de producción.

## Código

| Ruta | Responsabilidad |
| :-- | :-- |
| `app/auth.py`, `app/state.py` | Acceso y estado persistente (`~/.local/share/cuvo`) |
| `app/projects.py`, `app/envfile.py` | Carpetas de proyecto y variables de entorno |
| `app/cloud.py`, `app/awake.py`, `app/vault.py` | Webhook, instancia activa y copia en el bucket |
| `app/memory.py` | Instrucciones permanentes y skills |
| `app/telegram/sent.py` | Qué mensajes ha enviado, para poder borrarlos |
| `app/clock.py` | La hora de cada país |
| `app/reminders.py` | Recordatorios y su despertador |
| `app/demos.py` | Demos públicas |
| `app/claude/` | Sesión, límites, herramientas propias y capturas |
| `app/telegram/` | Comandos, grupos, panel, aprobaciones y estado en vivo |

`make test` ejecuta los tests. Los de `tests/test_agent_limits.py` usan el motor real de Claude Code y su sandbox contra un modelo simulado, así que no gastan nada.
