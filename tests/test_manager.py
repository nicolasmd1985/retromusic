"""Unit and integration tests with mocks for SpotDL Studio."""

from __future__ import annotations

import asyncio
import signal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.manager import (
    ALLOWED_BITRATES,
    ALLOWED_FORMATS,
    OUTPUT_TEMPLATES,
    SAFETY_PROFILES,
    DownloadManager,
    PathAccessError,
    PathGuard,
    ValidationError,
    build_spotdl_command,
    check_external_mount,
    check_health,
    extract_spotify_album_id,
    extract_spotify_playlist_id,
    format_command_preview,
    get_augmented_env,
    mask_proxy_url,
    parse_albums_from_csv,
    parse_albums_from_spotdl_json,
    parse_queries_multiline,
    strip_ansi,
    validate_proxy_url,
)
from app.storage import Storage


class MockProcess:
    """Async mock mirroring asyncio.subprocess.Process for deterministic tests."""

    def __init__(
        self,
        *,
        stdout_chunks: list[bytes] | None = None,
        stderr_chunks: list[bytes] | None = None,
        return_code: int = 0,
        block_until_signal: bool = False,
    ) -> None:
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self._stdout_chunks = stdout_chunks or []
        self._stderr_chunks = stderr_chunks or []
        self._target_rc = return_code
        self._block_until_signal = block_until_signal
        self.returncode: int | None = None
        self.pid = -1  # Prevent os.getpgid from touching real processes
        self.signals_received: list[int] = []
        self._done = asyncio.Event()
        self._feeder_task = asyncio.create_task(self._feed())

    async def _feed(self) -> None:
        for chunk in self._stdout_chunks:
            self.stdout.feed_data(chunk)
            await asyncio.sleep(0)
        for chunk in self._stderr_chunks:
            self.stderr.feed_data(chunk)
            await asyncio.sleep(0)

        if self._block_until_signal:
            await self._done.wait()
        else:
            self.returncode = self._target_rc
            self._done.set()

        self.stdout.feed_eof()
        self.stderr.feed_eof()

    def send_signal(self, sig: int) -> None:
        self.signals_received.append(sig)
        if self.returncode is None:
            self.returncode = -sig
            self._done.set()

    def terminate(self) -> None:
        self.send_signal(signal.SIGTERM)

    def kill(self) -> None:
        self.send_signal(signal.SIGKILL)

    async def wait(self) -> int:
        await self._done.wait()
        await self._feeder_task
        return self.returncode if self.returncode is not None else 0


# ======================== Command Builder & Templates ========================


def test_build_spotdl_command_defaults(tmp_path: Path) -> None:
    out_dir = tmp_path / "music"
    cmd = build_spotdl_command(
        spotdl_bin="/home/user/.local/bin/spotdl",
        query="Korn Blind",
        output_dir=out_dir,
    )
    assert cmd == [
        "/home/user/.local/bin/spotdl",
        "download",
        "Korn Blind",
        "--format",
        "mp3",
        "--bitrate",
        "320k",
        "--output",
        f"{out_dir.resolve().as_posix()}/{{title}}.{{output-ext}}",
        "--overwrite",
        "skip",
        "--headless",
        "--threads",
        "1",
        "--max-retries",
        "2",
        f"--yt-dlp-args={SAFETY_PROFILES['safe']['yt_dlp_args']}",
        "--simple-tui",
    ]
    assert "--user-auth" not in cmd
    assert "--cookie-file" not in cmd


def test_build_spotdl_command_safety_profiles_and_proxy(tmp_path: Path) -> None:
    ultra = build_spotdl_command(
        spotdl_bin="spotdl",
        query="Korn Blind",
        output_dir=tmp_path,
        safety_profile="ultra_safe",
        proxy_url="http://user:secret@127.0.0.1:8118",
    )
    assert "--threads" in ultra and ultra[ultra.index("--threads") + 1] == "1"
    assert "--max-retries" in ultra and ultra[ultra.index("--max-retries") + 1] == "1"
    yt_args_ultra = next(a for a in ultra if a.startswith("--yt-dlp-args="))
    assert "--limit-rate 500K" in yt_args_ultra
    assert "--no-cookies" in yt_args_ultra
    assert "--proxy" in ultra and ultra[ultra.index("--proxy") + 1] == "http://user:secret@127.0.0.1:8118"

    # Credentials must be masked in preview strings
    preview = format_command_preview(ultra)
    assert "secret" not in preview
    assert "***:***@127.0.0.1:8118" in preview
    assert mask_proxy_url("http://127.0.0.1:8118") == "http://127.0.0.1:8118"

    normal = build_spotdl_command(
        spotdl_bin="spotdl",
        query="Korn Blind",
        output_dir=tmp_path,
        safety_profile="normal",
    )
    assert "--threads" not in normal
    assert "--headless" in normal
    assert "--yt-dlp-args=--no-cookies" in normal

    # Proxy validation
    assert validate_proxy_url("") == ""
    assert validate_proxy_url("https://proxy.local:8443") == "https://proxy.local:8443"
    with pytest.raises(ValidationError):
        validate_proxy_url("socks5://127.0.0.1:9050")
    with pytest.raises(ValidationError):
        validate_proxy_url("http://127.0.0.1")
    with pytest.raises(ValidationError):
        validate_proxy_url("http://127.0.0.1:8118 --evil")


