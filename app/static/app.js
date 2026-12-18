/* SpotDL Studio — Vanilla JS Frontend Controller */

(() => {
  "use strict";

  const STATUS_LABELS = {
    pending: "Pendiente",
    queued: "En cola",
    downloading: "Descargando",
    completed: "Completado",
    error: "Error",
    cancelled: "Cancelado",
    skipped: "Omitido",
  };

  const TEMPLATE_LABELS = {
    flat: "Misma carpeta",
    artist_album: "Artista / Álbum",
    playlist: "Por Playlist",
  };

  const PROFILE_LABELS = {
    safe: "Seguro",
    ultra_safe: "Ultra cauteloso",
    normal: "Normal",
  };

  const state = {
    config: null,
    jobs: [],
    logs: [],
    queueState: {
      paused: false,
      pause_reason: null,
      cooldown_until: null,
      cooldown_reason: null,
      consecutive_rate_limits: 0,
      auto_catalog: {
        enabled: false,
        cycle_size: 15,
        cycle_rest_minutes: 10,
        completed_in_cycle: 0,
        total_completed_session: 0,
      },
    },
    countdownTimer: null,
    logFilterJobId: null,
    audioFiles: [],
    currentTrackPath: null,
    catalogItems: [],
    catalogTotalFiltered: 0,
    catalogOffset: 0,
    catalogLimit: 50,
    catalogSearchTimer: null,
    fsCurrentPath: null,
    fsParentPath: null,
    ws: null,
    wsReconnectTimer: null,
    sse: null,
  };

  // DOM References
  const els = {
    announcer: document.getElementById("sr-announcer"),
    pillSpotdl: document.getElementById("pill-spotdl"),
    pillFfmpeg: document.getElementById("pill-ffmpeg"),
    pillWs: document.getElementById("pill-ws"),
    btnRefreshHealth: document.getElementById("btn-refresh-health"),
    healthAlert: document.getElementById("health-alert"),
    healthAlertDetails: document.getElementById("health-alert-details"),

    form: document.getElementById("download-form"),
    queriesInput: document.getElementById("queries-input"),
    queryCountBadge: document.getElementById("query-count-badge"),
    outputDirInput: document.getElementById("output-dir-input"),
    btnBrowseDir: document.getElementById("btn-browse-dir"),
    formatSelect: document.getElementById("format-select"),
    bitrateSelect: document.getElementById("bitrate-select"),
    losslessNote: document.getElementById("lossless-note"),
    templateSelect: document.getElementById("template-select"),
    templatePreview: document.getElementById("template-preview"),
    skipExistingCheckbox: document.getElementById("skip-existing-checkbox"),
    generateLrcCheckbox: document.getElementById("generate-lrc-checkbox"),
    fetchAlbumsCheckbox: document.getElementById("fetch-albums-checkbox"),
    fetchAlbumsHint: document.getElementById("fetch-albums-hint"),
    playlistAlbumWarning: document.getElementById("playlist-album-warning"),
    safetyProfileSelect: document.getElementById("safety-profile-select"),
    safetyProfileDesc: document.getElementById("safety-profile-desc"),
    proxyUrlInput: document.getElementById("proxy-url-input"),
    formError: document.getElementById("form-error"),
    btnEnqueue: document.getElementById("btn-enqueue"),
    btnClearInput: document.getElementById("btn-clear-input"),

    queueList: document.getElementById("queue-list"),
    counterActive: document.getElementById("counter-active"),
    counterQueued: document.getElementById("counter-queued"),
    btnTogglePause: document.getElementById("btn-toggle-pause"),
    queueBanner: document.getElementById("queue-protection-banner"),
    queueBannerTitle: document.getElementById("queue-banner-title"),
    queueBannerText: document.getElementById("queue-banner-text"),
    queueCountdown: document.getElementById("queue-countdown"),
    btnBannerResume: document.getElementById("btn-banner-resume"),

    consoleOutput: document.getElementById("console-output"),
    consoleFilterBadge: document.getElementById("console-filter-badge"),
    btnResetLogFilter: document.getElementById("btn-reset-log-filter"),
    autoscrollCheckbox: document.getElementById("autoscroll-checkbox"),
    btnClearConsole: document.getElementById("btn-clear-console"),

    playerDirLabel: document.getElementById("player-dir-label"),
    audioCountBadge: document.getElementById("audio-count-badge"),
    btnRefreshAudio: document.getElementById("btn-refresh-audio"),
    nowPlayingTitle: document.getElementById("now-playing-title"),
    audioPlayer: document.getElementById("audio-player"),
    btnPrevTrack: document.getElementById("btn-prev-track"),
    btnNextTrack: document.getElementById("btn-next-track"),
    audioFileList: document.getElementById("audio-file-list"),

    historyFilter: document.getElementById("history-filter"),
    btnClearHistory: document.getElementById("btn-clear-history"),
    historyTbody: document.getElementById("history-tbody"),

    catStatTotal: document.getElementById("cat-stat-total"),
    catStatPending: document.getElementById("cat-stat-pending"),
    catStatCompleted: document.getElementById("cat-stat-completed"),
    catStatPriority: document.getElementById("cat-stat-priority"),
    catalogProgress: document.getElementById("catalog-progress"),
    catalogProgressLabel: document.getElementById("catalog-progress-label"),
    catalogImportForm: document.getElementById("catalog-import-form"),
    catalogPlaylistInput: document.getElementById("catalog-playlist-input"),
    btnImportPlaylist: document.getElementById("btn-import-playlist"),
    btnImportFile: document.getElementById("btn-import-file"),
    catalogFileInput: document.getElementById("catalog-file-input"),
    catalogFeedback: document.getElementById("catalog-feedback"),
    catalogError: document.getElementById("catalog-error"),
    catFilterStatus: document.getElementById("cat-filter-status"),
    catFilterMinHits: document.getElementById("cat-filter-min-hits"),
    catSortBy: document.getElementById("cat-sort-by"),
    catExcludeVarious: document.getElementById("cat-exclude-various"),
    catSearchInput: document.getElementById("cat-search-input"),
    catBatchSize: document.getElementById("cat-batch-size"),
    btnEnqueueBatch: document.getElementById("btn-enqueue-batch"),
    btnClearCatalog: document.getElementById("btn-clear-catalog"),
    catalogAutoBar: document.getElementById("catalog-auto-bar"),
    catalogAutoStatus: document.getElementById("catalog-auto-status"),
    catCycleRest: document.getElementById("cat-cycle-rest"),
    btnAutoStart: document.getElementById("btn-auto-start"),
    btnAutoStop: document.getElementById("btn-auto-stop"),
    catalogTbody: document.getElementById("catalog-tbody"),
    catalogPagination: document.getElementById("catalog-pagination"),
    catalogPageInfo: document.getElementById("catalog-page-info"),
    btnCatPrev: document.getElementById("btn-cat-prev"),
    btnCatNext: document.getElementById("btn-cat-next"),

    fsModal: document.getElementById("fs-modal"),
    fsCloseBtn: document.getElementById("fs-close-btn"),
    fsQuickList: document.getElementById("fs-quick-list"),
    fsUpBtn: document.getElementById("fs-up-btn"),
    fsCurrentPath: document.getElementById("fs-current-path"),
    fsShowHidden: document.getElementById("fs-show-hidden"),
    fsMkdirForm: document.getElementById("fs-mkdir-form"),
    fsNewFolderInput: document.getElementById("fs-new-folder-input"),
    fsError: document.getElementById("fs-error"),
    fsDirList: document.getElementById("fs-dir-list"),
    fsCancelBtn: document.getElementById("fs-cancel-btn"),
    fsSelectBtn: document.getElementById("fs-select-btn"),
  };

  function announce(message) {
    if (!els.announcer) return;
    els.announcer.textContent = "";
    window.requestAnimationFrame(() => {
      els.announcer.textContent = message;
    });
  }

  async function apiJson(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await resp.text();
    let data = {};
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { detail: text };
      }
    }
    if (!resp.ok) {
      const msg = data.detail || `Error HTTP ${resp.status}`;
      throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    }
    return data;
  }

  function formatTime(isoString) {
    if (!isoString) return "--:--:--";
    const d = new Date(isoString);
    if (Number.isNaN(d.getTime())) return "--:--:--";
    return d.toLocaleTimeString("es-ES", { hour12: false });
  }

  function formatDateTime(isoString) {
    if (!isoString) return "—";
    const d = new Date(isoString);
    if (Number.isNaN(d.getTime())) return "—";
    return d.toLocaleString("es-ES", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }

  function formatFileSize(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function setPillState(pillEl, stateClass, labelText) {
    pillEl.className = `status-pill ${stateClass}`;
    const label = pillEl.querySelector(".status-label");
    if (label) label.textContent = labelText;
  }

  /* ======================== Health Check ======================== */

  async function refreshHealth() {
    setPillState(els.pillSpotdl, "status-loading", "spotdl: verificando…");
    setPillState(els.pillFfmpeg, "status-loading", "ffmpeg: verificando…");

    try {
      const data = await apiJson("/api/health");
      renderToolPill(els.pillSpotdl, data.spotdl);
      renderToolPill(els.pillFfmpeg, data.ffmpeg);
      renderHealthAlert(data);
    } catch (err) {
      setPillState(els.pillSpotdl, "status-error", "spotdl: error");
      setPillState(els.pillFfmpeg, "status-error", "ffmpeg: error");
      els.healthAlert.hidden = false;
      els.healthAlertDetails.textContent = `No se pudo consultar /api/health: ${err.message}`;
    }
  }

  function renderToolPill(pillEl, tool) {
    if (!tool) return;
    if (tool.healthy) {
      setPillState(pillEl, "status-ok", `${tool.name} ${tool.version || "OK"}`);
    } else if (tool.installed) {
      setPillState(pillEl, "status-error", `${tool.name}: error`);
    } else {
      setPillState(pillEl, "status-error", `${tool.name}: no instalado`);
    }
  }

  function renderHealthAlert(health) {
    const problems = [health.spotdl, health.ffmpeg].filter((t) => t && !t.healthy);
    els.healthAlertDetails.textContent = "";

    if (problems.length === 0) {
      els.healthAlert.hidden = true;
      return;
    }

    for (const tool of problems) {
      const item = document.createElement("div");
      item.className = "alert-item";

      const desc = document.createElement("div");
      const strong = document.createElement("strong");
      strong.textContent = `${tool.name}: `;
      desc.appendChild(strong);
      desc.appendChild(document.createTextNode(tool.error || "No disponible en el sistema."));
      item.appendChild(desc);

      if (tool.install_hint) {
        const hintLabel = document.createElement("div");
        hintLabel.textContent = tool.installed
          ? "Comando sugerido para reparar:"
          : "Comando sugerido para instalar:";
        item.appendChild(hintLabel);

        const code = document.createElement("code");
        code.className = "alert-cmd";
        code.textContent = tool.install_hint;
        item.appendChild(code);
      }

      els.healthAlertDetails.appendChild(item);
    }

    els.healthAlert.hidden = false;
  }

  /* ======================== Config & Form ======================== */

  async function loadConfig() {
    const data = await apiJson("/api/config");
    state.config = data;

    // Populate templates select cleanly from backend definitions
    els.templateSelect.textContent = "";
    for (const tpl of data.templates) {
      const opt = document.createElement("option");
      opt.value = tpl.key;
      opt.textContent = `${tpl.label} — ${tpl.pattern}`;
      els.templateSelect.appendChild(opt);
    }

    if (Array.isArray(data.safety_profiles) && data.safety_profiles.length > 0) {
      els.safetyProfileSelect.textContent = "";
      for (const prof of data.safety_profiles) {
        const opt = document.createElement("option");
        opt.value = prof.key;
        opt.textContent = prof.label;
        els.safetyProfileSelect.appendChild(opt);
      }
    }

    const prefs = data.preferences || {};
    els.outputDirInput.value = prefs.output_dir || data.default_output_dir || "";
    els.formatSelect.value = prefs.audio_format || "mp3";
    els.bitrateSelect.value = prefs.bitrate || "320k";
    els.templateSelect.value = prefs.template_key || "flat";
    els.skipExistingCheckbox.checked = prefs.skip_existing !== false;
    els.generateLrcCheckbox.checked = Boolean(prefs.generate_lrc);
    els.fetchAlbumsCheckbox.checked = Boolean(prefs.fetch_albums);
    els.safetyProfileSelect.value = prefs.safety_profile || "safe";
    els.proxyUrlInput.value = prefs.proxy_url || "";

    if (data.queue_state) {
      applyQueueState(data.queue_state);
    }

    updateQueryCounter();
    updateFormatUi();
    updateFetchAlbumsUi();
    updateSafetyProfileUi();
    updateTemplatePreview();
  }

  function updateFetchAlbumsUi() {
    const enabled = els.fetchAlbumsCheckbox.checked;
    els.fetchAlbumsHint.hidden = !enabled;
    const hasPlaylistUrl = /open\.spotify\.com\/playlist\//i.test(els.queriesInput.value);
    els.playlistAlbumWarning.hidden = !(enabled && hasPlaylistUrl);
  }

  function updateSafetyProfileUi() {
    const key = els.safetyProfileSelect.value;
    const prof = state.config?.safety_profiles?.find((p) => p.key === key);
    els.safetyProfileDesc.textContent = prof ? prof.description : "";
  }

  function updateQueryCounter() {
    const lines = els.queriesInput.value
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
    const n = lines.length;
    els.queryCountBadge.textContent = n === 1 ? "1 elemento" : `${n} elementos`;
    updateFetchAlbumsUi();
  }

  function updateFormatUi() {
    const fmt = els.formatSelect.value;
    const isLossless = fmt === "flac" || fmt === "wav";
    els.losslessNote.hidden = !isLossless;
  }

  function updateTemplatePreview() {
    const dir = (els.outputDirInput.value.trim() || "~/Music/spotdl").replace(/\/+$/, "");
    const key = els.templateSelect.value;
    const tpl = state.config?.templates?.find((t) => t.key === key);
    const pattern = tpl ? tpl.pattern : "{title}.{output-ext}";
    els.templatePreview.textContent = `Salida: ${dir}/${pattern}`;
  }

  async function savePreferencesQuietly() {
    const outputDir = els.outputDirInput.value.trim();
    if (!outputDir) return;
    try {
      await apiJson("/api/preferences", {
        method: "PUT",
        body: JSON.stringify({
          output_dir: outputDir,
          audio_format: els.formatSelect.value,
          bitrate: els.bitrateSelect.value,
          template_key: els.templateSelect.value,
          skip_existing: els.skipExistingCheckbox.checked,
          generate_lrc: els.generateLrcCheckbox.checked,
          fetch_albums: els.fetchAlbumsCheckbox.checked,
          safety_profile: els.safetyProfileSelect.value,
          proxy_url: els.proxyUrlInput.value.trim(),
        }),
      });
    } catch {
      // Ignore transient validation while user is mid-typing a path
    }
  }

  function showFormError(message) {
    if (!message) {
      els.formError.hidden = true;
      els.formError.textContent = "";
      return;
    }
    els.formError.textContent = message;
    els.formError.hidden = false;
  }

  async function handleFormSubmit(event) {
    event.preventDefault();
    showFormError("");

    const queries = els.queriesInput.value.trim();
    const outputDir = els.outputDirInput.value.trim();

    if (!queries) {
      showFormError("Ingresa al menos un enlace de Spotify o una búsqueda de texto.");
      els.queriesInput.focus();
      return;
    }
    if (!outputDir) {
      showFormError("Selecciona o escribe una carpeta de destino válida.");
      els.outputDirInput.focus();
      return;
    }

    els.btnEnqueue.disabled = true;
    try {
      const result = await apiJson("/api/downloads", {
        method: "POST",
        body: JSON.stringify({
          queries,
          output_dir: outputDir,
          audio_format: els.formatSelect.value,
          bitrate: els.bitrateSelect.value,
          template_key: els.templateSelect.value,
          skip_existing: els.skipExistingCheckbox.checked,
          generate_lrc: els.generateLrcCheckbox.checked,
          fetch_albums: els.fetchAlbumsCheckbox.checked,
          safety_profile: els.safetyProfileSelect.value,
          proxy_url: els.proxyUrlInput.value.trim(),
        }),
      });

      const created = result.jobs || [];
      for (const job of created) {
        upsertJob(job);
      }
      renderQueue();
      renderHistory();

      els.queriesInput.value = "";
      updateQueryCounter();
      announce(
        created.length === 1
          ? "1 descarga agregada a la cola."
          : `${created.length} descargas agregadas a la cola.`
      );
    } catch (err) {
      showFormError(err.message);
    } finally {
      els.btnEnqueue.disabled = false;
    }
  }

  /* ======================== Queue & History ======================== */

  function upsertJob(job) {
    if (!job || !job.id) return;
    const idx = state.jobs.findIndex((j) => j.id === job.id);
    if (idx === -1) {
      state.jobs.unshift(job);
    } else {
      state.jobs[idx] = job;
    }
    state.jobs.sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
  }

  function createStatusChip(status) {
    const span = document.createElement("span");
    span.className = `status-chip status-${status}`;
    span.textContent = STATUS_LABELS[status] || status;
    return span;
  }

  async function cancelJob(jobId) {
    try {
      const data = await apiJson(`/api/downloads/${encodeURIComponent(jobId)}/cancel`, {
        method: "POST",
      });
      if (data.job) upsertJob(data.job);
      renderQueue();
      renderHistory();
      announce("Solicitud de cancelación enviada.");
    } catch (err) {
      showFormError(err.message);
    }
  }

  async function retryJob(jobId) {
    try {
      const data = await apiJson(`/api/downloads/${encodeURIComponent(jobId)}/retry`, {
        method: "POST",
      });
      if (data.job) upsertJob(data.job);
      renderQueue();
      renderHistory();
      announce("Tarea reencolada para reintento.");
    } catch (err) {
      showFormError(err.message);
    }
  }

  function setLogFilter(jobId) {
    state.logFilterJobId = jobId;
    if (jobId) {
      els.consoleFilterBadge.textContent = `Tarea ${jobId}`;
      els.consoleFilterBadge.hidden = false;
      els.btnResetLogFilter.hidden = false;
    } else {
      els.consoleFilterBadge.hidden = true;
      els.btnResetLogFilter.hidden = true;
    }
    renderConsole();
  }

  function renderQueue() {
    const activeCount = state.jobs.filter((j) => j.status === "downloading").length;
    const queuedCount = state.jobs.filter((j) => j.status === "queued").length;

    els.counterActive.textContent = activeCount === 1 ? "1 activa" : `${activeCount} activas`;
    els.counterQueued.textContent = `${queuedCount} en cola`;

    // Show active/queued jobs first, plus most recent finished jobs up to 8 items
    const activeOrQueued = state.jobs.filter(
      (j) => j.status === "downloading" || j.status === "queued"
    );
    const recentFinished = state.jobs
      .filter((j) => j.status !== "downloading" && j.status !== "queued")
      .slice(0, 6);
    const visible = [...activeOrQueued, ...recentFinished].slice(0, 12);

    els.queueList.textContent = "";
    if (visible.length === 0) {
      const empty = document.createElement("li");
      empty.className = "empty-state";
      empty.textContent = "No hay descargas activas o recientes todavía.";
      els.queueList.appendChild(empty);
      return;
    }

    for (const job of visible) {
      const li = document.createElement("li");
      li.className = `queue-item${job.status === "downloading" ? " is-downloading" : ""}`;

      const top = document.createElement("div");
      top.className = "queue-item-top";

      const queryEl = document.createElement("div");
      queryEl.className = "queue-query";
      queryEl.textContent = job.query;
      top.appendChild(queryEl);
      top.appendChild(createStatusChip(job.status));
      li.appendChild(top);

      const meta = document.createElement("div");
      meta.className = "queue-meta";
      const extras = [
        PROFILE_LABELS[job.safety_profile] || "",
        job.fetch_albums ? "Álbum completo" : "",
        job.generate_lrc ? "LRC" : "",
        job.proxy_url ? "Proxy" : "",
      ].filter(Boolean);
      const extrasPart = extras.length ? ` · ${extras.join(" · ")}` : "";
      meta.textContent = `${job.audio_format.toUpperCase()} ${job.bitrate} · ${TEMPLATE_LABELS[job.template_key] || job.template_key}${extrasPart} · ${job.output_dir}`;
      li.appendChild(meta);

      if (job.error_message && (job.status === "error" || job.status === "cancelled")) {
        const errLine = document.createElement("div");
        errLine.className = "queue-error-text";
        errLine.textContent = job.error_message;
        li.appendChild(errLine);
      }

      const actions = document.createElement("div");
      actions.className = "queue-actions";

      if (job.status === "queued" || job.status === "downloading") {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn btn-danger btn-sm";
        cancelBtn.textContent = "Cancelar";
        cancelBtn.setAttribute("aria-label", `Cancelar descarga de ${job.query}`);
        cancelBtn.addEventListener("click", () => cancelJob(job.id));
        actions.appendChild(cancelBtn);
      }

      if (job.status === "error" || job.status === "cancelled") {
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "btn btn-secondary btn-sm";
        retryBtn.textContent = "Reintentar";
        retryBtn.setAttribute("aria-label", `Reintentar descarga de ${job.query}`);
        retryBtn.addEventListener("click", () => retryJob(job.id));
        actions.appendChild(retryBtn);
      }

      const logsBtn = document.createElement("button");
      logsBtn.type = "button";
      logsBtn.className = "btn btn-ghost btn-sm";
      logsBtn.textContent = state.logFilterJobId === job.id ? "Viendo logs" : "Logs";
      logsBtn.setAttribute("aria-label", `Filtrar consola para la tarea ${job.query}`);
      logsBtn.addEventListener("click", () => {
        setLogFilter(state.logFilterJobId === job.id ? null : job.id);
      });
      actions.appendChild(logsBtn);

      li.appendChild(actions);
      els.queueList.appendChild(li);
    }
  }

  function renderHistory() {
    const filter = els.historyFilter.value;
    const filtered =
      filter === "all" ? state.jobs : state.jobs.filter((j) => j.status === filter);

    els.historyTbody.textContent = "";
    if (filtered.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.className = "empty-cell";
      td.textContent = "No hay descargas que coincidan con este filtro.";
      tr.appendChild(td);
      els.historyTbody.appendChild(tr);
      return;
    }

    for (const job of filtered) {
      const tr = document.createElement("tr");

      const thDate = document.createElement("th");
      thDate.scope = "row";
      thDate.textContent = formatDateTime(job.created_at);
      tr.appendChild(thDate);

      const tdQuery = document.createElement("td");
      tdQuery.className = "cell-query";
      tdQuery.textContent = job.query;
      tr.appendChild(tdQuery);

      const tdFmt = document.createElement("td");
      tdFmt.className = "cell-mono";
      const fmtFlags = [
        job.fetch_albums ? "+Álbum" : "",
        job.generate_lrc ? "+LRC" : "",
      ].filter(Boolean);
      const flagsSuffix = fmtFlags.length ? ` ${fmtFlags.join(" ")}` : "";
      tdFmt.textContent = `${job.audio_format.toUpperCase()} / ${job.bitrate}${flagsSuffix}`;
      tr.appendChild(tdFmt);

      const tdTpl = document.createElement("td");
      tdTpl.className = "cell-mono";
      tdTpl.textContent = job.output_template;
      tr.appendChild(tdTpl);

      const tdDir = document.createElement("td");
      tdDir.className = "cell-mono";
      tdDir.textContent = job.output_dir;
      tr.appendChild(tdDir);

      const tdStatus = document.createElement("td");
      tdStatus.appendChild(createStatusChip(job.status));
      tr.appendChild(tdStatus);

      const tdActions = document.createElement("td");
      const wrap = document.createElement("div");
      wrap.className = "cell-actions";

      if (job.status === "queued" || job.status === "downloading") {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn btn-danger btn-sm";
        cancelBtn.textContent = "Cancelar";
        cancelBtn.setAttribute("aria-label", `Cancelar ${job.query}`);
        cancelBtn.addEventListener("click", () => cancelJob(job.id));
        wrap.appendChild(cancelBtn);
      } else if (job.status === "error" || job.status === "cancelled") {
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "btn btn-secondary btn-sm";
        retryBtn.textContent = "Reintentar";
        retryBtn.setAttribute("aria-label", `Reintentar ${job.query}`);
        retryBtn.addEventListener("click", () => retryJob(job.id));
        wrap.appendChild(retryBtn);
      } else {
        const openDirBtn = document.createElement("button");
        openDirBtn.type = "button";
        openDirBtn.className = "btn btn-ghost btn-sm";
        openDirBtn.textContent = "Ver pistas";
        openDirBtn.setAttribute("aria-label", `Ver pistas descargadas en ${job.output_dir}`);
        openDirBtn.addEventListener("click", () => {
          loadAudioFiles(job.output_dir);
          els.audioFileList.scrollIntoView({ behavior: "smooth", block: "nearest" });
        });
        wrap.appendChild(openDirBtn);
      }

      tdActions.appendChild(wrap);
      tr.appendChild(tdActions);
      els.historyTbody.appendChild(tr);
    }
  }

  /* ======================== Live Console ======================== */

  function createLogLineNode(entry) {
    const row = document.createElement("div");
    row.className = `log-line log-${entry.stream || "stdout"}`;

    const time = document.createElement("span");
    time.className = "log-time";
    time.textContent = formatTime(entry.timestamp);
    row.appendChild(time);

    const text = document.createElement("span");
    text.className = "log-text";
    text.textContent = entry.line;
    row.appendChild(text);

    return row;
  }

  function appendLogEntry(entry) {
    state.logs.push(entry);
    if (state.logs.length > 600) {
      state.logs.splice(0, state.logs.length - 600);
    }
    if (state.logFilterJobId && entry.job_id !== state.logFilterJobId) {
      return;
    }
    els.consoleOutput.appendChild(createLogLineNode(entry));
    while (els.consoleOutput.childElementCount > 450) {
      els.consoleOutput.removeChild(els.consoleOutput.firstChild);
    }
    if (els.autoscrollCheckbox.checked) {
      els.consoleOutput.scrollTop = els.consoleOutput.scrollHeight;
    }
  }

  function renderConsole() {
    els.consoleOutput.textContent = "";
    const filtered = state.logFilterJobId
      ? state.logs.filter((l) => l.job_id === state.logFilterJobId)
      : state.logs;

    if (filtered.length === 0) {
      els.consoleOutput.appendChild(
        createLogLineNode({
          timestamp: null,
          stream: "system",
          line: state.logFilterJobId
            ? `No hay logs en sesión para la tarea ${state.logFilterJobId}.`
            : "Consola lista. Esperando actividad de spotdl…",
        })
      );
      return;
    }

    const frag = document.createDocumentFragment();
    for (const entry of filtered) {
      frag.appendChild(createLogLineNode(entry));
    }
    els.consoleOutput.appendChild(frag);
    if (els.autoscrollCheckbox.checked) {
      els.consoleOutput.scrollTop = els.consoleOutput.scrollHeight;
    }
  }

  /* ======================== Queue Pause & Cooldown Banner ======================== */

  function formatCountdown(remainingSeconds) {
    const clamped = Math.max(0, Math.ceil(remainingSeconds));
    const mins = Math.floor(clamped / 60);
    const secs = clamped % 60;
    return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  function applyQueueState(qs) {
    if (!qs) return;
    state.queueState = { ...state.queueState, ...qs };
    renderQueueBanner();
    renderAutoCatalogState();
  }

  function renderAutoCatalogState() {
    const auto = state.queueState.auto_catalog;
    if (!auto) return;
    const active = Boolean(auto.enabled);
    els.catalogAutoBar.classList.toggle("is-active", active);
    els.btnAutoStart.hidden = active;
    els.btnAutoStop.hidden = !active;
    els.catCycleRest.disabled = active;

    if (active) {
      els.catalogAutoStatus.textContent = `ACTIVO — Progreso del ciclo: ${auto.completed_in_cycle}/${auto.cycle_size} álbumes (${auto.total_completed_session} completados en esta sesión). Descanso automático de ${auto.cycle_rest_minutes} min tras cada ciclo.`;
    } else {
      els.catalogAutoStatus.textContent =
        "Descarga todos los álbumes pendientes que coincidan con tus filtros actuales uno por uno, descansando automáticamente al terminar cada tanda.";
    }
  }

  function renderQueueBanner() {
    const qs = state.queueState;
    if (state.countdownTimer) {
      window.clearInterval(state.countdownTimer);
      state.countdownTimer = null;
    }

    els.btnTogglePause.textContent = qs.paused ? "Reanudar cola" : "Pausar cola";

    if (qs.paused) {
      els.queueBanner.hidden = false;
      els.queueBanner.classList.add("is-paused");
      els.queueBannerTitle.textContent = "Cola pausada por protección";
      els.queueBannerText.textContent =
        qs.pause_reason || "La cola está detenida. Reanúdala cuando desees continuar.";
      els.queueCountdown.hidden = true;
      els.btnBannerResume.hidden = false;
      return;
    }

    if (qs.cooldown_until) {
      const targetMs = new Date(qs.cooldown_until).getTime();
      const updateTick = () => {
        const remaining = (targetMs - Date.now()) / 1000;
        if (remaining <= 0) {
          els.queueCountdown.textContent = "00:00";
          if (state.countdownTimer) {
            window.clearInterval(state.countdownTimer);
            state.countdownTimer = null;
          }
          return;
        }
        els.queueCountdown.textContent = formatCountdown(remaining);
      };

      els.queueBanner.hidden = false;
      els.queueBanner.classList.remove("is-paused");
      els.queueBannerTitle.textContent = "Pausa preventiva anti-bloqueo";
      els.queueBannerText.textContent =
        qs.cooldown_reason || "Esperando unos segundos antes de la siguiente tarea…";
      els.queueCountdown.hidden = false;
      els.btnBannerResume.hidden = true;
      updateTick();
      state.countdownTimer = window.setInterval(updateTick, 500);
      return;
    }

    els.queueBanner.hidden = true;
    els.queueBanner.classList.remove("is-paused");
  }

  async function toggleQueuePause() {
    try {
      const endpoint = state.queueState.paused ? "/api/queue/resume" : "/api/queue/pause";
      const data = await apiJson(endpoint, { method: "POST" });
      if (data.queue_state) applyQueueState(data.queue_state);
      announce(state.queueState.paused ? "Cola pausada." : "Cola reanudada.");
    } catch (err) {
      showFormError(err.message);
    }
  }

  /* ======================== WebSocket / Live Stream ======================== */

  function handleStreamEvent(event) {
    if (!event || !event.type) return;

    if (event.type === "snapshot") {
      state.jobs = Array.isArray(event.jobs) ? event.jobs : [];
      state.logs = Array.isArray(event.logs) ? event.logs : [];
      if (event.queue_state) applyQueueState(event.queue_state);
      renderQueue();
      renderHistory();
      renderConsole();
      return;
    }

    if (event.type === "queue_state" && event.queue_state) {
      applyQueueState(event.queue_state);
      return;
    }

    if (event.type === "catalog_updated") {
      if (event.stats) renderCatalogStats(event.stats);
      loadCatalog();
      return;
    }

    if (event.type === "job_update" && event.job) {
      upsertJob(event.job);
      renderQueue();
      renderHistory();
      return;
    }

    if (event.type === "log") {
      appendLogEntry(event);
      return;
    }

    if (event.type === "files_changed") {
      const currentDir = els.outputDirInput.value.trim();
      if (!event.output_dir || event.output_dir === currentDir) {
        loadAudioFiles(currentDir);
      }
    }
  }

  function connectLiveSocket() {
    if (state.wsReconnectTimer) {
      window.clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = null;
    }
    if (state.ws) {
      try {
        state.ws.close();
      } catch {
        // ignore
      }
    }

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${window.location.host}/ws/logs`;
    setPillState(els.pillWs, "status-warn", "Conectando…");

    const ws = new WebSocket(wsUrl);
    state.ws = ws;

    ws.addEventListener("open", () => {
      setPillState(els.pillWs, "status-ok", "En vivo (WS)");
    });

    ws.addEventListener("message", (msg) => {
      try {
        const parsed = JSON.parse(msg.data);
        handleStreamEvent(parsed);
      } catch {
        // ignore malformed message
      }
    });

    ws.addEventListener("close", () => {
      setPillState(els.pillWs, "status-warn", "Reconectando…");
      state.wsReconnectTimer = window.setTimeout(connectLiveSocket, 2500);
    });

    ws.addEventListener("error", () => {
      ws.close();
    });
  }

  /* ======================== Album Catalog (Batch Mode) ======================== */

  function showCatalogMessage(feedback, error) {
    if (feedback) {
      els.catalogFeedback.textContent = feedback;
      els.catalogFeedback.hidden = false;
    } else {
      els.catalogFeedback.hidden = true;
      els.catalogFeedback.textContent = "";
    }
    if (error) {
      els.catalogError.textContent = error;
      els.catalogError.hidden = false;
    } else {
      els.catalogError.hidden = true;
      els.catalogError.textContent = "";
    }
  }

  function renderCatalogStats(stats) {
    if (!stats) return;
    const total = stats.total || 0;
    const pending = stats.pending || 0;
    const completed = stats.completed || 0;
    const priority = stats.with_3plus_hits || 0;

    els.catStatTotal.textContent = total === 1 ? "1 álbum" : `${total} álbumes`;
    els.catStatPending.textContent = `${pending} pendientes`;
    els.catStatCompleted.textContent = `${completed} completados`;
    els.catStatPriority.textContent = `${priority} con 3+ temas`;

    els.catalogProgress.max = Math.max(total, 1);
    els.catalogProgress.value = completed;
    const pct = total > 0 ? Math.round((completed / total) * 100) : 0;
    els.catalogProgressLabel.textContent = `${completed} / ${total} completados (${pct}%)`;
  }

  function updateBatchButtonLabel() {
    const n = Number(els.catBatchSize.value) || 15;
    els.btnEnqueueBatch.textContent = `Encolar siguientes ${n} álbumes`;
  }

  async function loadCatalog() {
    const params = new URLSearchParams({
      status: els.catFilterStatus.value,
      min_hits: els.catFilterMinHits.value,
      exclude_various: els.catExcludeVarious.checked ? "true" : "false",
      search: els.catSearchInput.value.trim(),
      sort_by: els.catSortBy.value,
      limit: String(state.catalogLimit),
      offset: String(state.catalogOffset),
    });

    try {
      const data = await apiJson(`/api/catalog?${params.toString()}`);
      state.catalogItems = data.items || [];
      state.catalogTotalFiltered = data.total_filtered || 0;
      if (data.stats) renderCatalogStats(data.stats);
      renderCatalogTable();
    } catch (err) {
      showCatalogMessage("", `No se pudo cargar el catálogo: ${err.message}`);
    }
  }

  function renderCatalogTable() {
    els.catalogTbody.textContent = "";
    if (state.catalogItems.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "empty-cell";
      td.textContent =
        "No hay álbumes que coincidan con este filtro. Pega una playlist o importa un CSV/.spotdl arriba.";
      tr.appendChild(td);
      els.catalogTbody.appendChild(tr);
      els.catalogPagination.hidden = true;
      return;
    }

    for (const alb of state.catalogItems) {
      const tr = document.createElement("tr");

      const thArtist = document.createElement("th");
      thArtist.scope = "row";
      thArtist.textContent = alb.album_artist;
      tr.appendChild(thArtist);

      const tdAlbum = document.createElement("td");
      tdAlbum.className = "cell-query";
      tdAlbum.textContent = alb.album_name;
      tr.appendChild(tdAlbum);

      const tdYear = document.createElement("td");
      tdYear.className = "cell-mono";
      tdYear.textContent = alb.year || "—";
      tr.appendChild(tdYear);

      const tdHits = document.createElement("td");
      tdHits.className = "cell-mono";
      tdHits.textContent =
        alb.playlist_hits === 1 ? "1 tema" : `${alb.playlist_hits} temas`;
      tr.appendChild(tdHits);

      const tdStatus = document.createElement("td");
      tdStatus.appendChild(createStatusChip(alb.status));
      tr.appendChild(tdStatus);

      const tdActions = document.createElement("td");
      const wrap = document.createElement("div");
      wrap.className = "cell-actions";

      if (alb.status === "pending" || alb.status === "error") {
        const dlBtn = document.createElement("button");
        dlBtn.type = "button";
        dlBtn.className = "btn btn-secondary btn-sm";
        dlBtn.textContent = "Encolar";
        dlBtn.setAttribute("aria-label", `Encolar álbum ${alb.album_name} de ${alb.album_artist}`);
        dlBtn.addEventListener("click", () => enqueueSingleCatalogAlbum(alb.album_id));
        wrap.appendChild(dlBtn);
      }

      if (alb.status === "pending" || alb.status === "error") {
        const skipBtn = document.createElement("button");
        skipBtn.type = "button";
        skipBtn.className = "btn btn-ghost btn-sm";
        skipBtn.textContent = "Omitir";
        skipBtn.setAttribute("aria-label", `Omitir álbum ${alb.album_name}`);
        skipBtn.addEventListener("click", () => setCatalogAlbumStatus(alb.album_id, "skipped"));
        wrap.appendChild(skipBtn);
      } else if (alb.status === "skipped") {
        const restoreBtn = document.createElement("button");
        restoreBtn.type = "button";
        restoreBtn.className = "btn btn-ghost btn-sm";
        restoreBtn.textContent = "Restaurar";
        restoreBtn.setAttribute("aria-label", `Restaurar álbum ${alb.album_name} a pendientes`);
        restoreBtn.addEventListener("click", () => setCatalogAlbumStatus(alb.album_id, "pending"));
        wrap.appendChild(restoreBtn);
      }

      tdActions.appendChild(wrap);
      tr.appendChild(tdActions);
      els.catalogTbody.appendChild(tr);
    }

    const total = state.catalogTotalFiltered;
    if (total > state.catalogLimit) {
      const from = state.catalogOffset + 1;
      const to = Math.min(state.catalogOffset + state.catalogItems.length, total);
      els.catalogPageInfo.textContent = `Mostrando ${from}–${to} de ${total} álbumes filtrados`;
      els.btnCatPrev.disabled = state.catalogOffset <= 0;
      els.btnCatNext.disabled = state.catalogOffset + state.catalogLimit >= total;
      els.catalogPagination.hidden = false;
    } else {
      els.catalogPagination.hidden = true;
    }
  }

  function currentDownloadSettings() {
    return {
      output_dir: els.outputDirInput.value.trim(),
      audio_format: els.formatSelect.value,
      bitrate: els.bitrateSelect.value,
      template_key: els.templateSelect.value,
      skip_existing: els.skipExistingCheckbox.checked,
      generate_lrc: els.generateLrcCheckbox.checked,
      safety_profile: els.safetyProfileSelect.value,
      proxy_url: els.proxyUrlInput.value.trim(),
    };
  }

  async function handleImportPlaylist(event) {
    event.preventDefault();
    showCatalogMessage("", "");
    const url = els.catalogPlaylistInput.value.trim();
    if (!url) {
      showCatalogMessage("", "Pega el enlace de una playlist pública de Spotify.");
      els.catalogPlaylistInput.focus();
      return;
    }

    els.btnImportPlaylist.disabled = true;
    els.btnImportPlaylist.textContent = "Analizando…";
    try {
      const res = await apiJson("/api/catalog/import/playlist", {
        method: "POST",
        body: JSON.stringify({
          playlist_url: url,
          proxy_url: els.proxyUrlInput.value.trim(),
        }),
      });
      state.catalogOffset = 0;
      els.catalogPlaylistInput.value = "";
      showCatalogMessage(
        `Playlist "${res.source_name}" analizada: ${res.extracted_albums} álbumes únicos extraídos de ${res.total_tracks} canciones (${res.inserted} nuevos).`,
        ""
      );
      if (res.stats) renderCatalogStats(res.stats);
      await loadCatalog();
      announce(`${res.extracted_albums} álbumes cargados en el catálogo.`);
    } catch (err) {
      showCatalogMessage("", err.message);
    } finally {
      els.btnImportPlaylist.disabled = false;
      els.btnImportPlaylist.textContent = "Extraer álbumes";
    }
  }

  async function handleImportFileChange(event) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    showCatalogMessage("", "");
    els.btnImportFile.disabled = true;
    try {
      const content = await file.text();
      const res = await apiJson("/api/catalog/import/file", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content }),
      });
      state.catalogOffset = 0;
      showCatalogMessage(
        `Archivo "${file.name}" importado sin conexión: ${res.extracted_albums} álbumes únicos de ${res.total_tracks} pistas (${res.inserted} nuevos).`,
        ""
      );
      if (res.stats) renderCatalogStats(res.stats);
      await loadCatalog();
    } catch (err) {
      showCatalogMessage("", err.message);
    } finally {
      els.btnImportFile.disabled = false;
    }
  }

  async function handleEnqueueCatalogBatch() {
    showCatalogMessage("", "");
    const settings = currentDownloadSettings();
    if (!settings.output_dir) {
      showCatalogMessage("", "Configura primero una carpeta de destino válida arriba.");
      return;
    }

    const batchSize = Number(els.catBatchSize.value) || 15;
    els.btnEnqueueBatch.disabled = true;
    try {
      const res = await apiJson("/api/catalog/enqueue-batch", {
        method: "POST",
        body: JSON.stringify({
          batch_size: batchSize,
          min_hits: Number(els.catFilterMinHits.value) || 1,
          exclude_various: els.catExcludeVarious.checked,
          search: els.catSearchInput.value.trim(),
          sort_by: els.catSortBy.value,
          ...settings,
        }),
      });
      showCatalogMessage(
        `Se encolaron ${res.enqueued} álbumes completos en la cola con perfil ${PROFILE_LABELS[settings.safety_profile] || settings.safety_profile}.`,
        ""
      );
      await loadCatalog();
      announce(`${res.enqueued} álbumes agregados a la cola.`);
    } catch (err) {
      showCatalogMessage("", err.message);
    } finally {
      els.btnEnqueueBatch.disabled = false;
    }
  }

  async function enqueueSingleCatalogAlbum(albumId) {
    showCatalogMessage("", "");
    const settings = currentDownloadSettings();
    try {
      const res = await apiJson(`/api/catalog/${encodeURIComponent(albumId)}/enqueue`, {
        method: "POST",
        body: JSON.stringify(settings),
      });
      showCatalogMessage(
        `Álbum "${res.album?.album_name || albumId}" agregado a la cola.`,
        ""
      );
      await loadCatalog();
    } catch (err) {
      showCatalogMessage("", err.message);
    }
  }

  async function setCatalogAlbumStatus(albumId, status) {
    showCatalogMessage("", "");
    try {
      await apiJson(`/api/catalog/${encodeURIComponent(albumId)}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      });
      await loadCatalog();
    } catch (err) {
      showCatalogMessage("", err.message);
    }
  }

  async function handleStartAutoCatalog() {
    showCatalogMessage("", "");
    const settings = currentDownloadSettings();
    if (!settings.output_dir) {
      showCatalogMessage("", "Configura primero una carpeta de destino válida arriba.");
      return;
    }

    const cycleSize = Number(els.catBatchSize.value) || 15;
    const restMins = Number(els.catCycleRest.value) || 10;

    els.btnAutoStart.disabled = true;
    try {
      const res = await apiJson("/api/catalog/auto/start", {
        method: "POST",
        body: JSON.stringify({
          cycle_size: cycleSize,
          cycle_rest_minutes: restMins,
          min_hits: Number(els.catFilterMinHits.value) || 1,
          exclude_various: els.catExcludeVarious.checked,
          search: els.catSearchInput.value.trim(),
          sort_by: els.catSortBy.value,
          ...settings,
        }),
      });
      if (res.queue_state) applyQueueState(res.queue_state);
      showCatalogMessage(
        `Modo desatendido iniciado: descargará todos los álbumes filtrados automáticamente con descansos de ${restMins} min cada ${cycleSize} álbumes.`,
        ""
      );
      await loadCatalog();
      announce("Modo desatendido de catálogo iniciado.");
    } catch (err) {
      showCatalogMessage("", err.message);
    } finally {
      els.btnAutoStart.disabled = false;
    }
  }

  async function handleStopAutoCatalog() {
    showCatalogMessage("", "");
    els.btnAutoStop.disabled = true;
    try {
      const res = await apiJson("/api/catalog/auto/stop", { method: "POST" });
      if (res.queue_state) applyQueueState(res.queue_state);
      showCatalogMessage(
        "Modo desatendido detenido. El álbum en curso terminará normalmente y no se encolarán más.",
        ""
      );
      announce("Modo desatendido detenido.");
    } catch (err) {
      showCatalogMessage("", err.message);
    } finally {
      els.btnAutoStop.disabled = false;
    }
  }

  /* ======================== Integrated Audio Player ======================== */

  async function loadAudioFiles(directoryOverride = null) {
    const dir = (directoryOverride || els.outputDirInput.value || "").trim();
    const qs = dir ? `?directory=${encodeURIComponent(dir)}` : "";

    try {
      const data = await apiJson(`/api/audio/list${qs}`);
      state.audioFiles = data.files || [];
      els.playerDirLabel.textContent = data.directory || dir || "—";
      const count = state.audioFiles.length;
      els.audioCountBadge.textContent = count === 1 ? "1 pista" : `${count} pistas`;
      renderAudioList();
    } catch (err) {
      state.audioFiles = [];
      els.audioCountBadge.textContent = "0 pistas";
      els.audioFileList.textContent = "";
      const li = document.createElement("li");
      li.className = "empty-state";
      li.textContent = `No se pudieron listar pistas: ${err.message}`;
      els.audioFileList.appendChild(li);
    }
  }

  function playTrackByIndex(index) {
    if (index < 0 || index >= state.audioFiles.length) return;
    const track = state.audioFiles[index];
    state.currentTrackPath = track.path;
    els.nowPlayingTitle.textContent = track.relative_path || track.name;
    els.audioPlayer.src = `/api/audio/stream?path=${encodeURIComponent(track.path)}`;
    els.audioPlayer.play().catch(() => {
      // Browser autoplay restriction if triggered programmatically
    });
    renderAudioList();
    updateTrackNavButtons();
  }

  function updateTrackNavButtons() {
    const idx = state.audioFiles.findIndex((f) => f.path === state.currentTrackPath);
    els.btnPrevTrack.disabled = idx <= 0;
    els.btnNextTrack.disabled = idx === -1 || idx >= state.audioFiles.length - 1;
  }

  function renderAudioList() {
    els.audioFileList.textContent = "";
    if (state.audioFiles.length === 0) {
      const li = document.createElement("li");
      li.className = "empty-state";
      li.textContent = "Aún no se encontraron archivos de audio en esta carpeta.";
      els.audioFileList.appendChild(li);
      updateTrackNavButtons();
      return;
    }

    state.audioFiles.forEach((file, idx) => {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `audio-item-btn${file.path === state.currentTrackPath ? " is-playing" : ""}`;
      btn.addEventListener("click", () => playTrackByIndex(idx));

      const info = document.createElement("div");
      info.className = "audio-item-info";

      const name = document.createElement("span");
      name.className = "audio-item-name";
      name.textContent = file.name;
      info.appendChild(name);

      const sub = document.createElement("span");
      sub.className = "audio-item-sub";
      sub.textContent = `${file.relative_path} · ${formatFileSize(file.size_bytes)}`;
      info.appendChild(sub);

      btn.appendChild(info);

      const tags = document.createElement("div");
      tags.className = "audio-item-tags";

      const extBadge = document.createElement("span");
      extBadge.className = "badge badge-subtle";
      extBadge.textContent = (file.extension || "").toUpperCase();
      tags.appendChild(extBadge);

      if (file.has_lrc) {
        const lrcBadge = document.createElement("span");
        lrcBadge.className = "badge badge-info";
        lrcBadge.textContent = "LRC";
        tags.appendChild(lrcBadge);
      }

      btn.appendChild(tags);
      li.appendChild(btn);
      els.audioFileList.appendChild(li);
    });

    updateTrackNavButtons();
  }

  /* ======================== Interactive Folder Explorer Modal ======================== */

  function showFsError(message) {
    if (!message) {
      els.fsError.hidden = true;
      els.fsError.textContent = "";
      return;
    }
    els.fsError.textContent = message;
    els.fsError.hidden = false;
  }

  async function loadFsDirectory(targetPath = null) {
    showFsError("");
    const params = new URLSearchParams();
    if (targetPath) params.set("path", targetPath);
    if (els.fsShowHidden.checked) params.set("show_hidden", "true");

    try {
      const data = await apiJson(`/api/fs/list?${params.toString()}`);
      state.fsCurrentPath = data.current_path;
      state.fsParentPath = data.parent_path;

      els.fsCurrentPath.textContent = data.current_path;
      els.fsUpBtn.disabled = !data.parent_path;

      // Quick access shortcuts
      els.fsQuickList.textContent = "";
      for (const item of data.quick_access || []) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `fs-quick-btn${item.path === data.current_path ? " is-active" : ""}`;
        btn.textContent = item.label;
        btn.addEventListener("click", () => loadFsDirectory(item.path));
        els.fsQuickList.appendChild(btn);
      }

      // Directory list
      els.fsDirList.textContent = "";
      const dirs = data.directories || [];
      if (dirs.length === 0) {
        const li = document.createElement("li");
        li.className = "empty-state";
        li.textContent = "Esta carpeta no contiene subcarpetas legibles.";
        els.fsDirList.appendChild(li);
      } else {
        for (const dir of dirs) {
          const li = document.createElement("li");
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "fs-dir-btn";
          btn.addEventListener("click", () => loadFsDirectory(dir.path));

          const nameSpan = document.createElement("span");
          nameSpan.className = "fs-dir-name";
          nameSpan.textContent = `📁 ${dir.name}`;
          btn.appendChild(nameSpan);

          if (!dir.writable) {
            const roBadge = document.createElement("span");
            roBadge.className = "badge";
            roBadge.textContent = "Solo lectura";
            btn.appendChild(roBadge);
          }

          li.appendChild(btn);
          els.fsDirList.appendChild(li);
        }
      }
    } catch (err) {
      // If requested folder does not exist yet, fall back cleanly to home
      if (targetPath && err.message.includes("no existe")) {
        await loadFsDirectory(null);
        showFsError(`La carpeta '${targetPath}' aún no existe; mostrando directorio inicial.`);
        return;
      }
      showFsError(err.message);
    }
  }

  async function openFolderModal() {
    els.fsModal.showModal();
    const initialDir = els.outputDirInput.value.trim() || null;
    await loadFsDirectory(initialDir);
  }

  async function handleMkdirSubmit(event) {
    event.preventDefault();
    showFsError("");
    const folderName = els.fsNewFolderInput.value.trim();
    if (!folderName) {
      showFsError("Escribe un nombre para la nueva subcarpeta.");
      els.fsNewFolderInput.focus();
      return;
    }
    if (!state.fsCurrentPath) return;

    try {
      const created = await apiJson("/api/fs/mkdir", {
        method: "POST",
        body: JSON.stringify({
          parent_path: state.fsCurrentPath,
          name: folderName,
        }),
      });
      els.fsNewFolderInput.value = "";
      await loadFsDirectory(created.path);
      announce(`Carpeta '${created.name}' creada y abierta.`);
    } catch (err) {
      showFsError(err.message);
    }
  }

  // Fallback for browsers without native <dialog closedby="any"> support
  function installDialogLightDismissFallback() {
    if ("closedBy" in HTMLDialogElement.prototype) return;
    const isOutside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pressedOutside = false;
    els.fsModal.addEventListener("pointerdown", (e) => {
      pressedOutside = isOutside(e, els.fsModal);
    });
    els.fsModal.addEventListener("pointerup", (e) => {
      if (pressedOutside && isOutside(e, els.fsModal)) {
        els.fsModal.close();
      }
    });
  }

  /* ======================== Event Wiring & Boot ======================== */

  function bindEvents() {
    els.btnRefreshHealth.addEventListener("click", refreshHealth);

    els.queriesInput.addEventListener("input", updateQueryCounter);
    els.outputDirInput.addEventListener("input", updateTemplatePreview);
    els.outputDirInput.addEventListener("change", () => {
      updateTemplatePreview();
      savePreferencesQuietly();
      loadAudioFiles(els.outputDirInput.value.trim());
    });

    els.formatSelect.addEventListener("change", () => {
      updateFormatUi();
      savePreferencesQuietly();
    });
    els.bitrateSelect.addEventListener("change", savePreferencesQuietly);
    els.templateSelect.addEventListener("change", () => {
      updateTemplatePreview();
      savePreferencesQuietly();
    });
    els.skipExistingCheckbox.addEventListener("change", savePreferencesQuietly);
    els.generateLrcCheckbox.addEventListener("change", savePreferencesQuietly);
    els.fetchAlbumsCheckbox.addEventListener("change", () => {
      updateFetchAlbumsUi();
      savePreferencesQuietly();
    });
    els.safetyProfileSelect.addEventListener("change", () => {
      updateSafetyProfileUi();
      savePreferencesQuietly();
    });
    els.proxyUrlInput.addEventListener("change", savePreferencesQuietly);

    els.btnTogglePause.addEventListener("click", toggleQueuePause);
    els.btnBannerResume.addEventListener("click", toggleQueuePause);

    // Album catalog batch manager events
    els.catalogImportForm.addEventListener("submit", handleImportPlaylist);
    els.btnImportFile.addEventListener("click", () => els.catalogFileInput.click());
    els.catalogFileInput.addEventListener("change", handleImportFileChange);
    els.catBatchSize.addEventListener("change", updateBatchButtonLabel);
    els.btnEnqueueBatch.addEventListener("click", handleEnqueueCatalogBatch);
    els.btnAutoStart.addEventListener("click", handleStartAutoCatalog);
    els.btnAutoStop.addEventListener("click", handleStopAutoCatalog);
    els.btnClearCatalog.addEventListener("click", async () => {
      if (!window.confirm("¿Seguro que quieres vaciar todo el catálogo de álbumes guardado?")) {
        return;
      }
      try {
        const res = await apiJson("/api/catalog", { method: "DELETE" });
        state.catalogOffset = 0;
        showCatalogMessage(`Se eliminaron ${res.deleted || 0} álbumes del catálogo.`, "");
        await loadCatalog();
      } catch (err) {
        showCatalogMessage("", err.message);
      }
    });

    const resetAndLoadCatalog = () => {
      state.catalogOffset = 0;
      loadCatalog();
    };
    els.catFilterStatus.addEventListener("change", resetAndLoadCatalog);
    els.catFilterMinHits.addEventListener("change", resetAndLoadCatalog);
    els.catSortBy.addEventListener("change", resetAndLoadCatalog);
    els.catExcludeVarious.addEventListener("change", resetAndLoadCatalog);
    els.catSearchInput.addEventListener("input", () => {
      if (state.catalogSearchTimer) window.clearTimeout(state.catalogSearchTimer);
      state.catalogSearchTimer = window.setTimeout(resetAndLoadCatalog, 220);
    });
    els.btnCatPrev.addEventListener("click", () => {
      state.catalogOffset = Math.max(0, state.catalogOffset - state.catalogLimit);
      loadCatalog();
    });
    els.btnCatNext.addEventListener("click", () => {
      state.catalogOffset += state.catalogLimit;
      loadCatalog();
    });

    els.form.addEventListener("submit", handleFormSubmit);
    els.btnClearInput.addEventListener("click", () => {
      els.queriesInput.value = "";
      updateQueryCounter();
      showFormError("");
      els.queriesInput.focus();
    });

    els.btnResetLogFilter.addEventListener("click", () => setLogFilter(null));
    els.btnClearConsole.addEventListener("click", () => {
      state.logs = [];
      renderConsole();
    });

    els.btnRefreshAudio.addEventListener("click", () => loadAudioFiles());
    els.btnPrevTrack.addEventListener("click", () => {
      const idx = state.audioFiles.findIndex((f) => f.path === state.currentTrackPath);
      if (idx > 0) playTrackByIndex(idx - 1);
    });
    els.btnNextTrack.addEventListener("click", () => {
      const idx = state.audioFiles.findIndex((f) => f.path === state.currentTrackPath);
      if (idx !== -1 && idx < state.audioFiles.length - 1) playTrackByIndex(idx + 1);
    });
    els.audioPlayer.addEventListener("ended", () => {
      const idx = state.audioFiles.findIndex((f) => f.path === state.currentTrackPath);
      if (idx !== -1 && idx < state.audioFiles.length - 1) playTrackByIndex(idx + 1);
    });

    els.historyFilter.addEventListener("change", renderHistory);
    els.btnClearHistory.addEventListener("click", async () => {
      try {
        const res = await apiJson("/api/downloads/history", { method: "DELETE" });
        announce(`Se eliminaron ${res.deleted || 0} registros finalizados.`);
      } catch (err) {
        showFormError(err.message);
      }
    });

    // Folder explorer modal events
    els.btnBrowseDir.addEventListener("click", openFolderModal);
    els.fsCloseBtn.addEventListener("click", () => els.fsModal.close("cancel"));
    els.fsCancelBtn.addEventListener("click", () => els.fsModal.close("cancel"));
    els.fsUpBtn.addEventListener("click", () => {
      if (state.fsParentPath) loadFsDirectory(state.fsParentPath);
    });
    els.fsShowHidden.addEventListener("change", () => loadFsDirectory(state.fsCurrentPath));
    els.fsMkdirForm.addEventListener("submit", handleMkdirSubmit);
    els.fsSelectBtn.addEventListener("click", () => {
      els.fsModal.close("select");
    });

    els.fsModal.addEventListener("close", async () => {
      const choice = els.fsModal.returnValue;
      els.fsModal.returnValue = "";
      if (choice === "select" && state.fsCurrentPath) {
        els.outputDirInput.value = state.fsCurrentPath;
        updateTemplatePreview();
        await savePreferencesQuietly();
        await loadAudioFiles(state.fsCurrentPath);
        announce(`Carpeta seleccionada: ${state.fsCurrentPath}`);
      }
    });

    installDialogLightDismissFallback();
  }

  async function init() {
    bindEvents();
    updateBatchButtonLabel();
    await Promise.all([refreshHealth(), loadConfig()]);
    await Promise.all([loadAudioFiles(), loadCatalog()]);
    connectLiveSocket();
  }

  init();
})();
