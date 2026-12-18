"""Core download queue manager, safe command construction, health checks, and path security."""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import json
import mimetypes
import os
import random
import re
import shlex
import shutil
import signal
import uuid
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse, urlunparse

from app.storage import DEFAULT_OUTPUT_DIR, Storage, utc_now_iso

ALLOWED_FORMATS: tuple[str, ...] = ("mp3", "m4a", "flac", "opus", "wav")
ALLOWED_BITRATES: tuple[str, ...] = ("128k", "192k", "256k", "320k")

OUTPUT_TEMPLATES: dict[str, dict[str, str]] = {
    "flat": {
        "key": "flat",
        "label": "Todo en la misma carpeta",
        "pattern": "{title}.{output-ext}",
    },
    "artist_album": {
        "key": "artist_album",
        "label": "Por Artista / Álbum",
        "pattern": "{artist}/{album}/{track-number} - {title}.{output-ext}",
    },
    "playlist": {
        "key": "playlist",
        "label": "Por Playlist",
        "pattern": "{list-name}/{title}.{output-ext}",
    },
}

AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".m4a", ".flac", ".opus", ".wav", ".ogg", ".aac"}
)

AUDIO_MIME_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".opus": "audio/opus",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
}

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07")
FFMPEG_VERSION_RE = re.compile(r"ffmpeg version\s+(\S+)", re.IGNORECASE)
SPOTDL_PROXY_RE = re.compile(
    r"^https?://(?:\w+(?::\w+)?@)?\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}$"
)

BOT_CHECK_RE = re.compile(
    r"sign in to confirm you.?re not a bot|confirm you are not a bot|captcha|verify you are (?:a )?human|unusual traffic",
    re.IGNORECASE,
)
RATE_LIMIT_RE = re.compile(
    r"\b429\b|too many requests|rate[- ]?limit|retry will occur after|quota exceeded|temporarily blocked",
    re.IGNORECASE,
)
DISK_IO_ERROR_RE = re.compile(
    r"input/output error|read-only file system|no space left on device|transport endpoint is not connected|no such device|stale file handle",
    re.IGNORECASE,
)
EXTERNAL_MOUNT_BASES: tuple[Path, ...] = (
    Path("/run/media"),
    Path("/media"),
    Path("/mnt"),
)
RETRY_AFTER_RE = re.compile(
    r"(?:retry will occur after|retry-after)\s*:?\s*(\d+)\s*s?",
    re.IGNORECASE,
)
SPOTIFY_PLAYLIST_ID_RE = re.compile(
    r"(?:open\.spotify\.com/(?:intl-[a-zA-Z0-9-]+/)?playlist/|spotify:playlist:)([A-Za-z0-9]{10,40})"
)
SPOTIFY_ALBUM_ID_RE = re.compile(
    r"(?:open\.spotify\.com/(?:intl-[a-zA-Z0-9-]+/)?album/|spotify:album:)([A-Za-z0-9]{10,40})"
)

PLAYLIST_EXTRACTOR_SCRIPT = r"""
import json, sys
import spotapi

playlist_id = sys.argv[1]
pl = spotapi.PublicPlaylist(playlist_id)
info = pl.get_playlist_info()
pl_name = (
    info.get("data", {}).get("playlistV2", {}).get("name")
    or f"Playlist {playlist_id}"
)

albums = {}
total_tracks = 0

for chunk in pl.paginate_playlist():
    for item in chunk.get("items", []):
        data = (item.get("itemV2") or {}).get("data") or {}
        if data.get("__typename") != "Track":
            continue
        total_tracks += 1
        alb = data.get("albumOfTrack") or {}
        uri = alb.get("uri") or ""
        if not uri.startswith("spotify:album:"):
            continue
        alb_id = uri.removeprefix("spotify:album:")
        if alb_id not in albums:
            artists = [
                (a.get("profile") or {}).get("name", "")
                for a in (alb.get("artists") or {}).get("items", [])
            ]
            artists = [a for a in artists if a]
            if not artists:
                artists = [
                    (a.get("profile") or {}).get("name", "")
                    for a in (data.get("artists") or {}).get("items", [])
                    if (a.get("profile") or {}).get("name")
                ]
            date_iso = (alb.get("date") or {}).get("isoString") or ""
            albums[alb_id] = {
                "album_id": alb_id,
                "album_url": f"https://open.spotify.com/album/{alb_id}",
                "album_name": alb.get("name") or "Desconocido",
                "album_artist": ", ".join(artists) if artists else "Desconocido",
                "year": date_iso[:4] if len(date_iso) >= 4 else "",
                "album_type": "unknown",
                "tracks_count": 0,
                "playlist_hits": 1,
                "source_name": pl_name,
            }
        else:
            albums[alb_id]["playlist_hits"] += 1

print(json.dumps({
    "source_name": pl_name,
    "total_tracks": total_tracks,
    "albums": list(albums.values()),
}, ensure_ascii=False))
""".strip()

SAFETY_PROFILES: dict[str, dict[str, Any]] = {
    "safe": {
        "key": "safe",
        "label": "Seguro (Recomendado)",
        "description": "1 hilo, pausas aleatorias de 4–10 s entre pistas y 8–18 s entre tareas, descanso de 45 s cada 5 tareas. Sin cookies ni cuenta.",
        "threads": 1,
        "max_retries": 2,
        "yt_dlp_args": "--sleep-requests 1.5 --sleep-interval 4 --max-sleep-interval 10 --no-cookies",
        "job_delay_min": 8.0,
        "job_delay_max": 18.0,
        "batch_rest_every": 5,
        "batch_rest_seconds": 45.0,
    },
    "ultra_safe": {
        "key": "ultra_safe",
        "label": "Ultra cauteloso (Máxima protección)",
        "description": "1 hilo, velocidad limitada a 500 KB/s, pausas de 8–18 s entre pistas y 20–40 s entre tareas, descanso de 90 s cada 3 tareas.",
        "threads": 1,
        "max_retries": 1,
        "yt_dlp_args": "--sleep-requests 3 --sleep-interval 8 --max-sleep-interval 18 --limit-rate 500K --no-cookies",
        "job_delay_min": 20.0,
        "job_delay_max": 40.0,
        "batch_rest_every": 3,
        "batch_rest_seconds": 90.0,
    },
    "normal": {
        "key": "normal",
        "label": "Normal (Sin pausas extra)",
        "description": "Ritmo estándar de spotdl sin pausas entre tareas, siempre anónimo sin cuenta ni cookies.",
        "threads": None,
        "max_retries": None,
        "yt_dlp_args": "--no-cookies",
        "job_delay_min": 0.0,
        "job_delay_max": 0.0,
        "batch_rest_every": 0,
        "batch_rest_seconds": 0.0,
    },
}


class ValidationError(ValueError):
    """Raised when user-supplied download options or inputs are invalid."""


class PathAccessError(PermissionError):
    """Raised when a path escapes allowed filesystem roots or violates file policy."""


@dataclass(slots=True)
class ToolStatus:
    """Health status for an external system binary."""

    name: str
    installed: bool
    healthy: bool
    path: str | None
    version: str | None
    error: str | None
    install_hint: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def strip_ansi(text: str) -> str:
    """Remove terminal ANSI escape sequences for clean web console rendering."""
    return ANSI_ESCAPE_RE.sub("", text)


def get_augmented_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return environment dict with ~/.local/bin guaranteed in PATH."""
    env = dict(base_env if base_env is not None else os.environ)
    local_bin = str((Path.home() / ".local" / "bin").expanduser())
    current_path = env.get("PATH", "")
    path_parts = [p for p in current_path.split(os.pathsep) if p]
    if local_bin not in path_parts:
        env["PATH"] = f"{local_bin}{os.pathsep}{current_path}" if current_path else local_bin
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("COLUMNS", "120")
    return env


def find_binary(name: str, env: Mapping[str, str] | None = None) -> str | None:
    """Locate an executable on the augmented PATH using shutil.which."""
    augmented = get_augmented_env(env)
    return shutil.which(name, path=augmented.get("PATH"))


def _extract_error_summary(stdout_text: str, stderr_text: str, return_code: int) -> str:
    combined = [line.strip() for line in (stderr_text + "\n" + stdout_text).splitlines() if line.strip()]
    if combined:
        return strip_ansi(combined[-1])
    return f"El proceso finalizó con código {return_code}"


async def check_tool(
    name: str,
    version_args: list[str],
    missing_hint: str,
    broken_hint: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 8.0,
) -> ToolStatus:
    """Verify binary existence and extract its version safely without shell=True."""
    augmented = get_augmented_env(env)
    binary_path = find_binary(name, augmented)
    if not binary_path:
        return ToolStatus(
            name=name,
            installed=False,
            healthy=False,
            path=None,
            version=None,
            error=f"No se encontró '{name}' en PATH (incluyendo ~/.local/bin).",
            install_hint=missing_hint,
        )

    try:
        proc = await asyncio.create_subprocess_exec(
            binary_path,
            *version_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=augmented,
        )
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return ToolStatus(
            name=name,
            installed=True,
            healthy=False,
            path=binary_path,
            version=None,
            error=f"Tiempo de espera agotado al consultar la versión de '{name}'.",
            install_hint=broken_hint or missing_hint,
        )
    except OSError as exc:
        return ToolStatus(
            name=name,
            installed=True,
            healthy=False,
            path=binary_path,
            version=None,
            error=f"No se pudo ejecutar '{name}': {exc}",
            install_hint=broken_hint or missing_hint,
        )

    stdout_text = stdout_b.decode("utf-8", errors="replace").strip()
    stderr_text = stderr_b.decode("utf-8", errors="replace").strip()

    if proc.returncode != 0:
        return ToolStatus(
            name=name,
            installed=True,
            healthy=False,
            path=binary_path,
            version=None,
            error=_extract_error_summary(stdout_text, stderr_text, proc.returncode or 1),
            install_hint=broken_hint or missing_hint,
        )

    raw_line = next(
        (strip_ansi(line.strip()) for line in (stdout_text + "\n" + stderr_text).splitlines() if line.strip()),
        "desconocida",
    )
    if name == "ffmpeg":
        match = FFMPEG_VERSION_RE.search(raw_line)
        version = match.group(1) if match else raw_line
    else:
        version = raw_line

    return ToolStatus(
        name=name,
        installed=True,
        healthy=True,
        path=binary_path,
        version=version,
        error=None,
        install_hint="",
    )


async def check_health(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Check availability and versions of system spotdl and ffmpeg."""
    spotdl_status, ffmpeg_status = await asyncio.gather(
        check_tool(
            name="spotdl",
            version_args=["--version"],
            missing_hint="pipx install spotdl && pipx ensurepath",
            broken_hint="pipx reinstall spotdl",
            env=env,
        ),
        check_tool(
            name="ffmpeg",
            version_args=["-version"],
            missing_hint="sudo apt update && sudo apt install -y ffmpeg",
            broken_hint="sudo apt install --reinstall -y ffmpeg",
            env=env,
        ),
    )

    all_healthy = spotdl_status.healthy and ffmpeg_status.healthy
    return {
        "status": "ok" if all_healthy else "degraded",
        "spotdl": spotdl_status.to_dict(),
        "ffmpeg": ffmpeg_status.to_dict(),
    }