@pytest.mark.parametrize(
    ("template_key", "expected_pattern"),
    [
        ("flat", "{title}.{output-ext}"),
        ("artist_album", "{artist}/{album}/{track-number} - {title}.{output-ext}"),
        ("playlist", "{list-name}/{title}.{output-ext}"),
    ],
)
def test_build_spotdl_command_all_templates(
    tmp_path: Path, template_key: str, expected_pattern: str
) -> None:
    cmd = build_spotdl_command(
        spotdl_bin="/usr/local/bin/spotdl",
        query="https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
        output_dir=tmp_path,
        audio_format="flac",
        bitrate="256k",
        template_key=template_key,
        skip_existing=False,
        generate_lrc=True,
        fetch_albums=True,
    )
    output_idx = cmd.index("--output") + 1
    assert cmd[output_idx] == f"{tmp_path.resolve().as_posix()}/{expected_pattern}"
    assert "--overwrite" in cmd and cmd[cmd.index("--overwrite") + 1] == "force"
    assert "--generate-lrc" in cmd
    assert "--fetch-albums" in cmd
    assert "--simple-tui" in cmd


def test_build_spotdl_command_accepts_all_formats_and_bitrates(tmp_path: Path) -> None:
    for fmt in ALLOWED_FORMATS:
        for br in ALLOWED_BITRATES:
            cmd = build_spotdl_command(
                spotdl_bin="spotdl",
                query="Deftones My Own Summer",
                output_dir=tmp_path,
                audio_format=fmt,
                bitrate=br,
                template_key="flat",
            )
            assert cmd[cmd.index("--format") + 1] == fmt
            assert cmd[cmd.index("--bitrate") + 1] == br


def test_build_spotdl_command_blocks_invalid_inputs_and_flag_injection(tmp_path: Path) -> None:
    # Leading dash (CLI option / action injection) must be rejected
    with pytest.raises(ValidationError):
        build_spotdl_command("spotdl", "--download-ffmpeg", tmp_path)

    with pytest.raises(ValidationError):
        build_spotdl_command("spotdl", "-v", tmp_path)

    # Unsupported format / bitrate / template
    with pytest.raises(ValidationError):
        build_spotdl_command("spotdl", "Korn Blind", tmp_path, audio_format="exe")

    with pytest.raises(ValidationError):
        build_spotdl_command("spotdl", "Korn Blind", tmp_path, bitrate="999k")

    with pytest.raises(ValidationError):
        build_spotdl_command("spotdl", "Korn Blind", tmp_path, template_key="custom_bad")

    # Shell metacharacters remain inert inside a single argv item (never shell=True)
    metachar_query = "Korn Blind; rm -rf / && $(whoami)"
    cmd = build_spotdl_command("spotdl", metachar_query, tmp_path)
    assert cmd[2] == metachar_query
    assert cmd.count(metachar_query) == 1


def test_parse_queries_multiline() -> None:
    raw = """
      https://open.spotify.com/track/123456

      Korn Blind
      https://open.spotify.com/album/abcdef
    """
    parsed = parse_queries_multiline(raw)
    assert parsed == [
        "https://open.spotify.com/track/123456",
        "Korn Blind",
        "https://open.spotify.com/album/abcdef",
    ]

    with pytest.raises(ValidationError):
        parse_queries_multiline("   \n\n  ")


# ======================== PathGuard Security Tests ========================


def test_path_guard_allows_inside_root_and_blocks_traversal(tmp_path: Path) -> None:
    home = tmp_path / "home_user"
    music = home / "Music" / "spotdl"
    music.mkdir(parents=True)

    outside = tmp_path / "outside_secret"
    outside.mkdir()
    secret_file = outside / "secret.mp3"
    secret_file.write_bytes(b"fake")

    guard = PathGuard(allowed_roots=[home], default_output_dir=music)

    # Normal resolution inside root
    assert guard.resolve_allowed(music, must_exist=True, must_be_dir=True) == music.resolve()

    # Path traversal attempt via ..
    with pytest.raises(PathAccessError):
        guard.resolve_allowed(music / ".." / ".." / ".." / "outside_secret")

    # Absolute outside path
    with pytest.raises(PathAccessError):
        guard.resolve_allowed("/etc/passwd")

    # Symlink escape attempt
    escape_link = home / "escape_dir"
    escape_link.symlink_to(outside)
    with pytest.raises(PathAccessError):
        guard.resolve_allowed(escape_link)

    # Non-audio file inside allowed root must be blocked by resolve_audio_file
    txt_file = music / "notes.txt"
    txt_file.write_text("private notes", encoding="utf-8")
    with pytest.raises(PathAccessError):
        guard.resolve_audio_file(txt_file)

    # Valid audio file inside allowed root succeeds
    mp3_file = music / "track.mp3"
    mp3_file.write_bytes(b"ID3test")
    assert guard.resolve_audio_file(mp3_file) == mp3_file.resolve()


def test_path_guard_list_and_mkdir(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "Albums").mkdir(parents=True)
    (home / ".hidden_dir").mkdir()
    guard = PathGuard(allowed_roots=[home], default_output_dir=home / "Music" / "spotdl")

    listing = guard.list_directory(home, show_hidden=False)
    assert listing["current_path"] == str(home.resolve())
    assert listing["parent_path"] is None  # Cannot climb above allowed root
    assert [d["name"] for d in listing["directories"]] == ["Albums"]

    listing_hidden = guard.list_directory(home, show_hidden=True)
    assert {d["name"] for d in listing_hidden["directories"]} == {"Albums", ".hidden_dir"}

    created = guard.create_subdirectory(home, "Metal 90s")
    assert created.is_dir()
    assert created.parent == home.resolve()

    # Reject duplicate or malicious folder names
    with pytest.raises(FileExistsError):
        guard.create_subdirectory(home, "Metal 90s")
    with pytest.raises(ValidationError):
        guard.create_subdirectory(home, "../evil")
    with pytest.raises(ValidationError):
        guard.create_subdirectory(home, "a/b")


