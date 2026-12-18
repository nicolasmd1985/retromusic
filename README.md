# SpotDL Studio

Interfaz web local, ligera e interactiva en modo oscuro sobre la herramienta CLI [`spotdl`](https://github.com/spotDL/spotify-downloader) instalada en Linux mediante `pipx`.

Diseñada sin Node.js ni bundlers (Python + FastAPI + HTML5/CSS3/JS puro + SQLite) para gestionar desde descargas puntuales hasta bibliotecas masivas de cientos o miles de álbumes hacia discos internos o unidades USB externas.

## Características

- **Verificación inicial (`/api/health`)**: comprueba disponibilidad y versión de `spotdl` y `ffmpeg` (incluyendo `~/.local/bin` en `PATH`) y muestra alertas claras con comandos de instalación o reparación si falta alguna herramienta o si el entorno `pipx` requiere reinstalación.
- **Panel de descarga flexible**: admite enlaces de Spotify (canciones, álbumes, playlists) y búsquedas por texto (uno por línea), delegando la resolución completa a `spotdl download`.
- **Opciones configurables**: formato (`mp3`, `m4a`, `flac`, `opus`, `wav`), bitrate (`128k`–`320k`), plantillas de salida (`--output`), omitir existentes (`--overwrite skip`), letras sincronizadas (`.lrc` con `--generate-lrc`) y descarga del álbum completo asociado a cada canción (`--fetch-albums`).
- **Selector visual de carpeta de destino**: explorador modal nativo (`<dialog>`) conectado a `/api/fs/list` y `/api/fs/mkdir` con accesos rápidos a `~`, `~/Music`, `~/Downloads` y unidades externas montadas en `/media`, `/run/media` y `/mnt`, restringido estrictamente mediante `pathlib.Path.resolve()`.
- **Cola asíncrona y consola en vivo**: ejecución secuencial no bloqueante con `asyncio.create_subprocess_exec` (sin `shell=True`), streaming de `stdout`/`stderr` sin ANSI en tiempo real por WebSocket (`/ws/logs`) y fallback SSE (`/api/events`), cancelación con `SIGTERM` y reintento de tareas.
- **Protección anti-bloqueo y modo anónimo**:
  - Ejecuta `spotdl` siempre sin cuenta personal ni cookies (`--headless`, `--no-cookies`).
  - Perfiles de ritmo configurables: **Seguro** (defecto), **Ultra cauteloso** (1 hilo, tope de 500 KB/s, pausas aleatorias entre pistas y descansos de lote) y **Normal**.
  - Detección automática de límites `429` con enfriamiento (respetando `Retry-After` o backoff exponencial) y pausa inmediata de la cola si aparece verificación anti-bot.
  - Soporte opcional de proxy HTTP/HTTPS (con credenciales enmascaradas en logs y previews).
- **Protección de discos externos USB**: verifica automáticamente que el punto de montaje bajo `/run/media`, `/media` o `/mnt` siga montado y con permisos de escritura antes y durante cada descarga; ante desconexión o error de E/S, reencola la tarea y pausa la cola sin crear carpetas falsas en el disco interno.
- **Catálogo de álbumes por lotes y modo desatendido**: extrae y deduplica todos los álbumes únicos de una playlist pública de Spotify (o sin conexión desde CSV de Exportify / archivos `.spotdl`), los persiste en SQLite con filtros por prioridad (cantidad de canciones en la playlist), exclusión de `Various Artists`, encolado manual por tandas o **modo desatendido automático** con descansos largos configurables entre ciclos.
- **Historial persistente y reproductor integrado**: persistencia SQLite (`~/.local/share/spotdl-studio/spotdl_studio.db`) con recuperación automática tras reinicios + reproductor HTML5 `<audio>` con streaming seguro y soporte HTTP `Range` (`/api/audio/stream`).

## Estructura del proyecto

```text
spotdl-studio/
├── app/
│   ├── main.py          # Servidor FastAPI, endpoints REST, explorador FS, catálogo y WebSocket/SSE
│   ├── manager.py       # Cola asíncrona, constructor CLI seguro, PathGuard y protección anti-bloqueo
│   ├── storage.py       # Persistencia SQLite de historial, preferencias y catálogo de álbumes
│   └── static/
│       ├── index.html   # Interfaz semántica HTML5 + modal nativo <dialog>
│       ├── styles.css   # Modo oscuro minimalista y tabla responsiva con container queries
│       └── app.js       # Controlador Vanilla JS, WebSocket en vivo y reproductor <audio>
├── tests/
│   └── test_manager.py  # Suite de pruebas unitarias e integración con mocks (pytest)
├── .github/workflows/
│   └── ci.yml           # Integración continua con pytest y validación de sintaxis JS
├── AGENTS.md            # Contexto técnico, invariantes de seguridad y convenciones del proyecto
├── requirements.txt     # Dependencias Python del servidor y pruebas (sin spotdl)
├── run.sh               # Script ejecutable que prepara .venv y arranca en 127.0.0.1:8000
└── LICENSE
```

## Requisitos del sistema (Ubuntu/Debian)

Instala `python3`, `ffmpeg` y `spotdl` a nivel de sistema (vía `pipx`):

```bash
sudo apt update && sudo apt install -y python3 python3-venv ffmpeg pipx
pipx install spotdl
pipx ensurepath
```

> **Nota:** `spotdl` nunca se instala dentro del entorno virtual `.venv` del proyecto; SpotDL Studio lo invoca como subproceso del sistema.

## Arranque rápido

```bash
git clone <URL_DE_TU_REPO>
cd spotdl-studio
./run.sh
```

El script `run.sh` crea `.venv`, instala las dependencias de `requirements.txt` y levanta el servidor en:

```text
http://127.0.0.1:8000
```

Puedes cerrar el navegador mientras las descargas están en curso: la cola y el modo desatendido corren en el servidor local mientras la terminal de `./run.sh` permanezca abierta.

### Variables de entorno opcionales

| Variable | Por defecto | Descripción |
| :--- | :--- | :--- |
| `SPOTDL_STUDIO_HOST` | `127.0.0.1` | Interfaz de escucha de Uvicorn |
| `SPOTDL_STUDIO_PORT` | `8000` | Puerto HTTP local |
| `SPOTDL_STUDIO_DB` | `~/.local/share/spotdl-studio/spotdl_studio.db` | Ruta personalizada de la base de datos SQLite |

## Pruebas unitarias

```bash
.venv/bin/pytest -v
node --check app/static/app.js
```

Las pruebas en `tests/test_manager.py` utilizan mocks para subprocesos de `spotdl` y cubren:

- Construcción segura de argumentos CLI (sin `shell=True`, bloqueando inyección de flags y validando proxies).
- Las tres plantillas predefinidas de `--output`, formatos/bitrates y `--fetch-albums`.
- Confinamiento de rutas (`PathGuard`) contra path traversal, symlinks externos y archivos no permitidos.
- Cola asíncrona, streaming de logs sin ANSI, cancelación con `SIGTERM`, reintento, backoff `429`, pausa automática anti-bot y guardia de desconexión de discos externos.
- Catálogo de álbumes (playlist, CSV Exportify, `.spotdl`), modo desatendido con descansos entre ciclos y migraciones SQLite.

## Solución de problemas

- **`spotdl` muestra `ModuleNotFoundError` tras actualizar Python en Ubuntu:** repara el entorno de `pipx` con:
  ```bash
  pipx reinstall spotdl
  ```
- **Disco externo formateado en `exFAT` tras un corte brusco de energía:** antes de volver a montarlo, verifica el volumen con `sudo fsck.exfat -a /dev/<particion>`.

## Aviso de uso

SpotDL Studio es una interfaz gráfica local para automatizar tu instalación local de `spotdl`. Respeta los términos de servicio de las plataformas y los derechos de autor aplicables en tu jurisdicción.

## Licencia

Distribuido bajo licencia [MIT](LICENSE).