def get_default_allowed_roots() -> list[Path]:
    """Return canonical allowed base roots: ~, /media, /run/media, and /mnt."""
    roots: list[Path] = []
    for candidate in (Path.home(), Path("/media"), Path("/run/media"), Path("/mnt")):
        resolved = candidate.expanduser().resolve()
        if resolved not in roots:
            roots.append(resolved)
    return roots


def check_external_mount(target_dir: Path) -> tuple[bool, str | None]:
    """Verify that destinations under /run/media, /media, or /mnt sit on an active writable mount."""
    resolved = target_dir.expanduser().resolve()
    matched_base: Path | None = None
    for base in EXTERNAL_MOUNT_BASES:
        resolved_base = base.resolve()
        if resolved == resolved_base or resolved.is_relative_to(resolved_base):
            matched_base = resolved_base
            break

    if matched_base is None:
        return True, None

    if resolved == matched_base:
        return (
            False,
            f"Selecciona una unidad montada dentro de '{matched_base}' en lugar de la raíz '{matched_base}'.",
        )

    # Walk upwards from target_dir stopping strictly below matched_base
    cursor = resolved
    while cursor != matched_base and cursor.parent != cursor:
        if cursor.exists() and os.path.ismount(cursor):
            if not os.access(cursor, os.W_OK | os.X_OK):
                return (
                    False,
                    f"El disco externo en '{cursor}' está en modo solo lectura o sin permisos de escritura. "
                    "Reconéctalo y verifica el volumen antes de reanudar.",
                )
            return True, None
        cursor = cursor.parent

    return (
        False,
        f"El disco externo de destino ('{resolved}') no está montado o se desconectó. "
        "Vuelve a conectar y montar el disco, luego pulsa «Reanudar cola».",
    )


