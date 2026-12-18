"""FastAPI server for SpotDL Studio: REST API, FS explorer, audio streaming, and live logs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Mapping

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.manager import (
    ALLOWED_BITRATES,
    ALLOWED_FORMATS,
    AUDIO_MIME_TYPES,
    OUTPUT_TEMPLATES,
    SAFETY_PROFILES,
    DownloadManager,
    PathAccessError,
    PathGuard,
    ValidationError,
    check_health,
    find_binary,
    validate_proxy_url,
)
from app.storage import Storage

STATIC_DIR = Path(__file__).resolve().parent / "static"


class DownloadBatchRequest(BaseModel):
    queries: str = Field(..., min_length=1, description="Spotify links or text searches, one per line")
    output_dir: str = Field(..., min_length=1, description="Destination folder path")
    audio_format: str = Field(default="mp3")
    bitrate: str = Field(default="320k")
    template_key: str = Field(default="flat")
    skip_existing: bool = Field(default=True)
    generate_lrc: bool = Field(default=False)
    fetch_albums: bool = Field(default=False)
    safety_profile: str = Field(default="safe")
    proxy_url: str = Field(default="")


class PreferencesUpdateRequest(BaseModel):
    output_dir: str | None = None
    audio_format: str | None = None
    bitrate: str | None = None
    template_key: str | None = None
    skip_existing: bool | None = None
    generate_lrc: bool | None = None
    fetch_albums: bool | None = None
    safety_profile: str | None = None
    proxy_url: str | None = None


class MkdirRequest(BaseModel):
    parent_path: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=128)


class CatalogImportPlaylistRequest(BaseModel):
    playlist_url: str = Field(..., min_length=10, max_length=500)
    proxy_url: str = Field(default="")


class CatalogImportFileRequest(BaseModel):
    filename: str = Field(default="playlist.csv", max_length=255)
    content: str = Field(..., min_length=1, max_length=15_000_000)


class CatalogEnqueueBatchRequest(BaseModel):
    batch_size: int = Field(default=15, ge=1, le=50)
    min_hits: int = Field(default=1, ge=1, le=100)
    exclude_various: bool = Field(default=False)
    search: str = Field(default="", max_length=200)
    sort_by: str = Field(default="hits_desc")
    output_dir: str = Field(..., min_length=1)
    audio_format: str = Field(default="mp3")
    bitrate: str = Field(default="320k")
    template_key: str = Field(default="artist_album")
    skip_existing: bool = Field(default=True)
    generate_lrc: bool = Field(default=False)
    safety_profile: str = Field(default="safe")
    proxy_url: str = Field(default="")


class CatalogEnqueueSingleRequest(BaseModel):
    output_dir: str = Field(..., min_length=1)
    audio_format: str = Field(default="mp3")
    bitrate: str = Field(default="320k")
    template_key: str = Field(default="artist_album")
    skip_existing: bool = Field(default=True)
    generate_lrc: bool = Field(default=False)
    safety_profile: str = Field(default="safe")
    proxy_url: str = Field(default="")


class CatalogPatchRequest(BaseModel):
    status: str = Field(..., min_length=1)


class CatalogAutoStartRequest(BaseModel):
    cycle_size: int = Field(default=15, ge=1, le=100)
    cycle_rest_minutes: int = Field(default=10, ge=0, le=120)
    min_hits: int = Field(default=1, ge=1, le=100)
    exclude_various: bool = Field(default=False)
    search: str = Field(default="", max_length=200)
    sort_by: str = Field(default="hits_desc")
    output_dir: str = Field(..., min_length=1)
    audio_format: str = Field(default="mp3")
    bitrate: str = Field(default="320k")
    template_key: str = Field(default="artist_album")
    skip_existing: bool = Field(default=True)
    generate_lrc: bool = Field(default=False)
    safety_profile: str = Field(default="ultra_safe")
    proxy_url: str = Field(default="")


def create_app(
    *,
    db_path: Path | str | None = None,
    allowed_roots: list[Path] | None = None,
    default_output_dir: Path | None = None,
    binary_finder: Callable[[str, Mapping[str, str] | None], str | None] | None = None,
    subprocess_factory: Callable[..., Any] | None = None,
    delay_scale: float = 1.0,
) -> FastAPI:
    """Create and configure a SpotDL Studio FastAPI application instance."""
    path_guard = PathGuard(allowed_roots=allowed_roots, default_output_dir=default_output_dir)
    storage = Storage(db_path=db_path, default_output_dir=path_guard.default_output_dir)
    manager = DownloadManager(
        storage=storage,
        path_guard=path_guard,
        binary_finder=binary_finder or find_binary,
        subprocess_factory=subprocess_factory,
        delay_scale=delay_scale,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        with contextlib.suppress(OSError, PathAccessError):
            path_guard.ensure_default_output_dir()
        await manager.start()
        try:
            yield
        finally:
            await manager.stop()
            storage.close()

    application = FastAPI(
        title="SpotDL Studio",
        description="Interfaz web local para spotdl",
        version="1.0.0",
        lifespan=lifespan,
    )

    application.state.storage = storage
    application.state.path_guard = path_guard
    application.state.manager = manager

    if STATIC_DIR.is_dir():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @application.get("/api/health")
    async def api_health() -> dict[str, Any]:
        return await check_health()

    @application.get("/api/config")
    async def api_config() -> dict[str, Any]:
        prefs = storage.get_preferences()
        # Ensure saved output_dir stays inside allowed roots; fallback cleanly if roots changed
        try:
            resolved_pref_dir = path_guard.resolve_allowed(prefs["output_dir"], must_exist=False)
            prefs["output_dir"] = str(resolved_pref_dir)
        except (PathAccessError, ValidationError):
            prefs["output_dir"] = str(path_guard.default_output_dir)

        return {
            "formats": list(ALLOWED_FORMATS),
            "bitrates": list(ALLOWED_BITRATES),
            "templates": list(OUTPUT_TEMPLATES.values()),
            "safety_profiles": [
                {
                    "key": p["key"],
                    "label": p["label"],
                    "description": p["description"],
                }
                for p in SAFETY_PROFILES.values()
            ],
            "default_output_dir": str(path_guard.default_output_dir),
            "preferences": prefs,
            "queue_state": manager.get_queue_state(),
        }

    @application.put("/api/preferences")
    async def api_update_preferences(payload: PreferencesUpdateRequest) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if payload.output_dir is not None:
            try:
                resolved = path_guard.resolve_allowed(payload.output_dir, must_exist=False, must_be_dir=True)
            except PathAccessError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except (ValidationError, NotADirectoryError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            updates["output_dir"] = str(resolved)

        if payload.audio_format is not None:
            fmt = payload.audio_format.strip().lower()
            if fmt not in ALLOWED_FORMATS:
                raise HTTPException(status_code=400, detail=f"Formato no soportado: {payload.audio_format}")
            updates["audio_format"] = fmt

        if payload.bitrate is not None:
            br = payload.bitrate.strip().lower()
            if br not in ALLOWED_BITRATES:
                raise HTTPException(status_code=400, detail=f"Bitrate no soportado: {payload.bitrate}")
            updates["bitrate"] = br

        if payload.template_key is not None:
            if payload.template_key not in OUTPUT_TEMPLATES:
                raise HTTPException(status_code=400, detail=f"Plantilla no soportada: {payload.template_key}")
            updates["template_key"] = payload.template_key

        if payload.skip_existing is not None:
            updates["skip_existing"] = bool(payload.skip_existing)

        if payload.generate_lrc is not None:
            updates["generate_lrc"] = bool(payload.generate_lrc)

        if payload.fetch_albums is not None:
            updates["fetch_albums"] = bool(payload.fetch_albums)

        if payload.safety_profile is not None:
            prof = payload.safety_profile.strip().lower()
            if prof not in SAFETY_PROFILES:
                raise HTTPException(status_code=400, detail=f"Perfil de protección no soportado: {payload.safety_profile}")
            updates["safety_profile"] = prof

        if payload.proxy_url is not None:
            try:
                updates["proxy_url"] = validate_proxy_url(payload.proxy_url)
            except ValidationError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        prefs = storage.update_preferences(updates)
        return {"preferences": prefs}

    @application.get("/api/downloads")
    async def api_list_downloads(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        return {"jobs": storage.list_jobs(limit=limit)}

    @application.post("/api/downloads", status_code=201)
    async def api_enqueue_downloads(payload: DownloadBatchRequest) -> dict[str, Any]:
        try:
            jobs = await manager.enqueue_batch(
                payload.queries,
                output_dir=payload.output_dir,
                audio_format=payload.audio_format,
                bitrate=payload.bitrate,
                template_key=payload.template_key,
                skip_existing=payload.skip_existing,
                generate_lrc=payload.generate_lrc,
                fetch_albums=payload.fetch_albums,
                safety_profile=payload.safety_profile,
                proxy_url=payload.proxy_url,
            )
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValidationError, NotADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"jobs": jobs}

    @application.post("/api/downloads/{job_id}/cancel")
    async def api_cancel_download(job_id: str) -> dict[str, Any]:
        try:
            job = await manager.cancel_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValidationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"job": job}

    @application.post("/api/downloads/{job_id}/retry")
    async def api_retry_download(job_id: str) -> dict[str, Any]:
        try:
            job = await manager.retry_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValidationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"job": job}

    @application.delete("/api/downloads/history")
    async def api_clear_history() -> dict[str, Any]:
        deleted = manager.clear_finished_history()
        return {"deleted": deleted}

    @application.get("/api/queue/state")
    async def api_queue_state() -> dict[str, Any]:
        return {"queue_state": manager.get_queue_state()}

    @application.post("/api/queue/pause")
    async def api_queue_pause() -> dict[str, Any]:
        return {"queue_state": manager.pause_queue()}

    @application.post("/api/queue/resume")
    async def api_queue_resume() -> dict[str, Any]:
        return {"queue_state": manager.resume_queue()}

    # ======================== Album Catalog Endpoints ========================

    @application.get("/api/catalog")
    async def api_catalog_list(
        status: str = Query(default="pending"),
        min_hits: int = Query(default=1, ge=1, le=100),
        exclude_various: bool = Query(default=False),
        search: str = Query(default="", max_length=200),
        sort_by: str = Query(default="hits_desc"),
        limit: int = Query(default=150, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return storage.list_catalog_albums(
            status=status,
            min_hits=min_hits,
            exclude_various=exclude_various,
            search=search,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )

    @application.post("/api/catalog/import/playlist")
    async def api_catalog_import_playlist(payload: CatalogImportPlaylistRequest) -> dict[str, Any]:
        try:
            return await manager.import_playlist_to_catalog(
                payload.playlist_url,
                proxy_url=payload.proxy_url,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/catalog/import/file")
    async def api_catalog_import_file(payload: CatalogImportFileRequest) -> dict[str, Any]:
        try:
            return manager.import_file_to_catalog(payload.filename, payload.content)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/catalog/enqueue-batch", status_code=201)
    async def api_catalog_enqueue_batch(payload: CatalogEnqueueBatchRequest) -> dict[str, Any]:
        try:
            return await manager.enqueue_catalog_batch(
                batch_size=payload.batch_size,
                min_hits=payload.min_hits,
                exclude_various=payload.exclude_various,
                search=payload.search,
                sort_by=payload.sort_by,
                output_dir=payload.output_dir,
                audio_format=payload.audio_format,
                bitrate=payload.bitrate,
                template_key=payload.template_key,
                skip_existing=payload.skip_existing,
                generate_lrc=payload.generate_lrc,
                safety_profile=payload.safety_profile,
                proxy_url=payload.proxy_url,
            )
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValidationError, NotADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/catalog/{album_id}/enqueue", status_code=201)
    async def api_catalog_enqueue_single(
        album_id: str, payload: CatalogEnqueueSingleRequest
    ) -> dict[str, Any]:
        try:
            return await manager.enqueue_catalog_album(
                album_id,
                output_dir=payload.output_dir,
                audio_format=payload.audio_format,
                bitrate=payload.bitrate,
                template_key=payload.template_key,
                skip_existing=payload.skip_existing,
                generate_lrc=payload.generate_lrc,
                safety_profile=payload.safety_profile,
                proxy_url=payload.proxy_url,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValidationError, NotADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.patch("/api/catalog/{album_id}")
    async def api_catalog_patch_album(album_id: str, payload: CatalogPatchRequest) -> dict[str, Any]:
        try:
            return manager.set_catalog_album_status(album_id, payload.status)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.delete("/api/catalog")
    async def api_catalog_clear(only_finished: bool = Query(default=False)) -> dict[str, Any]:
        return manager.clear_catalog(only_finished=only_finished)

    @application.post("/api/catalog/auto/start")
    async def api_catalog_auto_start(payload: CatalogAutoStartRequest) -> dict[str, Any]:
        try:
            return await manager.start_auto_catalog(
                cycle_size=payload.cycle_size,
                cycle_rest_minutes=payload.cycle_rest_minutes,
                min_hits=payload.min_hits,
                exclude_various=payload.exclude_various,
                search=payload.search,
                sort_by=payload.sort_by,
                output_dir=payload.output_dir,
                audio_format=payload.audio_format,
                bitrate=payload.bitrate,
                template_key=payload.template_key,
                skip_existing=payload.skip_existing,
                generate_lrc=payload.generate_lrc,
                safety_profile=payload.safety_profile,
                proxy_url=payload.proxy_url,
            )
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValidationError, NotADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/catalog/auto/stop")
    async def api_catalog_auto_stop() -> dict[str, Any]:
        return manager.stop_auto_catalog()

    @application.get("/api/fs/list")
    async def api_fs_list(
        path: str | None = Query(default=None),
        show_hidden: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            return path_guard.list_directory(path=path, show_hidden=show_hidden)
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValidationError, NotADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/fs/mkdir", status_code=201)
    async def api_fs_mkdir(payload: MkdirRequest) -> dict[str, Any]:
        try:
            created = path_guard.create_subdirectory(payload.parent_path, payload.name)
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (ValidationError, NotADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"No se pudo crear la carpeta: {exc}") from exc

        return {"path": str(created), "name": created.name}

    @application.get("/api/audio/list")
    async def api_audio_list(directory: str | None = Query(default=None)) -> dict[str, Any]:
        target = directory or storage.get_preferences().get("output_dir") or str(path_guard.default_output_dir)
        try:
            resolved_dir = path_guard.resolve_allowed(target, must_exist=False, must_be_dir=True)
            files = path_guard.list_audio_files(resolved_dir)
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValidationError, NotADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "directory": str(resolved_dir),
            "exists": resolved_dir.exists(),
            "files": files,
        }

    @application.get("/api/audio/stream")
    async def api_audio_stream(path: str = Query(..., min_length=1)) -> FileResponse:
        try:
            audio_path = path_guard.resolve_audio_file(path)
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValidationError, IsADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        media_type = (
            AUDIO_MIME_TYPES.get(audio_path.suffix.lower())
            or mimetypes.guess_type(audio_path.name)[0]
            or "application/octet-stream"
        )
        return FileResponse(path=audio_path, media_type=media_type)

    @application.websocket("/ws/logs")
    async def ws_logs(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = manager.subscribe()

        async def sender() -> None:
            await websocket.send_json(manager.get_snapshot())
            while True:
                event = await queue.get()
                await websocket.send_json(event)

        async def receiver() -> None:
            while True:
                message = await websocket.receive_text()
                if message == "ping":
                    await websocket.send_json({"type": "pong"})

        sender_task = asyncio.create_task(sender())
        receiver_task = asyncio.create_task(receiver())
        try:
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                with contextlib.suppress(WebSocketDisconnect, asyncio.CancelledError):
                    task.result()
        except WebSocketDisconnect:
            pass
        finally:
            manager.unsubscribe(queue)

    @application.get("/api/events")
    async def api_sse_events(request: Request) -> StreamingResponse:
        """Server-Sent Events fallback stream for live queue and log updates."""
        queue = manager.subscribe()

        async def event_generator() -> AsyncIterator[str]:
            try:
                snapshot = manager.get_snapshot()
                yield f"event: snapshot\ndata: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15.0)
                        ev_type = event.get("type", "message")
                        yield f"event: {ev_type}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                manager.unsubscribe(queue)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return application


app = create_app()