def test_path_guard_list_audio_files_recursive_and_lrc_detection(tmp_path: Path) -> None:
    root = tmp_path / "music"
    album_dir = root / "Korn" / "Korn"
    album_dir.mkdir(parents=True)

    track = album_dir / "01 - Blind.mp3"
    track.write_bytes(b"ID3audio")
    lrc = album_dir / "01 - Blind.lrc"
    lrc.write_text("[00:01.00] Are you ready?", encoding="utf-8")
    ignored = album_dir / "cover.jpg"
    ignored.write_bytes(b"jpg")

    guard = PathGuard(allowed_roots=[tmp_path], default_output_dir=root)
    files = guard.list_audio_files(root)

    assert len(files) == 1
    assert files[0]["name"] == "01 - Blind.mp3"
    assert files[0]["relative_path"] == "Korn/Korn/01 - Blind.mp3"
    assert files[0]["extension"] == "mp3"
    assert files[0]["has_lrc"] is True


# ======================== Health Check & Environment ========================


def test_get_augmented_env_prepends_local_bin() -> None:
    env = get_augmented_env({"PATH": "/usr/bin:/bin"})
    local_bin = str((Path.home() / ".local" / "bin").expanduser())
    assert env["PATH"].split(":")[0] == local_bin


def test_health_check_healthy_and_degraded() -> None:
    async def run() -> None:
        # Case 1: Both tools present and healthy
        async def fake_exec(binary: str, *args: str, **kwargs: Any) -> Any:
            proc = AsyncMock()
            proc.returncode = 0
            if "spotdl" in binary:
                proc.communicate = AsyncMock(return_value=(b"4.2.10\n", b""))
            else:
                proc.communicate = AsyncMock(
                    return_value=(b"ffmpeg version 7.1.1 Copyright (c) FFmpeg\n", b"")
                )
            return proc

        with (
            patch("app.manager.find_binary", side_effect=lambda name, env=None: f"/mock/{name}"),
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
        ):
            result = await check_health()

        assert result["status"] == "ok"
        assert result["spotdl"]["healthy"] is True
        assert result["spotdl"]["version"] == "4.2.10"
        assert result["ffmpeg"]["healthy"] is True
        assert result["ffmpeg"]["version"] == "7.1.1"

        # Case 2: spotdl missing, ffmpeg healthy
        with (
            patch(
                "app.manager.find_binary",
                side_effect=lambda name, env=None: None if name == "spotdl" else "/usr/bin/ffmpeg",
            ),
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
        ):
            degraded = await check_health()

        assert degraded["status"] == "degraded"
        assert degraded["spotdl"]["installed"] is False
        assert "pipx install spotdl" in degraded["spotdl"]["install_hint"]
        assert degraded["ffmpeg"]["healthy"] is True

        # Case 3: spotdl binary exists but broken pipx venv (non-zero exit)
        async def broken_spotdl_exec(binary: str, *args: str, **kwargs: Any) -> Any:
            proc = AsyncMock()
            if "spotdl" in binary:
                proc.returncode = 1
                proc.communicate = AsyncMock(
                    return_value=(b"", b"ModuleNotFoundError: No module named 'spotdl'\n")
                )
            else:
                proc.returncode = 0
                proc.communicate = AsyncMock(return_value=(b"ffmpeg version 8.0.1\n", b""))
            return proc

        with (
            patch("app.manager.find_binary", side_effect=lambda name, env=None: f"/mock/{name}"),
            patch("asyncio.create_subprocess_exec", side_effect=broken_spotdl_exec),
        ):
            broken = await check_health()

        assert broken["status"] == "degraded"
        assert broken["spotdl"]["installed"] is True
        assert broken["spotdl"]["healthy"] is False
        assert "pipx reinstall spotdl" in broken["spotdl"]["install_hint"]

    asyncio.run(run())


# ======================== Async Queue, Cancel (SIGTERM), Retry ========================


