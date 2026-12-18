# Contexto del Proyecto — SpotDL Studio

Este archivo resume la arquitectura, decisiones técnicas, invariantes de seguridad y flujos de trabajo de **SpotDL Studio** para mantener consistencia en futuras sesiones de desarrollo.

## 1. Propósito y Stack

**SpotDL Studio** es una aplicación web local ligera (Linux Ubuntu/Debian) que actúa como interfaz gráfica sobre la herramienta CLI `spotdl` instalada a nivel de sistema mediante `pipx`.

- **Backend:** Python 3, FastAPI, Uvicorn, `asyncio` (subprocesos no bloqueantes + WebSocket `/ws/logs` + SSE `/api/events`).
- **Frontend:** HTML5, CSS3 (modo oscuro minimalista y responsivo) y JavaScript puro (`app/static/`). **No usar Node.js, Webpack, Vite ni frameworks compilados.**
- **Persistencia:** SQLite local en `~/.local/share/spotdl-studio/spotdl_studio.db` (configurable mediante `SPOTDL_STUDIO_DB`).
- **Dependencias del sistema:** `spotdl` (vía `pipx`, típicamente en `~/.local/bin`) y `ffmpeg`. **Nunca agregar ni instalar `spotdl` dentro de `.venv` ni en `requirements.txt`.**

## 2. Mapa de Archivos

```text
spotdl-studio/
├── AGENTS.md                # Este archivo de contexto del proyecto
├── README.md                # Guía de instalación y uso
├── requirements.txt         # Dependencias Python del servidor y pruebas (sin spotdl)
├── run.sh                   # Prepara .venv, instala requirements.txt y arranca en 127.0.0.1:8000
├── app/
│   ├── main.py              # Fábrica create_app(), endpoints REST, FS, audio stream, WS y SSE
│   ├── manager.py           # Health check, PathGuard, constructor CLI seguro y DownloadManager
│   ├── storage.py           # Persistencia SQLite (preferences + downloads) y migraciones
│   └── static/
│       ├── index.html       # Estructura semántica y modal nativo <dialog>
│       ├── styles.css       # Tema oscuro, scrollbars, tabla responsiva con @container
│       └── app.js           # Controlador JS puro, WebSocket en vivo, reproductor y explorador
└── tests/
    └── test_manager.py      # Pruebas unitarias y de integración con mocks (pytest)
```

## 3. Funcionalidades Clave

- **Health Check (`GET /api/health`):** Verifica `spotdl` y `ffmpeg` con `shutil.which` añadiendo `~/.local/bin` al `PATH` y comprueba sus versiones ejecutándolos en subproceso. Detecta tanto binarios faltantes como entornos `pipx` rotos tras actualizaciones de Python.
- **Descarga desde Spotify o texto (`POST /api/downloads`):** Entrada multilínea (canciones, álbumes, playlists de Spotify o texto como `Korn Blind`), encolando cada línea individualmente hacia `spotdl download`.
- **Opciones configurables:**
  - Formatos: `mp3` (defecto), `m4a`, `flac`, `opus`, `wav`.
  - Bitrates: `128k`, `192k`, `256k`, `320k` (defecto).
  - Plantillas `--output`:
    - `flat`: `{title}.{output-ext}`
    - `artist_album`: `{artist}/{album}/{track-number} - {title}.{output-ext}`
    - `playlist`: `{list-name}/{title}.{output-ext}`
  - Flags opcionales: omitir existentes (`--overwrite skip` vs `force`), letras sincronizadas (`--generate-lrc`), álbum completo asociado a cada canción (`--fetch-albums`).
- **Selector visual de destino (`GET /api/fs/list`, `POST /api/fs/mkdir`):** Carpeta por defecto `~/Music/spotdl` (creada automáticamente), navegación por `~`, `~/Music`, `~/Downloads`, `/media`, `/run/media` y `/mnt`, subida al directorio padre y creación de subcarpetas.
- **Cola secuencial, consola en vivo y protección anti-bloqueo:**
  - Procesa **1 tarea a la vez** con estados `queued`, `downloading`, `completed`, `error`, `cancelled`.
  - Perfiles en `SAFETY_PROFILES`: `safe` (defecto: 1 hilo, pausas entre pistas/tareas, descanso de lote cada 5 tareas), `ultra_safe` (límite `500K`, pausas más largas, descanso cada 3 tareas) y `normal`.
  - Detección automática de límites `429` con enfriamiento (respetando `Retry-After` o backoff exponencial), pausa inmediata de la cola ante avisos anti-bot / CAPTCHA, y **guardia de montaje externo (`check_external_mount`)** que verifica `/run/media`, `/media` y `/mnt` antes y durante cada descarga para pausar y reencolar automáticamente si el disco USB se desconecta o falla por E/S.
  - Control manual (`POST /api/queue/pause`, `POST /api/queue/resume`), cancelación con `SIGTERM` (`POST /api/downloads/{id}/cancel`) y reintento (`POST /api/downloads/{id}/retry`).