class PathGuard:
    """Validates and normalizes filesystem paths against allowed directory roots."""

    def __init__(
        self,
        allowed_roots: list[Path] | None = None,
        default_output_dir: Path | None = None,
    ) -> None:
        self.allowed_roots = [p.expanduser().resolve() for p in (allowed_roots or get_default_allowed_roots())]
        self.home_dir = self.allowed_roots[0] if self.allowed_roots else Path.home().resolve()
        self.default_output_dir = (
            default_output_dir.expanduser().resolve()
            if default_output_dir is not None
            else (self.home_dir / "Music" / "spotdl").resolve()
        )

    def is_allowed(self, resolved_path: Path) -> bool:
        """Check whether an already-resolved path sits inside an allowed root."""
        return any(
            resolved_path == root or resolved_path.is_relative_to(root)
            for root in self.allowed_roots
        )

    def resolve_allowed(
        self,
        raw_path: str | Path,
        *,
        must_exist: bool = False,
        must_be_dir: bool = False,
        must_be_file: bool = False,
    ) -> Path:
        """Normalize a path with Path.resolve() and enforce root containment."""
        text = str(raw_path).strip()
        if not text:
            raise ValidationError("La ruta no puede estar vacía.")
        if "\x00" in text:
            raise PathAccessError("Ruta inválida.")

        resolved = Path(text).expanduser().resolve()
        if not self.is_allowed(resolved):
            raise PathAccessError("Acceso denegado: la ruta está fuera de los directorios permitidos.")

        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"La ruta no existe: {resolved}")
        if must_be_dir and resolved.exists() and not resolved.is_dir():
            raise NotADirectoryError(f"La ruta no es un directorio: {resolved}")
        if must_be_file and resolved.exists() and not resolved.is_file():
            raise IsADirectoryError(f"La ruta no es un archivo regular: {resolved}")

        return resolved

    def ensure_default_output_dir(self) -> Path:
        """Ensure default output folder exists if inside allowed roots."""
        target = self.resolve_allowed(self.default_output_dir)
        target.mkdir(parents=True, exist_ok=True)
        return target

    @staticmethod
    def validate_folder_name(name: str) -> str:
        """Validate a single subfolder name without path separators or traversal tokens."""
        clean = name.strip()
        if not clean:
            raise ValidationError("El nombre de la carpeta no puede estar vacío.")
        if clean in {".", ".."}:
            raise ValidationError("Nombre de carpeta no permitido.")
        if any(sep in clean for sep in ("/", "\\", "\x00")):
            raise ValidationError("El nombre de la carpeta no puede contener barras ni caracteres de control.")
        if any(ord(ch) < 32 for ch in clean):
            raise ValidationError("El nombre de la carpeta contiene caracteres no válidos.")
        if len(clean) > 128:
            raise ValidationError("El nombre de la carpeta es demasiado largo (máximo 128 caracteres).")
        return clean

    def create_subdirectory(self, parent_path: str | Path, folder_name: str) -> Path:
        """Create a new subdirectory inside an allowed parent directory."""
        parent = self.resolve_allowed(parent_path, must_exist=True, must_be_dir=True)
        clean_name = self.validate_folder_name(folder_name)
        target = (parent / clean_name).resolve()

        if target.parent != parent or not self.is_allowed(target):
            raise PathAccessError("Acceso denegado al crear la subcarpeta.")

        if target.exists():
            raise FileExistsError(f"Ya existe una carpeta llamada '{clean_name}'.")

        target.mkdir(parents=False, exist_ok=False)
        return target

    def get_quick_access(self) -> list[dict[str, str]]:
        """Return quick-access shortcuts for ~, ~/Music, ~/Downloads, /media, and /mnt."""
        shortcuts: list[dict[str, str]] = []
        seen: set[Path] = set()

        def add_shortcut(label: str, path: Path, kind: str) -> None:
            try:
                resolved = path.expanduser().resolve()
            except OSError:
                return
            if resolved in seen or not self.is_allowed(resolved):
                return
            if resolved.exists() and resolved.is_dir() and os.access(resolved, os.R_OK | os.X_OK):
                seen.add(resolved)
                shortcuts.append({"label": label, "path": str(resolved), "kind": kind})

        add_shortcut("Inicio (~)", self.home_dir, "home")
        add_shortcut("SpotDL (por defecto)", self.default_output_dir, "music")
        add_shortcut("Música", self.home_dir / "Music", "music")
        add_shortcut("Descargas", self.home_dir / "Downloads", "downloads")

        # Discover mounted external volumes under /media, /run/media, and /mnt
        for mount_base in (Path("/media"), Path("/run/media"), Path("/mnt")):
            resolved_base = mount_base.resolve()
            if not self.is_allowed(resolved_base) or not resolved_base.is_dir():
                continue
            add_shortcut(str(mount_base), resolved_base, "mount")
            if not os.access(resolved_base, os.R_OK | os.X_OK):
                continue
            try:
                children = sorted(resolved_base.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for child in children:
                if not child.is_dir() or not os.access(child, os.R_OK | os.X_OK):
                    continue
                # On modern Linux (UDisks2), removable drives live under /media/<user>/<vol> or /run/media/<user>/<vol>
                if mount_base in {Path("/media"), Path("/run/media")}:
                    try:
                        grand_children = [
                            g
                            for g in sorted(child.iterdir(), key=lambda p: p.name.lower())
                            if g.is_dir() and os.access(g, os.R_OK | os.X_OK)
                        ]
                    except OSError:
                        grand_children = []
                    if grand_children:
                        for vol in grand_children:
                            add_shortcut(f"Unidad: {vol.name}", vol, "drive")
                    else:
                        add_shortcut(f"Media: {child.name}", child, "drive")
                else:
                    add_shortcut(f"Montaje: {child.name}", child, "drive")

        return shortcuts

    def list_directory(self, path: str | Path | None = None, show_hidden: bool = False) -> dict[str, Any]:
        """List readable subdirectories inside an allowed path."""
        target_raw = path if (path is not None and str(path).strip()) else self.home_dir
        current = self.resolve_allowed(target_raw, must_exist=True, must_be_dir=True)

        if not os.access(current, os.R_OK | os.X_OK):
            raise PermissionError(f"Sin permisos de lectura para: {current}")

        directories: list[dict[str, Any]] = []
        try:
            entries = list(current.iterdir())
        except PermissionError as exc:
            raise PermissionError(f"Sin permisos para listar: {current}") from exc

        for entry in entries:
            if not show_hidden and entry.name.startswith("."):
                continue
            try:
                if not entry.is_dir():
                    continue
                resolved_entry = entry.resolve()
                if not self.is_allowed(resolved_entry):
                    continue
                if not os.access(resolved_entry, os.R_OK | os.X_OK):
                    continue
                directories.append(
                    {
                        "name": entry.name,
                        "path": str(resolved_entry),
                        "writable": os.access(resolved_entry, os.W_OK),
                    }
                )
            except OSError:
                continue

        directories.sort(key=lambda item: item["name"].lower())

        parent = current.parent
        parent_path = str(parent) if (parent != current and self.is_allowed(parent)) else None

        return {
            "current_path": str(current),
            "parent_path": parent_path,
            "writable": os.access(current, os.W_OK),
            "directories": directories,
            "quick_access": self.get_quick_access(),
        }

    def resolve_audio_file(self, raw_path: str | Path) -> Path:
        """Validate and resolve a readable audio file inside allowed roots."""
        resolved = self.resolve_allowed(raw_path, must_exist=True, must_be_file=True)
        if resolved.suffix.lower() not in AUDIO_EXTENSIONS:
            raise PathAccessError("Tipo de archivo no permitido para reproducción de audio.")
        if not os.access(resolved, os.R_OK):
            raise PermissionError("Sin permisos de lectura sobre el archivo de audio.")
        return resolved

    def list_audio_files(self, directory: str | Path, limit: int = 250) -> list[dict[str, Any]]:
        """Recursively list playable audio files inside an allowed directory."""
        base_dir = self.resolve_allowed(directory, must_exist=False, must_be_dir=True)
        if not base_dir.exists():
            return []

        items: list[tuple[float, dict[str, Any]]] = []
        for root_str, dirnames, filenames in os.walk(base_dir):
            # Avoid descending into hidden directories or symlink loops outside allowed roots
            dirnames[:] = [
                d
                for d in dirnames
                if not d.startswith(".")
                and self.is_allowed((Path(root_str) / d).resolve())
            ]
            for filename in filenames:
                file_path = Path(root_str) / filename
                ext = file_path.suffix.lower()
                if ext not in AUDIO_EXTENSIONS:
                    continue
                try:
                    resolved = file_path.resolve()
                    if not resolved.is_file():
                        continue
                    if not resolved.is_relative_to(base_dir) or not self.is_allowed(resolved):
                        continue
                    stat = resolved.stat()
                except OSError:
                    continue

                rel = resolved.relative_to(base_dir).as_posix()
                has_lrc = resolved.with_suffix(".lrc").is_file()
                items.append(
                    (
                        stat.st_mtime,
                        {
                            "name": resolved.name,
                            "relative_path": rel,
                            "path": str(resolved),
                            "size_bytes": stat.st_size,
                            "extension": ext.lstrip("."),
                            "mime_type": AUDIO_MIME_TYPES.get(
                                ext, mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
                            ),
                            "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                            "has_lrc": has_lrc,
                        },
                    )
                )

        items.sort(key=lambda pair: pair[0], reverse=True)
        return [entry for _, entry in items[:limit]]


def sanitize_query(raw_query: str) -> str:
    """Validate and clean a single Spotify URL or search term."""
    clean = raw_query.strip()
    if not clean:
        raise ValidationError("La consulta no puede estar vacía.")
    if "\n" in clean or "\r" in clean or "\x00" in clean:
        raise ValidationError("La consulta contiene saltos de línea o caracteres no permitidos.")
    if clean.startswith("-"):
        raise ValidationError("La consulta no puede comenzar con '-'. Ingresa un enlace de Spotify o una búsqueda.")
    if len(clean) > 1000:
        raise ValidationError("La consulta excede la longitud máxima permitida.")
    return clean


def parse_queries_multiline(raw_input: str) -> list[str]:
    """Split multiline textarea input into individual validated queries."""
    lines = [line.strip() for line in raw_input.splitlines() if line.strip()]
    if not lines:
        raise ValidationError("Ingresa al menos un enlace de Spotify o una búsqueda por texto.")
    return [sanitize_query(line) for line in lines]


def validate_proxy_url(raw_proxy: str | None) -> str:
    """Validate an optional HTTP/HTTPS proxy URL safely."""
    clean = (raw_proxy or "").strip()
    if not clean:
        return ""
    if any(ch.isspace() or ord(ch) < 32 for ch in clean):
        raise ValidationError("La URL del proxy no puede contener espacios ni caracteres de control.")
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValidationError("El proxy debe usar el esquema http:// o https:// (ej. http://127.0.0.1:8118).")
    if not parsed.hostname:
        raise ValidationError("La URL del proxy debe incluir un host válido.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValidationError("El puerto del proxy no es válido.") from exc
    if port is None or not (1 <= port <= 65535):
        raise ValidationError("La URL del proxy debe incluir un puerto válido (1–65535).")
    return clean


def mask_proxy_url(proxy_url: str) -> str:
    """Redact credentials in a proxy URL before displaying in UI or logs."""
    if not proxy_url:
        return ""
    parsed = urlparse(proxy_url)
    if parsed.username is None and parsed.password is None:
        return proxy_url
    host_port = f"{parsed.hostname}:{parsed.port}" if parsed.port else (parsed.hostname or "")
    redacted_netloc = f"***:***@{host_port}"
    return urlunparse(parsed._replace(netloc=redacted_netloc))


def build_spotdl_command(
    spotdl_bin: str,
    query: str,
    output_dir: Path | str,
    audio_format: str = "mp3",
    bitrate: str = "320k",
    template_key: str = "flat",
    skip_existing: bool = True,
    generate_lrc: bool = False,
    fetch_albums: bool = False,
    safety_profile: str = "safe",
    proxy_url: str = "",
) -> list[str]:
    """Build a safe argv list for spotdl download (never executed through a shell)."""
    clean_query = sanitize_query(query)

    fmt = audio_format.strip().lower()
    if fmt not in ALLOWED_FORMATS:
        raise ValidationError(f"Formato no soportado: '{audio_format}'. Permitidos: {', '.join(ALLOWED_FORMATS)}.")

    br = bitrate.strip().lower()
    if br not in ALLOWED_BITRATES:
        raise ValidationError(f"Bitrate no soportado: '{bitrate}'. Permitidos: {', '.join(ALLOWED_BITRATES)}.")

    if template_key not in OUTPUT_TEMPLATES:
        raise ValidationError(f"Plantilla de salida desconocida: '{template_key}'.")

    profile_key = (safety_profile or "safe").strip().lower()
    if profile_key not in SAFETY_PROFILES:
        raise ValidationError(f"Perfil de protección desconocido: '{safety_profile}'.")
    profile = SAFETY_PROFILES[profile_key]

    clean_proxy = validate_proxy_url(proxy_url)

    pattern = OUTPUT_TEMPLATES[template_key]["pattern"]
    resolved_dir = Path(output_dir).expanduser().resolve()
    output_arg = f"{resolved_dir.as_posix().rstrip('/')}/{pattern}"

    cmd = [
        spotdl_bin,
        "download",
        clean_query,
        "--format",
        fmt,
        "--bitrate",
        br,
        "--output",
        output_arg,
        "--overwrite",
        "skip" if skip_existing else "force",
        "--headless",
    ]

    if generate_lrc:
        cmd.append("--generate-lrc")

    if fetch_albums:
        cmd.append("--fetch-albums")

    if profile["threads"] is not None:
        cmd.extend(["--threads", str(profile["threads"])])

    if profile["max_retries"] is not None:
        cmd.extend(["--max-retries", str(profile["max_retries"])])

    if profile["yt_dlp_args"]:
        # Use '=' syntax so argparse never mistakes a leading '-' yt-dlp flag for a spotdl option
        cmd.append(f"--yt-dlp-args={profile['yt_dlp_args']}")

    if clean_proxy and SPOTDL_PROXY_RE.match(clean_proxy):
        cmd.extend(["--proxy", clean_proxy])

    cmd.append("--simple-tui")
    return cmd


def extract_spotify_playlist_id(raw_url: str) -> str:
    """Extract and validate a Spotify playlist ID from a URL or URI."""
    clean = (raw_url or "").strip()
    match = SPOTIFY_PLAYLIST_ID_RE.search(clean)
    if not match:
        raise ValidationError(
            "URL de playlist de Spotify inválida. Ejemplo: https://open.spotify.com/playlist/..."
        )
    return match.group(1)


def extract_spotify_album_id(raw_value: str) -> str | None:
    """Extract a Spotify album ID from an album URI or URL."""
    match = SPOTIFY_ALBUM_ID_RE.search((raw_value or "").strip())
    return match.group(1) if match else None


def resolve_spotdl_python(spotdl_bin: str) -> str | None:
    """Find the Python interpreter from spotdl's shebang without installing spotdl in .venv."""
    bin_path = Path(spotdl_bin)
    if not bin_path.is_file():
        return None
    try:
        with bin_path.open("r", encoding="utf-8", errors="ignore") as fh:
            first_line = fh.readline().strip()
    except OSError:
        return None
    if not first_line.startswith("#!"):
        return None
    parts = shlex.split(first_line[2:].strip())
    if not parts:
        return None
    interp = parts[0]
    if os.path.basename(interp) == "env" and len(parts) > 1:
        interp = shutil.which(parts[1]) or ""
    if interp and os.path.isfile(interp) and os.access(interp, os.X_OK):
        return interp
    return None


def parse_albums_from_csv(csv_text: str, source_name: str = "CSV") -> dict[str, Any]:
    """Parse deduplicated Spotify albums offline from an Exportify / Spotify CSV export."""
    cleaned = (csv_text or "").lstrip("\ufeff")
    if not cleaned.strip():
        raise ValidationError("El archivo CSV está vacío.")

    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        raise ValidationError("No se encontraron encabezados válidos en el CSV.")

    norm_headers = {h.strip().lower(): h for h in reader.fieldnames if h}

    def pick_col(*candidates: str) -> str | None:
        for cand in candidates:
            if cand in norm_headers:
                return norm_headers[cand]
        return None

    col_album_uri = pick_col("album uri", "album url", "album link", "album_url", "album_uri")
    if not col_album_uri:
        raise ValidationError(
            "El CSV no contiene la columna 'Album URI' (o 'Album URL'). Exporta tu playlist desde Exportify."
        )

    col_album_name = pick_col("album name", "album", "album_name")
    col_album_artist = pick_col("album artist name(s)", "artist name(s)", "album artist", "artist", "album_artist")
    col_release_date = pick_col("album release date", "release date", "year")
    col_tracks_count = pick_col("album track count", "tracks count", "tracks_count")

    albums: dict[str, dict[str, Any]] = {}
    total_tracks = 0

    for row in reader:
        raw_uri = (row.get(col_album_uri) or "").strip()
        alb_id = extract_spotify_album_id(raw_uri)
        if not alb_id:
            continue
        total_tracks += 1
        if alb_id not in albums:
            raw_date = (row.get(col_release_date) or "").strip() if col_release_date else ""
            raw_tracks = (row.get(col_tracks_count) or "").strip() if col_tracks_count else ""
            try:
                tracks_count = int(raw_tracks) if raw_tracks else 0
            except ValueError:
                tracks_count = 0
            albums[alb_id] = {
                "album_id": alb_id,
                "album_url": f"https://open.spotify.com/album/{alb_id}",
                "album_name": ((row.get(col_album_name) or "").strip() if col_album_name else "") or "Desconocido",
                "album_artist": ((row.get(col_album_artist) or "").strip() if col_album_artist else "") or "Desconocido",
                "year": raw_date[:4] if len(raw_date) >= 4 else "",
                "album_type": "unknown",
                "tracks_count": tracks_count,
                "playlist_hits": 1,
                "source_name": source_name,
            }
        else:
            albums[alb_id]["playlist_hits"] += 1

    if not albums:
        raise ValidationError("No se encontraron álbumes de Spotify válidos en el CSV.")

    return {
        "source_name": source_name,
        "total_tracks": total_tracks,
        "albums": list(albums.values()),
    }


def parse_albums_from_spotdl_json(json_text: str, source_name: str = ".spotdl") -> dict[str, Any]:
    """Parse deduplicated Spotify albums offline from a .spotdl JSON save file."""
    try:
        payload = json.loads((json_text or "").lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise ValidationError(f"El archivo JSON/.spotdl no es válido: {exc}") from exc

    if not isinstance(payload, list):
        raise ValidationError("El archivo .spotdl debe contener una lista de canciones.")

    albums: dict[str, dict[str, Any]] = {}
    total_tracks = 0
    detected_source = source_name

    for entry in payload:
        if not isinstance(entry, dict):
            continue
        alb_id = entry.get("album_id")
        if not alb_id or not isinstance(alb_id, str):
            continue
        alb_id = alb_id.strip()
        if not re.fullmatch(r"[A-Za-z0-9]{10,40}", alb_id):
            continue
        total_tracks += 1
        if entry.get("list_name") and detected_source == source_name:
            detected_source = str(entry["list_name"])
        if alb_id not in albums:
            raw_year = str(entry.get("year") or entry.get("date") or "")
            albums[alb_id] = {
                "album_id": alb_id,
                "album_url": f"https://open.spotify.com/album/{alb_id}",
                "album_name": str(entry.get("album_name") or "Desconocido"),
                "album_artist": str(entry.get("album_artist") or entry.get("artist") or "Desconocido"),
                "year": raw_year[:4] if len(raw_year) >= 4 else "",
                "album_type": str(entry.get("album_type") or "unknown").lower(),
                "tracks_count": int(entry.get("tracks_count") or 0),
                "playlist_hits": 1,
                "source_name": detected_source,
            }
        else:
            albums[alb_id]["playlist_hits"] += 1

    if not albums:
        raise ValidationError("No se encontraron álbumes con album_id en el archivo .spotdl.")

    return {
        "source_name": detected_source,
        "total_tracks": total_tracks,
        "albums": list(albums.values()),
    }


def format_command_preview(cmd: list[str]) -> str:
    """Format an argv list cleanly for UI display and logging only (redacting proxy credentials)."""
    safe_cmd = list(cmd)
    if "--proxy" in safe_cmd:
        idx = safe_cmd.index("--proxy")
        if idx + 1 < len(safe_cmd):
            safe_cmd[idx + 1] = mask_proxy_url(safe_cmd[idx + 1])
    return shlex.join(safe_cmd)


class DownloadManager:
    """Asynchronous sequential queue managing non-blocking spotdl subprocesses with rate-limit protection."""

    def __init__(
        self,
        storage: Storage,
        path_guard: PathGuard,
        *,
        binary_finder: Callable[[str, Mapping[str, str] | None], str | None] = find_binary,
        subprocess_factory: Callable[..., Any] | None = None,
        mount_checker: Callable[[Path], tuple[bool, str | None]] = check_external_mount,
        cancel_grace_seconds: float = 5.0,
        delay_scale: float = 1.0,
        rate_limit_backoff_base: float = 120.0,
        max_auto_rate_limit_retries: int = 2,
        max_consecutive_rate_limits: int = 3,
    ) -> None:
        self.storage = storage
        self.path_guard = path_guard
        self._find_binary = binary_finder
        self._create_subprocess_exec = subprocess_factory or asyncio.create_subprocess_exec
        self._check_mount = mount_checker
        self._cancel_grace_seconds = cancel_grace_seconds
        self._delay_scale = max(0.0, delay_scale)
        self._rate_limit_backoff_base = rate_limit_backoff_base
        self._max_auto_rate_limit_retries = max_auto_rate_limit_retries
        self._max_consecutive_rate_limits = max_consecutive_rate_limits

        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._active_processes: dict[str, Any] = {}
        self._cancelled_jobs: set[str] = set()
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._recent_logs: deque[dict[str, Any]] = deque(maxlen=300)
        self._running = False

        # Anti-block pacing, cooldown, and pause state
        self._paused = False
        self._pause_reason: str | None = None
        self._resume_event = asyncio.Event()
        self._resume_event.set()
        self._cooldown_until: str | None = None
        self._cooldown_reason: str | None = None
        self._cooldown_wake = asyncio.Event()
        self._completed_since_rest = 0
        self._consecutive_rate_limits = 0
        self._auto_retry_counts: dict[str, int] = {}
        self._auto_catalog: dict[str, Any] = {
            "enabled": False,
            "cycle_size": 15,
            "cycle_rest_minutes": 10,
            "completed_in_cycle": 0,
            "total_completed_session": 0,
            "filters": {
                "min_hits": 1,
                "exclude_various": False,
                "search": "",
                "sort_by": "hits_desc",
            },
            "settings": {},
        }

    async def start(self) -> None:
        """Start the background worker loop and recover any stale jobs."""
        if self._running:
            return
        self.storage.recover_interrupted_jobs()
        self._running = True
        self._worker_task = asyncio.create_task(self._worker_loop(), name="spotdl-queue-worker")

    async def stop(self) -> None:
        """Gracefully terminate active downloads and stop the queue worker."""
        self._running = False
        self._resume_event.set()
        self._cooldown_wake.set()
        for job_id, proc in list(self._active_processes.items()):
            self._cancelled_jobs.add(job_id)
            self._send_sigterm(proc)

        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None

    def get_queue_state(self) -> dict[str, Any]:
        """Return live pause, anti-block cooldown, and unattended auto-catalog state."""
        return {
            "paused": self._paused,
            "pause_reason": self._pause_reason,
            "cooldown_until": self._cooldown_until,
            "cooldown_reason": self._cooldown_reason,
            "consecutive_rate_limits": self._consecutive_rate_limits,
            "auto_catalog": {
                "enabled": bool(self._auto_catalog["enabled"]),
                "cycle_size": int(self._auto_catalog["cycle_size"]),
                "cycle_rest_minutes": int(self._auto_catalog["cycle_rest_minutes"]),
                "completed_in_cycle": int(self._auto_catalog["completed_in_cycle"]),
                "total_completed_session": int(self._auto_catalog["total_completed_session"]),
                "filters": dict(self._auto_catalog["filters"]),
            },
        }

    def _emit_queue_state(self) -> None:
        self._broadcast({"type": "queue_state", "queue_state": self.get_queue_state()})

    def pause_queue(self, reason: str | None = None) -> dict[str, Any]:
        """Pause the download queue after any currently running track finishes."""
        self._paused = True
        self._pause_reason = reason or "Cola pausada manualmente por el usuario."
        self._resume_event.clear()
        self._cooldown_wake.set()
        self._emit_log("queue", f"Cola pausada: {self._pause_reason}", stream="system")
        self._emit_queue_state()
        return self.get_queue_state()

    def resume_queue(self) -> dict[str, Any]:
        """Resume a paused queue (and reset rate-limit streak counter)."""
        was_paused = self._paused
        self._paused = False
        self._pause_reason = None
        self._consecutive_rate_limits = 0
        self._resume_event.set()
        self._cooldown_wake.set()
        if was_paused:
            self._emit_log("queue", "Cola reanudada por el usuario.", stream="system")
        self._emit_queue_state()
        return self.get_queue_state()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        """Subscribe to real-time queue and log events."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a subscriber queue."""
        self._subscribers.discard(queue)

    def get_snapshot(self) -> dict[str, Any]:
        """Return initial state payload for newly connected live clients."""
        return {
            "type": "snapshot",
            "jobs": self.storage.list_jobs(limit=100),
            "logs": list(self._recent_logs),
            "queue_state": self.get_queue_state(),
            "catalog_stats": self.storage.get_catalog_stats(),
        }

    def clear_catalog(self, *, only_finished: bool = False) -> dict[str, Any]:
        deleted = self.storage.clear_catalog(only_finished=only_finished)
        self._emit_catalog_updated()
        return {"deleted": deleted, "stats": self.storage.get_catalog_stats()}

    def set_catalog_album_status(self, album_id: str, status: str) -> dict[str, Any]:
        if status not in {"pending", "skipped"}:
            raise ValidationError("Solo se permite cambiar el estado manual a 'pending' o 'skipped'.")
        updated = self.storage.update_catalog_album(album_id, status=status)
        if updated is None:
            raise KeyError(f"Álbum no encontrado en el catálogo: {album_id}")
        self._emit_catalog_updated()
        return {"album": updated, "stats": self.storage.get_catalog_stats()}

    async def start_auto_catalog(
        self,
        *,
        cycle_size: int = 15,
        cycle_rest_minutes: int = 10,
        min_hits: int = 1,
        exclude_various: bool = False,
        search: str = "",
        sort_by: str = "hits_desc",
        output_dir: str | Path,
        audio_format: str = "mp3",
        bitrate: str = "320k",
        template_key: str = "artist_album",
        skip_existing: bool = True,
        generate_lrc: bool = False,
        safety_profile: str = "ultra_safe",
        proxy_url: str = "",
    ) -> dict[str, Any]:
        """Enable unattended continuous album downloading from the catalog with cycle cooldowns."""
        if not (1 <= cycle_size <= 100):
            raise ValidationError("El tamaño de ciclo debe estar entre 1 y 100 álbumes.")
        if not (0 <= cycle_rest_minutes <= 120):
            raise ValidationError("El descanso entre ciclos debe estar entre 0 y 120 minutos.")

        resolved_dir = self.path_guard.resolve_allowed(output_dir, must_exist=False, must_be_dir=True)
        clean_proxy = validate_proxy_url(proxy_url)
        profile_key = (safety_profile or "ultra_safe").strip().lower()
        if profile_key not in SAFETY_PROFILES:
            raise ValidationError(f"Perfil de protección desconocido: '{safety_profile}'.")

        # Validate options using build_spotdl_command
        build_spotdl_command(
            spotdl_bin="spotdl",
            query="https://open.spotify.com/album/0000000000000000000000",
            output_dir=resolved_dir,
            audio_format=audio_format,
            bitrate=bitrate,
            template_key=template_key,
            skip_existing=skip_existing,
            generate_lrc=generate_lrc,
            fetch_albums=False,
            safety_profile=profile_key,
            proxy_url=clean_proxy,
        )

        filters = {
            "min_hits": int(min_hits),
            "exclude_various": bool(exclude_various),
            "search": (search or "").strip(),
            "sort_by": sort_by or "hits_desc",
        }
        next_check = self.storage.pick_next_pending_albums(1, **filters)
        if not next_check:
            raise ValidationError("No hay álbumes pendientes que coincidan con los filtros seleccionados.")

        settings = {
            "output_dir": str(resolved_dir),
            "audio_format": audio_format.strip().lower(),
            "bitrate": bitrate.strip().lower(),
            "template_key": template_key,
            "skip_existing": bool(skip_existing),
            "generate_lrc": bool(generate_lrc),
            "safety_profile": profile_key,
            "proxy_url": clean_proxy,
        }
        self.storage.update_preferences(settings)

        self._auto_catalog = {
            "enabled": True,
            "cycle_size": int(cycle_size),
            "cycle_rest_minutes": int(cycle_rest_minutes),
            "completed_in_cycle": 0,
            "total_completed_session": 0,
            "filters": filters,
            "settings": settings,
        }

        if self._paused:
            self.resume_queue()

        self._emit_log(
            "catalog",
            f"Modo desatendido activado: descargará álbumes automáticamente (descanso de {cycle_rest_minutes} min cada {cycle_size} álbumes).",
            stream="system",
        )
        self._emit_queue_state()

        # Kick off the first album immediately if the queue is currently idle
        if self._queue.empty() and not self._active_processes:
            await self._enqueue_next_auto_catalog_album()

        return {
            "queue_state": self.get_queue_state(),
            "stats": self.storage.get_catalog_stats(),
        }

    def stop_auto_catalog(self, reason: str | None = None) -> dict[str, Any]:
        """Disable unattended continuous catalog mode (lets any active album finish cleanly)."""
        was_enabled = bool(self._auto_catalog["enabled"])
        self._auto_catalog["enabled"] = False
        if was_enabled:
            self._cooldown_wake.set()
            msg = reason or "Modo desatendido detenido por el usuario (no se encolarán más álbumes nuevos)."
            self._emit_log("catalog", msg, stream="system")
        self._emit_queue_state()
        return {
            "queue_state": self.get_queue_state(),
            "stats": self.storage.get_catalog_stats(),
        }

    async def _enqueue_next_auto_catalog_album(self) -> bool:
        """Pick and enqueue the next single pending album for unattended catalog mode."""
        if not self._auto_catalog["enabled"] or self._paused or not self._running:
            return False

        filters = self._auto_catalog["filters"]
        selected = self.storage.pick_next_pending_albums(1, **filters)
        if not selected:
            self._auto_catalog["enabled"] = False
            self._emit_log(
                "catalog",
                "¡Modo desatendido completado! No quedan más álbumes pendientes con los filtros activos.",
                stream="system",
            )
            self._emit_queue_state()
            return False

        alb = selected[0]
        settings = self._auto_catalog["settings"]
        jobs = await self.enqueue_batch(
            alb["album_url"],
            output_dir=settings["output_dir"],
            audio_format=settings["audio_format"],
            bitrate=settings["bitrate"],
            template_key=settings["template_key"],
            skip_existing=settings["skip_existing"],
            generate_lrc=settings["generate_lrc"],
            fetch_albums=False,
            safety_profile=settings["safety_profile"],
            proxy_url=settings["proxy_url"],
        )
        self.storage.update_catalog_album(alb["album_id"], status="queued", last_job_id=jobs[0]["id"])
        self._emit_log(
            "catalog",
            f"Auto-cola: {alb['album_artist']} — {alb['album_name']}",
            stream="system",
        )
        self._emit_catalog_updated()
        return True

    def clear_finished_history(self) -> int:
        """Delete finished jobs from storage and broadcast updated snapshot."""
        deleted = self.storage.clear_finished_history()
        self._broadcast(self.get_snapshot())
        return deleted

    def _broadcast(self, event: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for subscriber in self._subscribers:
            try:
                subscriber.put_nowait(event)
            except asyncio.QueueFull:
                with contextlib.suppress(asyncio.QueueEmpty):
                    subscriber.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    subscriber.put_nowait(event)
            except Exception:
                dead.append(subscriber)
        for sub in dead:
            self._subscribers.discard(sub)

    def _emit_log(self, job_id: str, line: str, stream: str = "stdout") -> None:
        cleaned = strip_ansi(line).rstrip()
        if not cleaned:
            return
        entry = {
            "type": "log",
            "job_id": job_id,
            "timestamp": utc_now_iso(),
            "stream": stream,
            "line": cleaned,
        }
        self._recent_logs.append(entry)
        self.storage.append_log(job_id, f"[{stream}] {cleaned}")
        self._broadcast(entry)

    def _emit_job_update(self, job: dict[str, Any]) -> None:
        changed = self.storage.sync_catalog_status_for_job(job["id"], job["query"], job["status"])
        self._broadcast({"type": "job_update", "job": job})
        if changed > 0:
            self._emit_catalog_updated()

    def _emit_catalog_updated(self) -> None:
        self._broadcast({"type": "catalog_updated", "stats": self.storage.get_catalog_stats()})

    async def import_playlist_to_catalog(
        self,
        playlist_url: str,
        *,
        proxy_url: str = "",
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        """Extract all unique albums from a Spotify playlist URL anonymously via spotdl's spotapi runtime."""
        playlist_id = extract_spotify_playlist_id(playlist_url)
        clean_proxy = validate_proxy_url(proxy_url)

        env = get_augmented_env()
        if clean_proxy:
            env["HTTP_PROXY"] = clean_proxy
            env["HTTPS_PROXY"] = clean_proxy
            env["http_proxy"] = clean_proxy
            env["https_proxy"] = clean_proxy
            env.setdefault("NO_PROXY", "127.0.0.1,localhost")

        spotdl_bin = self._find_binary("spotdl", env)
        if not spotdl_bin:
            raise ValidationError("No se encontró 'spotdl' en el sistema para analizar la playlist.")

        spotdl_python = resolve_spotdl_python(spotdl_bin)
        if not spotdl_python:
            raise ValidationError(
                "No se pudo determinar el intérprete Python de spotdl. Alternativamente, importa un CSV de Exportify."
            )

        self._emit_log(
            "catalog",
            f"Analizando playlist de Spotify ({playlist_id}) de forma anónima…",
            stream="system",
        )

        proc = await self._create_subprocess_exec(
            spotdl_python,
            "-c",
            PLAYLIST_EXTRACTOR_SCRIPT,
            playlist_id,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
            raise ValidationError("Tiempo de espera agotado al analizar la playlist.") from exc

        stdout_text = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_text = stderr_b.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            err = _extract_error_summary(stdout_text, stderr_text, proc.returncode or 1)
            self._emit_log("catalog", f"Error al analizar playlist: {err}", stream="stderr")
            raise ValidationError(f"No se pudo analizar la playlist: {err}")

        try:
            extracted = json.loads(stdout_text)
        except json.JSONDecodeError as exc:
            raise ValidationError("Respuesta inesperada al extraer álbumes de la playlist.") from exc

        albums = extracted.get("albums") or []
        if not albums:
            raise ValidationError("La playlist no devolvió álbumes de Spotify válidos.")

        summary = self.storage.upsert_catalog_albums(albums)
        source_name = str(extracted.get("source_name") or f"Playlist {playlist_id}")
        total_tracks = int(extracted.get("total_tracks") or 0)
        self._emit_log(
            "catalog",
            f"Catálogo actualizado desde '{source_name}': {len(albums)} álbumes únicos de {total_tracks} canciones.",
            stream="system",
        )
        self._emit_catalog_updated()
        return {
            "source_name": source_name,
            "total_tracks": total_tracks,
            "extracted_albums": len(albums),
            **summary,
            "stats": self.storage.get_catalog_stats(),
        }

    def import_file_to_catalog(self, filename: str, content: str) -> dict[str, Any]:
        """Import deduplicated albums offline from an Exportify CSV or .spotdl JSON file."""
        clean_name = (filename or "archivo").strip()
        lower = clean_name.lower()
        stripped = (content or "").lstrip("\ufeff").lstrip()

        if lower.endswith(".spotdl") or lower.endswith(".json") or stripped.startswith("["):
            extracted = parse_albums_from_spotdl_json(content, source_name=clean_name)
        else:
            extracted = parse_albums_from_csv(content, source_name=clean_name)

        summary = self.storage.upsert_catalog_albums(extracted["albums"])
        self._emit_log(
            "catalog",
            f"Importación offline ({extracted['source_name']}): {len(extracted['albums'])} álbumes únicos de {extracted['total_tracks']} canciones.",
            stream="system",
        )
        self._emit_catalog_updated()
        return {
            "source_name": extracted["source_name"],
            "total_tracks": extracted["total_tracks"],
            "extracted_albums": len(extracted["albums"]),
            **summary,
            "stats": self.storage.get_catalog_stats(),
        }

    async def enqueue_catalog_batch(
        self,
        *,
        batch_size: int = 15,
        min_hits: int = 1,
        exclude_various: bool = False,
        search: str = "",
        sort_by: str = "hits_desc",
        output_dir: str | Path,
        audio_format: str = "mp3",
        bitrate: str = "320k",
        template_key: str = "artist_album",
        skip_existing: bool = True,
        generate_lrc: bool = False,
        safety_profile: str = "safe",
        proxy_url: str = "",
    ) -> dict[str, Any]:
        """Pick the next N pending albums matching filters and enqueue each as an individual album download."""
        if not (1 <= batch_size <= 50):
            raise ValidationError("El tamaño de lote debe estar entre 1 y 50 álbumes.")

        selected = self.storage.pick_next_pending_albums(
            batch_size,
            min_hits=min_hits,
            exclude_various=exclude_various,
            search=search,
            sort_by=sort_by,
        )
        if not selected:
            raise ValidationError("No hay álbumes pendientes que coincidan con los filtros actuales.")

        raw_queries = "\n".join(alb["album_url"] for alb in selected)
        jobs = await self.enqueue_batch(
            raw_queries,
            output_dir=output_dir,
            audio_format=audio_format,
            bitrate=bitrate,
            template_key=template_key,
            skip_existing=skip_existing,
            generate_lrc=generate_lrc,
            fetch_albums=False,  # Each URL is already a full album
            safety_profile=safety_profile,
            proxy_url=proxy_url,
        )

        for alb, job in zip(selected, jobs):
            self.storage.update_catalog_album(alb["album_id"], status="queued", last_job_id=job["id"])

        self._emit_catalog_updated()
        return {
            "enqueued": len(jobs),
            "jobs": jobs,
            "stats": self.storage.get_catalog_stats(),
        }

    async def enqueue_catalog_album(
        self,
        album_id: str,
        *,
        output_dir: str | Path,
        audio_format: str = "mp3",
        bitrate: str = "320k",
        template_key: str = "artist_album",
        skip_existing: bool = True,
        generate_lrc: bool = False,
        safety_profile: str = "safe",
        proxy_url: str = "",
    ) -> dict[str, Any]:
        """Enqueue one specific album from the catalog."""
        album = self.storage.get_catalog_album(album_id)
        if album is None:
            raise KeyError(f"Álbum no encontrado en el catálogo: {album_id}")
        jobs = await self.enqueue_batch(
            album["album_url"],
            output_dir=output_dir,
            audio_format=audio_format,
            bitrate=bitrate,
            template_key=template_key,
            skip_existing=skip_existing,
            generate_lrc=generate_lrc,
            fetch_albums=False,
            safety_profile=safety_profile,
            proxy_url=proxy_url,
        )
        updated_album = self.storage.update_catalog_album(
            album_id, status="queued", last_job_id=jobs[0]["id"]
        )
        self._emit_catalog_updated()
        return {
            "album": updated_album,
            "job": jobs[0],
            "stats": self.storage.get_catalog_stats(),
        }

    async def enqueue_batch(
        self,
        raw_queries: str,
        *,
        output_dir: str | Path,
        audio_format: str = "mp3",
        bitrate: str = "320k",
        template_key: str = "flat",
        skip_existing: bool = True,
        generate_lrc: bool = False,
        fetch_albums: bool = False,
        safety_profile: str = "safe",
        proxy_url: str = "",
    ) -> list[dict[str, Any]]:
        """Validate inputs, persist preferences, and enqueue one job per line."""
        queries = parse_queries_multiline(raw_queries)
        resolved_dir = self.path_guard.resolve_allowed(output_dir, must_exist=False, must_be_dir=True)
        clean_proxy = validate_proxy_url(proxy_url)
        profile_key = (safety_profile or "safe").strip().lower()

        # Validate options & preview command before creating jobs
        spotdl_preview_bin = self._find_binary("spotdl", get_augmented_env()) or "spotdl"
        previews: list[tuple[str, str]] = []
        for query in queries:
            cmd = build_spotdl_command(
                spotdl_bin=spotdl_preview_bin,
                query=query,
                output_dir=resolved_dir,
                audio_format=audio_format,
                bitrate=bitrate,
                template_key=template_key,
                skip_existing=skip_existing,
                generate_lrc=generate_lrc,
                fetch_albums=fetch_albums,
                safety_profile=profile_key,
                proxy_url=clean_proxy,
            )
            previews.append((query, format_command_preview(cmd)))

        # Persist chosen preferences
        self.storage.update_preferences(
            {
                "output_dir": str(resolved_dir),
                "audio_format": audio_format.strip().lower(),
                "bitrate": bitrate.strip().lower(),
                "template_key": template_key,
                "skip_existing": bool(skip_existing),
                "generate_lrc": bool(generate_lrc),
                "fetch_albums": bool(fetch_albums),
                "safety_profile": profile_key,
                "proxy_url": clean_proxy,
            }
        )

        created_jobs: list[dict[str, Any]] = []
        pattern = OUTPUT_TEMPLATES[template_key]["pattern"]
        for query, cmd_preview in previews:
            job_record = {
                "id": uuid.uuid4().hex[:12],
                "query": query,
                "audio_format": audio_format.strip().lower(),
                "bitrate": bitrate.strip().lower(),
                "template_key": template_key,
                "output_template": pattern,
                "output_dir": str(resolved_dir),
                "skip_existing": bool(skip_existing),
                "generate_lrc": bool(generate_lrc),
                "fetch_albums": bool(fetch_albums),
                "safety_profile": profile_key,
                "proxy_url": clean_proxy,
                "status": "queued",
                "command_preview": cmd_preview,
                "created_at": utc_now_iso(),
            }
            created = self.storage.create_job(job_record)
            created_jobs.append(created)
            self._emit_job_update(created)
            self._emit_log(created["id"], f"Tarea encolada: {query}", stream="system")
            await self._queue.put(created["id"])

        return created_jobs

    async def cancel_job(self, job_id: str) -> dict[str, Any]:
        """Cancel a queued job or send SIGTERM to a running spotdl subprocess."""
        job = self.storage.get_job(job_id)
        if job is None:
            raise KeyError(f"Tarea no encontrada: {job_id}")

        status = job["status"]
        if status == "queued":
            self._cancelled_jobs.add(job_id)
            updated = self.storage.update_job(
                job_id,
                status="cancelled",
                finished_at=utc_now_iso(),
                error_message="Cancelado antes de iniciar.",
            )
            assert updated is not None
            self._emit_log(job_id, "Tarea cancelada en cola.", stream="system")
            self._emit_job_update(updated)
            return updated

        if status == "downloading":
            self._cancelled_jobs.add(job_id)
            proc = self._active_processes.get(job_id)
            if proc is not None:
                self._emit_log(job_id, "Enviando señal SIGTERM al proceso spotdl...", stream="system")
                self._send_sigterm(proc)
                asyncio.create_task(self._escalate_kill_if_needed(job_id, proc))
            return job

        raise ValidationError(f"No se puede cancelar una tarea en estado '{status}'.")

    async def retry_job(self, job_id: str) -> dict[str, Any]:
        """Re-enqueue a failed or cancelled job with its original settings."""
        job = self.storage.get_job(job_id)
        if job is None:
            raise KeyError(f"Tarea no encontrada: {job_id}")

        if job["status"] not in {"error", "cancelled"}:
            raise ValidationError("Solo se pueden reintentar tareas con estado Error o Cancelado.")

        resolved_dir = self.path_guard.resolve_allowed(job["output_dir"], must_exist=False, must_be_dir=True)
        spotdl_preview_bin = self._find_binary("spotdl", get_augmented_env()) or "spotdl"
        cmd = build_spotdl_command(
            spotdl_bin=spotdl_preview_bin,
            query=job["query"],
            output_dir=resolved_dir,
            audio_format=job["audio_format"],
            bitrate=job["bitrate"],
            template_key=job["template_key"],
            skip_existing=job["skip_existing"],
            generate_lrc=job["generate_lrc"],
            fetch_albums=job.get("fetch_albums", False),
            safety_profile=job.get("safety_profile", "safe"),
            proxy_url=job.get("proxy_url", ""),
        )

        self._cancelled_jobs.discard(job_id)
        self._auto_retry_counts.pop(job_id, None)
        updated = self.storage.update_job(
            job_id,
            status="queued",
            command_preview=format_command_preview(cmd),
            started_at=None,
            finished_at=None,
            return_code=None,
            error_message=None,
        )
        assert updated is not None
        self._emit_log(job_id, "--- Reintentando descarga ---", stream="system")
        self._emit_job_update(updated)
        await self._queue.put(job_id)
        return updated

    def _send_sigterm(self, proc: Any) -> None:
        """Send SIGTERM cleanly to the subprocess (or its process group when isolated)."""
        if getattr(proc, "returncode", None) is not None:
            return
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            try:
                pgid = os.getpgid(pid)
                if pgid == pid:
                    os.killpg(pgid, signal.SIGTERM)
                    return
            except (OSError, AttributeError):
                pass
        with contextlib.suppress(ProcessLookupError, OSError):
            if hasattr(proc, "send_signal"):
                proc.send_signal(signal.SIGTERM)
            elif hasattr(proc, "terminate"):
                proc.terminate()

    async def _escalate_kill_if_needed(self, job_id: str, proc: Any) -> None:
        await asyncio.sleep(self._cancel_grace_seconds)
        if self._active_processes.get(job_id) is proc and getattr(proc, "returncode", None) is None:
            self._emit_log(job_id, "El proceso no respondió a SIGTERM; enviando SIGKILL.", stream="system")
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()

    async def _interruptible_cooldown(self, seconds: float, reason: str, job_id: str = "queue") -> None:
        """Pause the queue worker safely for a cooldown window that can be interrupted by pause/resume/stop."""
        actual = max(0.0, seconds * self._delay_scale)
        if actual <= 0.0:
            return
        self._cooldown_wake.clear()
        self._cooldown_until = (datetime.now(timezone.utc) + timedelta(seconds=actual)).isoformat()
        self._cooldown_reason = reason
        self._emit_log(job_id, reason, stream="system")
        self._emit_queue_state()
        try:
            await asyncio.wait_for(self._cooldown_wake.wait(), timeout=actual)
        except asyncio.TimeoutError:
            pass
        finally:
            self._cooldown_until = None
            self._cooldown_reason = None
            self._emit_queue_state()

    async def _read_stream(
        self,
        job_id: str,
        stream: asyncio.StreamReader | None,
        stream_name: str,
        signals_out: dict[str, Any],
    ) -> str | None:
        """Read subprocess output progressively, handling both \\n and \\r updates and detecting rate limits."""
        if stream is None:
            return None

        last_non_empty: str | None = None
        buffer = bytearray()

        def inspect_line(text: str) -> None:
            if BOT_CHECK_RE.search(text):
                signals_out["bot_check"] = True
            if DISK_IO_ERROR_RE.search(text):
                signals_out["disk_io_error"] = True
            if RATE_LIMIT_RE.search(text):
                signals_out["rate_limit"] = True
                match = RETRY_AFTER_RE.search(text)
                if match:
                    try:
                        signals_out["retry_after"] = int(match.group(1))
                    except ValueError:
                        pass

        while True:
            chunk = await stream.read(1024)
            if not chunk:
                break
            buffer.extend(chunk)
            while True:
                idx_n = buffer.find(b"\n")
                idx_r = buffer.find(b"\r")
                indices = [i for i in (idx_n, idx_r) if i != -1]
                if not indices:
                    break
                cut = min(indices)
                raw_line = bytes(buffer[:cut])
                del buffer[: cut + 1]
                text = strip_ansi(raw_line.decode("utf-8", errors="replace")).strip()
                if text:
                    last_non_empty = text
                    inspect_line(text)
                    self._emit_log(job_id, text, stream=stream_name)

        if buffer:
            text = strip_ansi(bytes(buffer).decode("utf-8", errors="replace")).strip()
            if text:
                last_non_empty = text
                inspect_line(text)
                self._emit_log(job_id, text, stream=stream_name)

        return last_non_empty

    async def _worker_loop(self) -> None:
        while self._running:
            if self._paused:
                await self._resume_event.wait()
                if not self._running:
                    break
            if self._queue.empty() and self._auto_catalog["enabled"] and not self._paused:
                await self._enqueue_next_auto_catalog_album()
            job_id = await self._queue.get()
            try:
                if self._paused:
                    await self._resume_event.wait()
                if not self._running:
                    break
                await self._execute_job(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive fallback
                self._emit_log(job_id, f"Error inesperado en el gestor de cola: {exc}", stream="stderr")
                updated = self.storage.update_job(
                    job_id,
                    status="error",
                    finished_at=utc_now_iso(),
                    error_message=str(exc),
                )
                if updated is not None:
                    self._emit_job_update(updated)
            finally:
                self._queue.task_done()

    async def _execute_job(self, job_id: str) -> None:
        job = self.storage.get_job(job_id)
        if job is None:
            return
        if job_id in self._cancelled_jobs or job["status"] == "cancelled":
            self._cancelled_jobs.discard(job_id)
            return

        env = get_augmented_env()
        proxy_url = job.get("proxy_url") or ""
        if proxy_url:
            env["HTTP_PROXY"] = proxy_url
            env["HTTPS_PROXY"] = proxy_url
            env["http_proxy"] = proxy_url
            env["https_proxy"] = proxy_url
            env.setdefault("NO_PROXY", "127.0.0.1,localhost")

        spotdl_bin = self._find_binary("spotdl", env)
        if not spotdl_bin:
            error_msg = "No se encontró 'spotdl' en PATH (incluyendo ~/.local/bin). Instálalo con: pipx install spotdl"
            self._emit_log(job_id, error_msg, stream="stderr")
            updated = self.storage.update_job(
                job_id,
                status="error",
                started_at=utc_now_iso(),
                finished_at=utc_now_iso(),
                error_message=error_msg,
            )
            if updated is not None:
                self._emit_job_update(updated)
            return

        safety_profile = job.get("safety_profile") or "safe"
        try:
            output_dir = self.path_guard.resolve_allowed(job["output_dir"], must_exist=False, must_be_dir=True)
        except Exception as exc:
            self._emit_log(job_id, f"Error validando ruta de destino: {exc}", stream="stderr")
            updated = self.storage.update_job(
                job_id,
                status="error",
                started_at=utc_now_iso(),
                finished_at=utc_now_iso(),
                error_message=str(exc),
            )
            if updated is not None:
                self._emit_job_update(updated)
            return

        # Guard against disconnected external drives before creating folders or spawning spotdl
        while self._running:
            if job_id in self._cancelled_jobs or (self.storage.get_job(job_id) or {}).get("status") == "cancelled":
                self._cancelled_jobs.discard(job_id)
                return
            mount_ok, mount_reason = self._check_mount(output_dir)
            if mount_ok:
                break
            reason_text = mount_reason or "El disco externo de destino no está montado."
            self._emit_log(job_id, reason_text, stream="stderr")
            waiting = self.storage.update_job(
                job_id,
                status="queued",
                error_message=reason_text,
            )
            if waiting is not None:
                self._emit_job_update(waiting)
            self.pause_queue(reason=reason_text)
            await self._resume_event.wait()

        if not self._running:
            return
        if job_id in self._cancelled_jobs or (self.storage.get_job(job_id) or {}).get("status") == "cancelled":
            self._cancelled_jobs.discard(job_id)
            return

        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            cmd = build_spotdl_command(
                spotdl_bin=spotdl_bin,
                query=job["query"],
                output_dir=output_dir,
                audio_format=job["audio_format"],
                bitrate=job["bitrate"],
                template_key=job["template_key"],
                skip_existing=job["skip_existing"],
                generate_lrc=job["generate_lrc"],
                fetch_albums=job.get("fetch_albums", False),
                safety_profile=safety_profile,
                proxy_url=proxy_url,
            )
        except Exception as exc:
            self._emit_log(job_id, f"Error preparando la descarga: {exc}", stream="stderr")
            updated = self.storage.update_job(
                job_id,
                status="error",
                started_at=utc_now_iso(),
                finished_at=utc_now_iso(),
                error_message=str(exc),
            )
            if updated is not None:
                self._emit_job_update(updated)
            return

        cmd_preview = format_command_preview(cmd)
        started = self.storage.update_job(
            job_id,
            status="downloading",
            command_preview=cmd_preview,
            started_at=utc_now_iso(),
            error_message=None,
        )
        if started is not None:
            self._emit_job_update(started)
        self._emit_log(job_id, f"$ {cmd_preview}", stream="system")

        try:
            proc = await self._create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(output_dir),
                env=env,
                start_new_session=True,
            )
        except OSError as exc:
            error_msg = f"No se pudo iniciar spotdl: {exc}"
            self._emit_log(job_id, error_msg, stream="stderr")
            updated = self.storage.update_job(
                job_id,
                status="error",
                finished_at=utc_now_iso(),
                error_message=error_msg,
            )
            if updated is not None:
                self._emit_job_update(updated)
            return

        stream_signals: dict[str, Any] = {
            "bot_check": False,
            "rate_limit": False,
            "disk_io_error": False,
            "retry_after": None,
        }
        self._active_processes[job_id] = proc
        try:
            last_stdout, last_stderr = await asyncio.gather(
                self._read_stream(job_id, proc.stdout, "stdout", stream_signals),
                self._read_stream(job_id, proc.stderr, "stderr", stream_signals),
            )
            return_code = await proc.wait()
        finally:
            self._active_processes.pop(job_id, None)

        was_cancelled = job_id in self._cancelled_jobs
        self._cancelled_jobs.discard(job_id)

        if was_cancelled:
            self._emit_log(job_id, "Descarga cancelada por el usuario.", stream="system")
            final_job = self.storage.update_job(
                job_id,
                status="cancelled",
                finished_at=utc_now_iso(),
                return_code=return_code,
                error_message="Cancelado por el usuario.",
            )
            if final_job is not None:
                self._emit_job_update(final_job)
            return

        mount_still_ok, mount_err = self._check_mount(output_dir)
        if return_code == 0 and mount_still_ok and not stream_signals["bot_check"] and not stream_signals["disk_io_error"]:
            self._consecutive_rate_limits = 0
            self._auto_retry_counts.pop(job_id, None)
            self._completed_since_rest += 1
            self._emit_log(job_id, "Descarga completada correctamente.", stream="system")
            final_job = self.storage.update_job(
                job_id,
                status="completed",
                finished_at=utc_now_iso(),
                return_code=0,
                error_message=None,
            )
            if final_job is not None:
                self._emit_job_update(final_job)
            self._broadcast({"type": "files_changed", "output_dir": str(output_dir)})

            # Track cycle progress in unattended auto-catalog mode
            did_long_cycle_rest = False
            if self._auto_catalog["enabled"]:
                self._auto_catalog["completed_in_cycle"] += 1
                self._auto_catalog["total_completed_session"] += 1
                self._emit_queue_state()

                cycle_size = int(self._auto_catalog["cycle_size"])
                cycle_rest_mins = int(self._auto_catalog["cycle_rest_minutes"])
                if self._auto_catalog["completed_in_cycle"] >= cycle_size:
                    self._auto_catalog["completed_in_cycle"] = 0
                    self._completed_since_rest = 0
                    has_more = bool(
                        self.storage.pick_next_pending_albums(1, **self._auto_catalog["filters"])
                    )
                    if has_more and cycle_rest_mins > 0 and not self._paused and self._running:
                        did_long_cycle_rest = True
                        await self._interruptible_cooldown(
                            float(cycle_rest_mins * 60),
                            f"Descanso largo automático ({cycle_rest_mins} min) tras completar {cycle_size} álbumes.",
                            job_id=job_id,
                        )

            # Polite cooldown between queued tasks (or before next auto-catalog album)
            has_pending_work = not self._queue.empty() or (
                self._auto_catalog["enabled"]
                and bool(self.storage.pick_next_pending_albums(1, **self._auto_catalog["filters"]))
            )
            if not did_long_cycle_rest and has_pending_work and not self._paused and self._running:
                profile = SAFETY_PROFILES.get(safety_profile, SAFETY_PROFILES["safe"])
                rest_every = profile["batch_rest_every"]
                if rest_every > 0 and self._completed_since_rest >= rest_every:
                    self._completed_since_rest = 0
                    rest_secs = float(profile["batch_rest_seconds"])
                    await self._interruptible_cooldown(
                        rest_secs,
                        f"Descanso preventivo de lote ({int(rest_secs)} s) para evitar bloqueos temporales.",
                        job_id=job_id,
                    )
                elif profile["job_delay_max"] > 0:
                    delay_secs = random.uniform(
                        float(profile["job_delay_min"]),
                        float(profile["job_delay_max"]),
                    )
                    await self._interruptible_cooldown(
                        delay_secs,
                        f"Pausa preventiva entre tareas ({int(round(delay_secs))} s) para mantener un ritmo seguro.",
                        job_id=job_id,
                    )
            return

        # External disk disconnected or I/O write error mid-download -> re-queue safely and pause queue
        if not mount_still_ok or stream_signals["disk_io_error"]:
            msg = mount_err or (
                "Error de escritura o desconexión detectada en el disco de destino. "
                "La tarea se conservó en cola y la cola se pausó; reconecta el disco y pulsa «Reanudar cola»."
            )
            self._emit_log(job_id, msg, stream="stderr")
            requeued = self.storage.update_job(
                job_id,
                status="queued",
                started_at=None,
                finished_at=None,
                return_code=return_code,
                error_message=msg,
            )
            if requeued is not None:
                self._emit_job_update(requeued)
            self.pause_queue(reason=msg)
            await self._queue.put(job_id)
            return

        # Anti-bot / CAPTCHA verification detected -> immediately pause queue, never attempt to bypass
        if stream_signals["bot_check"]:
            msg = (
                "Se detectó una solicitud de verificación humana / bloqueo anti-bot. "
                "La cola se pausó automáticamente para evitar riesgos; espera un tiempo o cambia de red/VPN antes de reanudar."
            )
            self._emit_log(job_id, msg, stream="stderr")
            final_job = self.storage.update_job(
                job_id,
                status="error",
                finished_at=utc_now_iso(),
                return_code=return_code,
                error_message=msg,
            )
            if final_job is not None:
                self._emit_job_update(final_job)
            self.pause_queue(
                reason="Verificación anti-bot detectada. Cola detenida por seguridad hasta que decidas reanudar."
            )
            return

        # Rate-limit (429 / Too Many Requests) -> respectful backoff cooldown or pause if persistent
        if stream_signals["rate_limit"]:
            self._consecutive_rate_limits += 1
            attempts = self._auto_retry_counts.get(job_id, 0) + 1
            self._auto_retry_counts[job_id] = attempts

            if self._consecutive_rate_limits >= self._max_consecutive_rate_limits:
                msg = (
                    "Se detectaron múltiples límites de peticiones (429) consecutivos. "
                    "La cola se pausó automáticamente para evitar un bloqueo prolongado de tu IP."
                )
                self._emit_log(job_id, msg, stream="stderr")
                final_job = self.storage.update_job(
                    job_id,
                    status="error",
                    finished_at=utc_now_iso(),
                    return_code=return_code,
                    error_message=msg,
                )
                if final_job is not None:
                    self._emit_job_update(final_job)
                self.pause_queue(reason=msg)
                return

            if attempts <= self._max_auto_rate_limit_retries:
                retry_after = stream_signals["retry_after"]
                if isinstance(retry_after, int) and retry_after > 0:
                    wait_secs = float(min(max(retry_after + 15, 60), 900))
                else:
                    wait_secs = float(
                        min(
                            self._rate_limit_backoff_base * (2 ** (self._consecutive_rate_limits - 1)),
                            600.0,
                        )
                    )
                requeued = self.storage.update_job(
                    job_id,
                    status="queued",
                    started_at=None,
                    finished_at=None,
                    return_code=return_code,
                    error_message=(
                        f"Límite temporal (429) detectado. Enfriando {int(wait_secs)} s "
                        f"antes del reintento automático ({attempts}/{self._max_auto_rate_limit_retries})."
                    ),
                )
                if requeued is not None:
                    self._emit_job_update(requeued)
                await self._queue.put(job_id)
                await self._interruptible_cooldown(
                    wait_secs,
                    f"Límite 429 detectado: pausando {int(wait_secs)} s antes de reintentar automáticamente.",
                    job_id=job_id,
                )
                return

        # Standard non-zero failure
        err_detail = last_stderr or last_stdout or f"spotdl terminó con código de salida {return_code}"
        self._emit_log(job_id, f"Descarga fallida (código {return_code}).", stream="stderr")
        final_job = self.storage.update_job(
            job_id,
            status="error",
            finished_at=utc_now_iso(),
            return_code=return_code,
            error_message=err_detail,
        )
        if final_job is not None:
            self._emit_job_update(final_job)