def test_download_manager_lifecycle_retry_and_cancel(tmp_path: Path) -> None:
    async def run() -> None:
        out_dir = tmp_path / "Music" / "spotdl"
        guard = PathGuard(allowed_roots=[tmp_path], default_output_dir=out_dir)
        storage = Storage(db_path=tmp_path / "studio.db", default_output_dir=out_dir)

        spawned_commands: list[tuple[str, ...]] = []
        created_procs: list[MockProcess] = []
        call_index = 0

        async def mock_subprocess_factory(*cmd: str, **kwargs: Any) -> MockProcess:
            nonlocal call_index
            call_index += 1
            spawned_commands.append(cmd)
            assert "shell" not in kwargs  # create_subprocess_exec never uses shell=True

            if call_index == 1:
                proc = MockProcess(
                    stdout_chunks=[b"\x1b[32mFound 1 song\x1b[0m\n", b"Downloaded Korn - Blind\n"],
                    return_code=0,
                )
            elif call_index == 2:
                proc = MockProcess(
                    stderr_chunks=[b"AudioProviderError: Song not found on provider\n"],
                    return_code=1,
                )
            elif call_index == 3:
                # Retry of call 2 succeeds
                proc = MockProcess(
                    stdout_chunks=[b"Retry downloaded successfully\n"],
                    return_code=0,
                )
            else:
                # Long-running task to test SIGTERM cancellation
                proc = MockProcess(
                    stdout_chunks=[b"Downloading long playlist...\n"],
                    block_until_signal=True,
                )
            created_procs.append(proc)
            return proc

        manager = DownloadManager(
            storage=storage,
            path_guard=guard,
            binary_finder=lambda name, env=None: "/mock/.local/bin/spotdl",
            subprocess_factory=mock_subprocess_factory,
            delay_scale=0.0,
        )
        sub_queue = manager.subscribe()
        await manager.start()

        try:
            # 1) Enqueue two queries in one batch: first succeeds, second fails
            jobs = await manager.enqueue_batch(
                "Korn Blind\nhttps://open.spotify.com/track/failing",
                output_dir=out_dir,
                audio_format="opus",
                bitrate="192k",
                template_key="artist_album",
                skip_existing=True,
                generate_lrc=True,
                fetch_albums=True,
            )
            assert len(jobs) == 2
            await asyncio.wait_for(manager._queue.join(), timeout=5.0)

            job1 = storage.get_job(jobs[0]["id"])
            job2 = storage.get_job(jobs[1]["id"])
            assert job1 is not None and job1["status"] == "completed"
            assert job1["fetch_albums"] is True
            assert "Found 1 song" in job1["logs"]
            assert "\x1b[" not in job1["logs"]  # ANSI codes stripped
            assert job2 is not None and job2["status"] == "error"
            assert "Song not found on provider" in (job2["error_message"] or "")

            # Verify exact arguments built
            assert spawned_commands[0][0] == "/mock/.local/bin/spotdl"
            assert spawned_commands[0][1] == "download"
            assert spawned_commands[0][2] == "Korn Blind"
            assert "--generate-lrc" in spawned_commands[0]
            assert "--fetch-albums" in spawned_commands[0]
            assert OUTPUT_TEMPLATES["artist_album"]["pattern"] in spawned_commands[0][
                spawned_commands[0].index("--output") + 1
            ]

            # 2) Retry failed job -> succeeds on attempt #3 and preserves --fetch-albums
            retried = await manager.retry_job(jobs[1]["id"])
            assert retried["status"] == "queued"
            await asyncio.wait_for(manager._queue.join(), timeout=5.0)
            job2_after = storage.get_job(jobs[1]["id"])
            assert job2_after is not None and job2_after["status"] == "completed"
            assert "--fetch-albums" in spawned_commands[2]

            # 3) Cancel running job via SIGTERM
            cancel_batch = await manager.enqueue_batch(
                "https://open.spotify.com/playlist/long",
                output_dir=out_dir,
            )
            cancel_id = cancel_batch[0]["id"]

            # Wait until subprocess #4 is active
            for _ in range(100):
                if cancel_id in manager._active_processes:
                    break
                await asyncio.sleep(0.01)
            assert cancel_id in manager._active_processes

            await manager.cancel_job(cancel_id)
            await asyncio.wait_for(manager._queue.join(), timeout=5.0)

            assert signal.SIGTERM in created_procs[3].signals_received
            cancelled_job = storage.get_job(cancel_id)
            assert cancelled_job is not None and cancelled_job["status"] == "cancelled"

            # Verify live events arrived on subscriber queue
            received_types = set()
            while not sub_queue.empty():
                received_types.add(sub_queue.get_nowait()["type"])
            assert {"job_update", "log", "files_changed"}.issubset(received_types)
        finally:
            manager.unsubscribe(sub_queue)
            await manager.stop()
            storage.close()

    asyncio.run(run())


# ======================== FastAPI Integration Tests ========================