- **Catálogo de álbumes por lotes (`/api/catalog/*`):** Para playlists masivas (miles de canciones), extrae y deduplica los álbumes únicos una sola vez desde la URL de playlist (vía `spotapi.PublicPlaylist` usando el intérprete Python del `spotdl` del sistema) o sin conexión desde CSV de Exportify / `.spotdl`, los guarda en SQLite (`album_catalog`) con estado sincronizado con la cola (`pending`, `queued`, `downloading`, `completed`, `error`, `skipped`), permite filtrar por cantidad de temas en la playlist y excluir `Various Artists`, encolar tandas manuales (5–30 álbumes) o activar el **modo desatendido (`/api/catalog/auto/start`, `/api/catalog/auto/stop`)** que avanza automáticamente álbum por álbum hasta terminar con descansos largos configurables entre ciclos.
- **Historial y reproductor integrado:** Historial persistente en SQLite + listado (`GET /api/audio/list`) y streaming seguro con soporte HTTP `Range` (`GET /api/audio/stream`) para el reproductor HTML5 `<audio>`.

## 4. Invariantes de Seguridad y Privacidad (No Romper)

1. **Sin `shell=True`:** Invocar `spotdl` y herramientas del sistema únicamente con `asyncio.create_subprocess_exec` pasando argumentos como lista.
2. **Prevención de inyección de opciones en `spotdl`:**
   - Rechazar consultas que empiecen por `-` (`sanitize_query`).
   - Pasar `--yt-dlp-args` siempre con sintaxis `=` (`--yt-dlp-args=...`) para evitar que el `argparse` de `spotdl` interprete valores que comienzan con `--` (como `--no-cookies`) como flags de `spotdl`.
3. **Confinamiento estricto de rutas (`PathGuard`):**
   - Toda ruta en `/api/fs/*`, `/api/audio/*`, `/api/preferences` y `/api/downloads` debe resolverse con `pathlib.Path.resolve()` y validarse con `is_relative_to()` contra `~`, `/media` y `/mnt` (bloqueando `..` y symlinks externos).
   - `/api/audio/stream` solo sirve archivos regulares cuya extensión pertenezca a `AUDIO_EXTENSIONS`.
4. **Anonimato y respeto a límites:**
   - Nunca usar `--user-auth` ni `--cookie-file`; mantener siempre `--headless` y `--no-cookies`.
   - Enmascarar credenciales de proxy en logs y previews con `mask_proxy_url`.
   - Ante verificaciones anti-bot / CAPTCHA, pausar la cola automáticamente; nunca intentar evadirlas.
5. **Frontend seguro y accesible:**
   - Construir nodos dinámicos con `document.createElement` y `.textContent` (no inyectar logs, rutas ni nombres de archivo con `innerHTML`).
   - Mantener el modal de carpetas como `<dialog closedby="any">` nativo con `showModal()` y fallback JS para navegadores sin `closedBy`.

## 5. Convenciones al Extender el Proyecto

Al añadir una nueva opción de descarga o preferencia:
1. **`app/storage.py`:** Agregar valor por defecto en `DEFAULT_PREFERENCES`, columna en `downloads` y migración idempotente vía `PRAGMA table_info(downloads)` + `ALTER TABLE` en `_init_db()`.
2. **`app/manager.py`:** Actualizar `build_spotdl_command()`, `enqueue_batch()`, `retry_job()` y `_execute_job()`.
3. **`app/main.py`:** Añadir el campo en `DownloadBatchRequest` y `PreferencesUpdateRequest` con validación.
4. **`app/static/`:** Agregar el control accesible en `index.html`, estilos en `styles.css` y sincronización en `app.js`.
5. **`tests/test_manager.py`:** Añadir pruebas con mocks cubriendo el flag generado, persistencia/migración y comportamiento en cola.

## 6. Comandos de Desarrollo y Verificación

```bash
# Arrancar servidor local (crea/actualiza .venv y levanta en http://127.0.0.1:8000)
./run.sh

# Ejecutar suite completa de pruebas unitarias e integración (con mocks)
.venv/bin/pytest -v

# Verificar sintaxis JavaScript del frontend
node --check app/static/app.js

# Si spotdl falla tras una actualización de Python del sistema:
pipx reinstall spotdl
```