def test_api_endpoints_fs_audio_preferences_and_ws(tmp_path: Path) -> None:
    home = tmp_path / "home"
    music_dir = home / "Music" / "spotdl"
    music_dir.mkdir(parents=True)
    sample_mp3 = music_dir / "demo.mp3"
    sample_mp3.write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00FAKE_MP3_PAYLOAD")

    async def fast_mock_subprocess(*cmd: str, **kwargs: Any) -> MockProcess:
        return MockProcess(stdout_chunks=[b"Mock spotdl finished\n"], return_code=0)

    app = create_app(
        db_path=tmp_path / "api_test.db",
        allowed_roots=[home],
        default_output_dir=music_dir,
        binary_finder=lambda name, env=None: f"/mock/{name}",
        subprocess_factory=fast_mock_subprocess,
        delay_scale=0.0,
    )

    with TestClient(app) as client:
        # Index page loads
        res = client.get("/")
        assert res.status_code == 200
        assert "SpotDL Studio" in res.text

        # Config and preferences persistence
        cfg = client.get("/api/config")
        assert cfg.status_code == 200
        assert cfg.json()["preferences"]["audio_format"] == "mp3"

        pref_res = client.put(
            "/api/preferences",
            json={
                "audio_format": "flac",
                "bitrate": "256k",
                "template_key": "playlist",
                "fetch_albums": True,
                "safety_profile": "ultra_safe",
                "proxy_url": "http://127.0.0.1:8118",
            },
        )
        assert pref_res.status_code == 200
        assert pref_res.json()["preferences"]["audio_format"] == "flac"
        assert pref_res.json()["preferences"]["fetch_albums"] is True
        assert pref_res.json()["preferences"]["safety_profile"] == "ultra_safe"
        assert pref_res.json()["preferences"]["proxy_url"] == "http://127.0.0.1:8118"

        # Queue pause / resume API
        pause_res = client.post("/api/queue/pause")
        assert pause_res.status_code == 200
        assert pause_res.json()["queue_state"]["paused"] is True

        resume_res = client.post("/api/queue/resume")
        assert resume_res.status_code == 200
        assert resume_res.json()["queue_state"]["paused"] is False

        # Filesystem explorer & mkdir
        fs_res = client.get("/api/fs/list", params={"path": str(home)})
        assert fs_res.status_code == 200
        assert any(d["name"] == "Music" for d in fs_res.json()["directories"])

        mkdir_res = client.post(
            "/api/fs/mkdir", json={"parent_path": str(music_dir), "name": "Rock"}
        )
        assert mkdir_res.status_code == 201
        assert Path(mkdir_res.json()["path"]).is_dir()

        # Forbidden traversal rejected
        assert client.get("/api/fs/list", params={"path": "/etc"}).status_code == 403
        assert client.get("/api/audio/stream", params={"path": "/etc/passwd"}).status_code == 403

        # Audio list & streaming
        audio_list = client.get("/api/audio/list", params={"directory": str(music_dir)})
        assert audio_list.status_code == 200
        assert len(audio_list.json()["files"]) == 1

        stream = client.get("/api/audio/stream", params={"path": str(sample_mp3)})
        assert stream.status_code == 200
        assert stream.headers["content-type"].startswith("audio/mpeg")
        assert stream.content.startswith(b"ID3")

        # Range request support for HTML5 <audio> seeking
        ranged = client.get(
            "/api/audio/stream",
            params={"path": str(sample_mp3)},
            headers={"Range": "bytes=0-3"},
        )
        assert ranged.status_code == 206
        assert ranged.content == b"ID3\x03"

        # Static assets served cleanly
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200

        # Enqueue multiline download and verify snapshot over WebSocket
        enqueue = client.post(
            "/api/downloads",
            json={
                "queries": "Korn Blind\nDeftones Change",
                "output_dir": str(music_dir),
                "audio_format": "mp3",
                "bitrate": "320k",
                "template_key": "flat",
                "skip_existing": True,
                "generate_lrc": False,
                "fetch_albums": True,
            },
        )
        assert enqueue.status_code == 201
        assert len(enqueue.json()["jobs"]) == 2
        assert enqueue.json()["jobs"][0]["fetch_albums"] is True
        assert "--fetch-albums" in enqueue.json()["jobs"][0]["command_preview"]

        with client.websocket_connect("/ws/logs") as ws:
            snapshot = ws.receive_json()
            assert snapshot["type"] == "snapshot"
            assert len(snapshot["jobs"]) == 2


def test_strip_ansi_helper() -> None:
    assert strip_ansi("\x1b[1;32mDownloaded\x1b[0m song") == "Downloaded song"


def test_storage_migrates_legacy_db_missing_fetch_albums(tmp_path: Path) -> None:
    import sqlite3

    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE downloads (
            id TEXT PRIMARY KEY,
            query TEXT NOT NULL,
            audio_format TEXT NOT NULL,
            bitrate TEXT NOT NULL,
            template_key TEXT NOT NULL,
            output_template TEXT NOT NULL,
            output_dir TEXT NOT NULL,
            skip_existing INTEGER NOT NULL DEFAULT 1,
            generate_lrc INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            command_preview TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            return_code INTEGER,
            error_message TEXT,
            logs TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.execute(
        """
        INSERT INTO downloads (
            id, query, audio_format, bitrate, template_key, output_template,
            output_dir, status, created_at
        ) VALUES ('legacy1', 'Korn Blind', 'mp3', '320k', 'flat', '{title}.{output-ext}', '/tmp', 'completed', '2026-01-01T00:00:00Z')
        """
    )
    conn.commit()
    conn.close()

    storage = Storage(db_path=db_file, default_output_dir=tmp_path)
    try:
        migrated = storage.get_job("legacy1")
        assert migrated is not None
        assert migrated["fetch_albums"] is False
        assert migrated["safety_profile"] == "safe"
        assert migrated["proxy_url"] == ""
    finally:
        storage.close()


def test_rate_limit_auto_cooldown_and_bot_check_autopause(tmp_path: Path) -> None:
    async def run() -> None:
        out_dir = tmp_path / "Music" / "spotdl"
        guard = PathGuard(allowed_roots=[tmp_path], default_output_dir=out_dir)
        storage = Storage(db_path=tmp_path / "protection.db", default_output_dir=out_dir)

        attempt = 0

        async def mock_factory(*cmd: str, **kwargs: Any) -> MockProcess:
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                # Simulate HTTP 429 with Retry-After -> triggers automatic cooldown & retry
                return MockProcess(
                    stderr_chunks=[b"HTTP Error 429: Too Many Requests. Retry will occur after: 60 s\n"],
                    return_code=1,
                )
            if attempt == 2:
                # Automatic retry succeeds
                return MockProcess(stdout_chunks=[b"Downloaded after cooldown\n"], return_code=0)
            if attempt == 3:
                # Simulate anti-bot verification challenge -> must pause queue immediately
                return MockProcess(
                    stderr_chunks=[b"ERROR: Sign in to confirm you're not a bot\n"],
                    return_code=1,
                )
            return MockProcess(stdout_chunks=[b"Should run only after manual resume\n"], return_code=0)

        manager = DownloadManager(
            storage=storage,
            path_guard=guard,
            binary_finder=lambda name, env=None: "/mock/spotdl",
            subprocess_factory=mock_factory,
            delay_scale=0.0005,  # Fast deterministic cooldowns for tests
            rate_limit_backoff_base=10.0,
        )
        sub_q = manager.subscribe()
        await manager.start()

        try:
            # 1) 429 rate-limit triggers cooldown and automatic retry
            jobs = await manager.enqueue_batch("Korn Blind", output_dir=out_dir)
            await asyncio.wait_for(manager._queue.join(), timeout=5.0)

            job = storage.get_job(jobs[0]["id"])
            assert job is not None and job["status"] == "completed"
            assert attempt == 2

            # Verify cooldown queue_state event was broadcast
            saw_cooldown = False
            while not sub_q.empty():
                ev = sub_q.get_nowait()
                if ev.get("type") == "queue_state" and ev["queue_state"].get("cooldown_until"):
                    saw_cooldown = True
            assert saw_cooldown is True

            # 2) Anti-bot detection pauses queue immediately before running second queued task
            pair = await manager.enqueue_batch("Song Bot\nSong After Bot", output_dir=out_dir)
            for _ in range(100):
                if manager.get_queue_state()["paused"]:
                    break
                await asyncio.sleep(0.01)

            assert manager.get_queue_state()["paused"] is True
            assert attempt == 3  # Second song must NOT have started while paused
            first_after = storage.get_job(pair[0]["id"])
            second_while_paused = storage.get_job(pair[1]["id"])
            assert first_after is not None and first_after["status"] == "error"
            assert second_while_paused is not None and second_while_paused["status"] == "queued"

            # Manual resume lets the remaining queued item finish
            manager.resume_queue()
            await asyncio.wait_for(manager._queue.join(), timeout=5.0)
            second_after = storage.get_job(pair[1]["id"])
            assert second_after is not None and second_after["status"] == "completed"
            assert attempt == 4
        finally:
            manager.unsubscribe(sub_q)
            await manager.stop()
            storage.close()

    asyncio.run(run())


# ======================== Album Catalog (Playlist / CSV / .spotdl) ========================


def test_playlist_and_album_id_extractors() -> None:
    assert (
        extract_spotify_playlist_id(
            "https://open.spotify.com/playlist/37i9dQZF1DX00000000000?si=example1234567890"
        )
        == "37i9dQZF1DX00000000000"
    )
    assert (
        extract_spotify_playlist_id("https://open.spotify.com/intl-es/playlist/37i9dQZF1DX00000000000")
        == "37i9dQZF1DX00000000000"
    )
    assert extract_spotify_playlist_id("spotify:playlist:37i9dQZF1DX00000000000") == "37i9dQZF1DX00000000000"
    with pytest.raises(ValidationError):
        extract_spotify_playlist_id("https://example.com/not-a-playlist")

    assert extract_spotify_album_id("spotify:album:4tA5KsFziTKOuDVAUivcjM") == "4tA5KsFziTKOuDVAUivcjM"
    assert (
        extract_spotify_album_id("https://open.spotify.com/album/4tA5KsFziTKOuDVAUivcjM?si=abc")
        == "4tA5KsFziTKOuDVAUivcjM"
    )
    assert extract_spotify_album_id("invalid") is None


def test_parse_albums_from_csv_and_spotdl_json() -> None:
    csv_sample = "\ufeffTrack Name,Album Name,Album Artist Name(s),Album URI,Album Release Date\n"
    csv_sample += "Blind,Korn,Korn,spotify:album:7D3AgxT7h65o2A25hA5a5A,1994-10-11\n"
    csv_sample += "Ball Tongue,Korn,Korn,spotify:album:7D3AgxT7h65o2A25hA5a5A,1994-10-11\n"
    csv_sample += "Forever,Hot In The Shade,KISS,spotify:album:4tA5KsFziTKOuDVAUivcjM,1989-10-17\n"

    parsed = parse_albums_from_csv(csv_sample, source_name="sample.csv")
    assert parsed["total_tracks"] == 3
    assert len(parsed["albums"]) == 2
    by_id = {a["album_id"]: a for a in parsed["albums"]}
    assert by_id["7D3AgxT7h65o2A25hA5a5A"]["playlist_hits"] == 2
    assert by_id["7D3AgxT7h65o2A25hA5a5A"]["year"] == "1994"
    assert by_id["4tA5KsFziTKOuDVAUivcjM"]["album_artist"] == "KISS"

    with pytest.raises(ValidationError):
        parse_albums_from_csv("Track Name,Artist\nBlind,Korn\n")

    spotdl_json = """
    [
      {"album_id": "7D3AgxT7h65o2A25hA5a5A", "album_name": "Korn", "album_artist": "Korn", "year": 1994, "album_type": "album", "tracks_count": 12, "list_name": "Rock Classics"},
      {"album_id": "7D3AgxT7h65o2A25hA5a5A", "album_name": "Korn", "album_artist": "Korn", "year": 1994, "album_type": "album", "tracks_count": 12, "list_name": "Rock Classics"}
    ]
    """
    parsed_json = parse_albums_from_spotdl_json(spotdl_json)
    assert parsed_json["source_name"] == "Rock Classics"
    assert parsed_json["total_tracks"] == 2
    assert len(parsed_json["albums"]) == 1
    assert parsed_json["albums"][0]["playlist_hits"] == 2
    assert parsed_json["albums"][0]["tracks_count"] == 12


def test_catalog_api_import_filters_batch_enqueue_and_status_sync(tmp_path: Path) -> None:
    import json

    home = tmp_path / "home"
    music_dir = home / "Music" / "spotdl"
    music_dir.mkdir(parents=True)

    # Create a fake executable spotdl script with a valid python shebang for playlist import test
    fake_spotdl = tmp_path / "spotdl"
    fake_spotdl.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    fake_spotdl.chmod(0o755)

    spawned_cmds: list[tuple[str, ...]] = []

    async def mock_subprocess(*cmd: str, **kwargs: Any) -> Any:
        spawned_cmds.append(cmd)
        # Playlist extractor subprocess uses -c PLAYLIST_EXTRACTOR_SCRIPT <playlist_id>
        if len(cmd) >= 4 and cmd[1] == "-c":
            payload = {
                "source_name": "Rock Classics",
                "total_tracks": 5,
                "albums": [
                    {
                        "album_id": "1111111111111111111111",
                        "album_url": "https://open.spotify.com/album/1111111111111111111111",
                        "album_name": "Toxicity",
                        "album_artist": "System Of A Down",
                        "year": "2001",
                        "album_type": "unknown",
                        "tracks_count": 0,
                        "playlist_hits": 3,
                        "source_name": "Rock Classics",
                    },
                    {
                        "album_id": "2222222222222222222222",
                        "album_url": "https://open.spotify.com/album/2222222222222222222222",
                        "album_name": "Mega Hits Comp",
                        "album_artist": "Various Artists",
                        "year": "2020",
                        "album_type": "unknown",
                        "tracks_count": 0,
                        "playlist_hits": 2,
                        "source_name": "Rock Classics",
                    },
                ],
            }
            proc = AsyncMock()
            proc.returncode = 0
            proc.communicate = AsyncMock(return_value=(json.dumps(payload).encode("utf-8"), b""))
            return proc
        return MockProcess(stdout_chunks=[b"Downloaded album OK\n"], return_code=0)

    app = create_app(
        db_path=tmp_path / "catalog.db",
        allowed_roots=[home],
        default_output_dir=music_dir,
        binary_finder=lambda name, env=None: str(fake_spotdl),
        subprocess_factory=mock_subprocess,
        delay_scale=0.0,
    )

    with TestClient(app) as client:
        # 1) Import via mocked playlist URL
        imp = client.post(
            "/api/catalog/import/playlist",
            json={"playlist_url": "https://open.spotify.com/playlist/37i9dQZF1DX00000000000"},
        )
        assert imp.status_code == 200
        assert imp.json()["extracted_albums"] == 2
        assert imp.json()["stats"]["with_3plus_hits"] == 1
        assert imp.json()["stats"]["various_artists"] == 1

        # 2) Filter excluding Various Artists and min_hits=3
        cat = client.get("/api/catalog", params={"min_hits": 3, "exclude_various": "true"})
        assert cat.status_code == 200
        assert len(cat.json()["items"]) == 1
        assert cat.json()["items"][0]["album_name"] == "Toxicity"

        # 3) Skip Various Artists album manually
        skip = client.patch(
            "/api/catalog/2222222222222222222222",
            json={"status": "skipped"},
        )
        assert skip.status_code == 200
        assert skip.json()["album"]["status"] == "skipped"

        # 4) Enqueue next batch (1 album) -> must NOT pass --fetch-albums and must sync status -> completed
        batch = client.post(
            "/api/catalog/enqueue-batch",
            json={
                "batch_size": 5,
                "min_hits": 1,
                "exclude_various": True,
                "output_dir": str(music_dir),
                "audio_format": "mp3",
                "bitrate": "320k",
                "template_key": "artist_album",
                "safety_profile": "ultra_safe",
            },
        )
        assert batch.status_code == 201
        assert batch.json()["enqueued"] == 1
        assert "--fetch-albums" not in batch.json()["jobs"][0]["command_preview"]

        # Wait briefly for worker inside TestClient loop to complete mocked album job
        import time

        for _ in range(50):
            refreshed = client.get("/api/catalog", params={"status": "completed"}).json()
            if len(refreshed["items"]) == 1:
                break
            time.sleep(0.02)

        completed_items = client.get("/api/catalog", params={"status": "completed"}).json()["items"]
        assert len(completed_items) == 1
        assert completed_items[0]["album_id"] == "1111111111111111111111"

        # 5) Re-importing same playlist preserves completed and skipped statuses
        reimp = client.post(
            "/api/catalog/import/playlist",
            json={"playlist_url": "https://open.spotify.com/playlist/37i9dQZF1DX00000000000"},
        )
        assert reimp.status_code == 200
        assert reimp.json()["stats"]["completed"] == 1
        assert reimp.json()["stats"]["skipped"] == 1

        # 6) Clear catalog
        cleared = client.delete("/api/catalog")
        assert cleared.status_code == 200
        assert cleared.json()["deleted"] == 2


def test_external_mount_disconnect_autopause_and_resume(tmp_path: Path) -> None:
    # Real path check: non-external path is always allowed; non-existent mount under /mnt is rejected
    ok_internal, _ = check_external_mount(tmp_path)
    assert ok_internal is True
    ok_unmounted, msg_unmounted = check_external_mount(Path("/mnt/definitely_not_mounted_xyz_123"))
    assert ok_unmounted is False
    assert msg_unmounted is not None

    async def run() -> None:
        out_dir = tmp_path / "USB_MUSIC"
        guard = PathGuard(allowed_roots=[tmp_path], default_output_dir=out_dir)
        storage = Storage(db_path=tmp_path / "usb.db", default_output_dir=out_dir)

        mounted = {"ok": False}
        calls = 0

        def fake_mount_checker(target: Path) -> tuple[bool, str | None]:
            if mounted["ok"]:
                return True, None
            return False, "Disco externo desconectado en prueba."

        async def mock_factory(*cmd: str, **kwargs: Any) -> MockProcess:
            nonlocal calls
            calls += 1
            if calls == 1:
                # Simulate USB unplugging mid-download with I/O error
                mounted["ok"] = False
                return MockProcess(
                    stderr_chunks=[b"OSError: [Errno 5] Input/output error\n"],
                    return_code=1,
                )
            return MockProcess(stdout_chunks=[b"Downloaded cleanly after reconnect\n"], return_code=0)

        manager = DownloadManager(
            storage=storage,
            path_guard=guard,
            binary_finder=lambda name, env=None: "/mock/spotdl",
            subprocess_factory=mock_factory,
            mount_checker=fake_mount_checker,
            delay_scale=0.0,
        )
        await manager.start()

        try:
            # 1) Enqueue while USB is disconnected -> must auto-pause BEFORE running spotdl
            jobs = await manager.enqueue_batch("https://open.spotify.com/album/1111111111111111111111", output_dir=out_dir)
            for _ in range(100):
                if manager.get_queue_state()["paused"]:
                    break
                await asyncio.sleep(0.01)

            assert manager.get_queue_state()["paused"] is True
            assert calls == 0  # Must NOT have spawned spotdl while unmounted
            assert not out_dir.exists()  # Must NOT have created fake directory on root FS

            # 2) Reconnect USB & resume -> call #1 triggers mid-download I/O disconnect -> re-queues & pauses again
            mounted["ok"] = True
            manager.resume_queue()
            for _ in range(100):
                if calls == 1 and manager.get_queue_state()["paused"]:
                    break
                await asyncio.sleep(0.01)

            assert calls == 1
            assert manager.get_queue_state()["paused"] is True
            mid_job = storage.get_job(jobs[0]["id"])
            assert mid_job is not None and mid_job["status"] == "queued"

            # 3) Reconnect USB again & resume -> finishes cleanly!
            mounted["ok"] = True
            manager.resume_queue()
            await asyncio.wait_for(manager._queue.join(), timeout=5.0)
            final_job = storage.get_job(jobs[0]["id"])
            assert final_job is not None and final_job["status"] == "completed"
            assert calls == 2
        finally:
            await manager.stop()
            storage.close()

    asyncio.run(run())


def test_unattended_auto_catalog_downloads_all_with_cycle_cooldown(tmp_path: Path) -> None:
    async def run() -> None:
        out_dir = tmp_path / "Music" / "spotdl"
        guard = PathGuard(allowed_roots=[tmp_path], default_output_dir=out_dir)
        storage = Storage(db_path=tmp_path / "auto_cat.db", default_output_dir=out_dir)

        storage.upsert_catalog_albums(
            [
                {
                    "album_id": f"aaaaaaaaaaaaaaaaaaaa0{i}",
                    "album_url": f"https://open.spotify.com/album/aaaaaaaaaaaaaaaaaaaa0{i}",
                    "album_name": f"Album {i}",
                    "album_artist": "Iron Maiden",
                    "year": "1982",
                    "playlist_hits": 4 - i,
                }
                for i in range(1, 4)
            ]
        )

        downloaded_queries: list[str] = []

        async def mock_factory(*cmd: str, **kwargs: Any) -> MockProcess:
            downloaded_queries.append(cmd[2])
            return MockProcess(stdout_chunks=[b"Album done\n"], return_code=0)

        manager = DownloadManager(
            storage=storage,
            path_guard=guard,
            binary_finder=lambda name, env=None: "/mock/spotdl",
            subprocess_factory=mock_factory,
            delay_scale=0.0001,  # Trigger real cycle cooldown quickly in tests
        )
        sub_q = manager.subscribe()
        await manager.start()

        try:
            await manager.start_auto_catalog(
                cycle_size=2,
                cycle_rest_minutes=5,
                min_hits=1,
                output_dir=out_dir,
                safety_profile="ultra_safe",
            )
            # Wait until auto_catalog finishes all 3 albums and turns itself off
            for _ in range(200):
                if not manager.get_queue_state()["auto_catalog"]["enabled"]:
                    break
                await asyncio.sleep(0.02)

            assert manager.get_queue_state()["auto_catalog"]["enabled"] is False
            assert len(downloaded_queries) == 3
            assert storage.get_catalog_stats()["completed"] == 3
            assert storage.get_catalog_stats()["pending"] == 0

            saw_cycle_rest = False
            while not sub_q.empty():
                ev = sub_q.get_nowait()
                if ev.get("type") == "queue_state":
                    reason = ev["queue_state"].get("cooldown_reason") or ""
                    if "Descanso largo automático" in reason:
                        saw_cycle_rest = True
            assert saw_cycle_rest is True
        finally:
            manager.unsubscribe(sub_q)
            await manager.stop()
            storage.close()

    asyncio.run(run())


