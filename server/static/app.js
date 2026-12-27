(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  async function apiFetch(url, opts = {}) {
    const res = await fetch(url, opts);
    if (res.status === 401) {
      window.location.href = "/login";
      throw new Error("No autenticado");
    }
    return res;
  }

  let state = {
    config: {
      rotation: 0,
      flip_h: false,
      flip_v: false,
      preset: "lenscast",
      camera_base_url: "http://192.168.1.100:8080",
      stream_url: "http://192.168.1.100:8080/stream",
    },
    cameraOnline: false,
    streamActive: false,
    prevTlState: "idle",
    activeModal: null, // { type: 'timelapse'|'snapshot', item }
    toastTimer: null,
  };

  function showToast(msg, kind = "ok") {
    const el = $("toast");
    el.textContent = msg;
    el.className = `toast ${kind}`;
    el.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 3200);
  }

  function formatDuration(sec) {
    sec = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function applyTransform() {
    const img = $("live-stream");
    const rot = state.config.rotation || 0;
    const sx = state.config.flip_h ? -1 : 1;
    const sy = state.config.flip_v ? -1 : 1;
    img.style.transform = `rotate(${rot}deg) scale(${sx}, ${sy})`;
    $("rotate-label").textContent = `${rot}°`;
    $("btn-flip-h").classList.toggle("active", !!state.config.flip_h);
    $("btn-flip-v").classList.toggle("active", !!state.config.flip_v);
  }

  function connectStream(force = false) {
    const img = $("live-stream");
    if (!force && state.streamActive) return;
    state.streamActive = true;
    img.src = `/api/stream?t=${Date.now()}`;
  }

  function disconnectStream() {
    const img = $("live-stream");
    state.streamActive = false;
    img.hidden = true;
    img.removeAttribute("src");
    $("offline-overlay").hidden = false;
    $("stream-meta").hidden = true;
  }

  $("live-stream").addEventListener("load", () => {
    $("live-stream").hidden = false;
    $("offline-overlay").hidden = true;
    $("stream-meta").hidden = false;
  });

  $("live-stream").addEventListener("error", () => {
    disconnectStream();
  });

  function updatePresetUI(preset) {
    document.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.preset === preset);
    });
    $("custom-paths").hidden = preset !== "custom";
  }

  function updateIntervalChips(val) {
    document.querySelectorAll("[data-interval]").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.dataset.interval) === Number(val));
    });
  }

  async function loadConfig() {
    try {
      const res = await apiFetch("/api/config", { cache: "no-store" });
      if (!res.ok) return;
      const cfg = await res.json();
      state.config = cfg;
      $("cfg-url").value = cfg.camera_base_url || "";
      $("cfg-stream-path").value = cfg.stream_path || "/stream";
      $("cfg-snapshot-path").value = cfg.snapshot_path || "/snapshot";
      $("cfg-user").value = cfg.auth_user || "";
      $("cfg-pass").value = "";
      $("cfg-pass").placeholder = cfg.has_auth_pass ? "Guardada (deja vacío para mantener)" : "Sin contraseña";
      $("tl-interval").value = cfg.default_interval || 5;
      $("tl-fps").value = String(cfg.default_fps || 24);
      $("lenscast-link").href = cfg.ui_url || cfg.camera_base_url;
      $("offline-url").textContent = cfg.stream_url || "";
      updatePresetUI(cfg.preset || "lenscast");
      updateIntervalChips(cfg.default_interval || 5);
      applyTransform();
    } catch (_) {
      // silent retry on status poll
    }
  }

  async function savePartialConfig(patch) {
    try {
      const res = await apiFetch("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const data = await res.json();
      if (data.ok && data.config) {
        state.config = data.config;
        applyTransform();
      }
    } catch (_) {}
  }

  async function pollStatus() {
    try {
      const res = await apiFetch("/api/status", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();

      // Server health
      const pi = data.pi || {};
      $("pi-temp").textContent = pi.temp_c != null ? `${pi.temp_c} °C` : "-- °C";
      $("pi-ram").textContent = pi.ram_avail_mb != null ? `RAM libre ${pi.ram_avail_mb} MB` : "RAM --";
      $("pi-disk").textContent = pi.disk_free_gb != null ? `Disco ${pi.disk_free_gb} GB` : "Disco --";

      // Camera status
      const cam = data.camera || {};
      const badge = $("cam-badge");
      $("lenscast-link").href = cam.ui_url || state.config.camera_base_url;
      $("offline-url").textContent = cam.stream_url || state.config.stream_url;

      if (cam.online) {
        badge.className = "status-badge online";
        $("cam-badge-text").textContent = `En línea (${cam.latency_ms ?? 0} ms)`;
        $("stream-latency").textContent = `${cam.latency_ms ?? 0} ms`;
        if (!state.cameraOnline || !state.streamActive) {
          connectStream(true);
        }
        state.cameraOnline = true;
      } else {
        badge.className = "status-badge offline";
        $("cam-badge-text").textContent = "Esperando cámara";
        $("offline-detail").textContent = cam.last_error
          ? `${cam.last_error}. Abre LensCast en tu teléfono Android e inicia el servidor.`
          : "Abre LensCast en tu teléfono Android e inicia el servidor.";
        if (state.cameraOnline || state.streamActive) {
          disconnectStream();
        }
        state.cameraOnline = false;
      }

      // Timelapse state
      const tl = data.timelapse || {};
      const badgeTl = $("tl-badge");
      const isRec = tl.state === "recording";
      const isComp = tl.state === "compiling";

      $("btn-tl-start").hidden = isRec || isComp;
      $("btn-tl-stop").hidden = !isRec;
      $("tl-stats").hidden = !(isRec || isComp);
      $("rec-overlay").hidden = !isRec;

      if (isRec) {
        badgeTl.className = "chip recording";
        badgeTl.textContent = "Grabando";
        const dur = formatDuration(tl.elapsed_sec);
        $("rec-overlay-text").textContent = `REC · ${tl.frames_captured} fotos · ${dur}`;
        $("tl-frames").textContent = tl.frames_captured;
        $("tl-elapsed").textContent = dur;
        $("tl-est-len").textContent = `${(tl.frames_captured / Math.max(1, tl.fps)).toFixed(1)} s`;
      } else if (isComp) {
        badgeTl.className = "chip compiling";
        badgeTl.textContent = "Compilando…";
        $("tl-frames").textContent = tl.frames_captured;
        $("tl-est-len").textContent = `${(tl.frames_captured / Math.max(1, tl.fps)).toFixed(1)} s`;
      } else {
        badgeTl.className = "chip";
        badgeTl.textContent = "En espera";
      }

      const msgEl = $("tl-message");
      if (tl.last_message) {
        msgEl.textContent = tl.last_message;
        msgEl.hidden = false;
      } else {
        msgEl.hidden = true;
      }

      const errEl = $("tl-error");
      if (tl.last_error) {
        errEl.textContent = tl.last_error;
        errEl.hidden = false;
      } else {
        errEl.hidden = true;
      }

      // Refresh gallery automatically when compilation finishes
      if (state.prevTlState === "compiling" && tl.state === "idle") {
        loadGallery();
        if (tl.last_video && !tl.last_error) {
          showToast(`Timelapse listo: ${tl.last_video}`, "ok");
        }
      }
      state.prevTlState = tl.state;
    } catch (_) {
      // ignore transient network errors
    }
  }

  async function testCamera(payload = null, feedbackEl = null) {
    if (feedbackEl) {
      feedbackEl.className = "status-note warn";
      feedbackEl.textContent = "Probando conexión…";
      feedbackEl.hidden = false;
    }
    try {
      const res = await apiFetch("/api/camera/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {}),
      });
      const data = await res.json();
      if (data.ok) {
        const msg = `Conectada (${data.latency_ms} ms · ${data.size_kb} KB)`;
        if (feedbackEl) {
          feedbackEl.className = "status-note";
          feedbackEl.textContent = msg;
        }
        showToast(msg, "ok");
        connectStream(true);
      } else {
        const msg = data.error || "No se pudo conectar a la cámara";
        if (feedbackEl) {
          feedbackEl.className = "status-note error";
          feedbackEl.textContent = msg;
        }
        showToast(msg, "error");
      }
      pollStatus();
    } catch (_) {
      showToast("Error al contactar el servidor local", "error");
    }
  }

  // Toolbar controls
  $("btn-capture").addEventListener("click", async () => {
    const btn = $("btn-capture");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/capture", { method: "POST" });
      const data = await res.json();
      if (data.ok) {
        showToast(`Captura guardada: ${data.name}`, "ok");
        loadGallery();
      } else {
        showToast(data.error || "No se pudo capturar la foto", "error");
      }
    } catch (_) {
      showToast("Error de red al capturar", "error");
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-rotate").addEventListener("click", () => {
    const next = ((state.config.rotation || 0) + 90) % 360;
    state.config.rotation = next;
    applyTransform();
    savePartialConfig({ rotation: next });
  });

  $("btn-flip-h").addEventListener("click", () => {
    const next = !state.config.flip_h;
    state.config.flip_h = next;
    applyTransform();
    savePartialConfig({ flip_h: next });
  });

  $("btn-flip-v").addEventListener("click", () => {
    const next = !state.config.flip_v;
    state.config.flip_v = next;
    applyTransform();
    savePartialConfig({ flip_v: next });
  });

  $("btn-reconnect").addEventListener("click", () => connectStream(true));
  $("btn-overlay-reconnect").addEventListener("click", () => connectStream(true));
  $("btn-overlay-test").addEventListener("click", () => testCamera(null, null));

  $("btn-fullscreen").addEventListener("click", () => {
    const vp = $("viewport");
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    } else if (vp.requestFullscreen) {
      vp.requestFullscreen().catch(() => {});
    }
  });

  // Timelapse controls
  document.querySelectorAll("[data-interval]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("tl-interval").value = btn.dataset.interval;
      updateIntervalChips(btn.dataset.interval);
    });
  });
  $("tl-interval").addEventListener("input", (e) => updateIntervalChips(e.target.value));

  $("btn-tl-start").addEventListener("click", async () => {
    const btn = $("btn-tl-start");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/timelapse/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: $("tl-name").value.trim(),
          interval_sec: Number($("tl-interval").value) || 5,
          fps: Number($("tl-fps").value) || 24,
        }),
      });
      const data = await res.json();
      if (data.ok) {
        showToast("Timelapse iniciado", "ok");
        pollStatus();
      } else {
        showToast(data.error || "No se pudo iniciar", "error");
      }
    } catch (_) {
      showToast("Error de red al iniciar timelapse", "error");
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-tl-stop").addEventListener("click", async () => {
    const btn = $("btn-tl-stop");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/timelapse/stop", { method: "POST" });
      const data = await res.json();
      if (data.ok) {
        showToast("Deteniendo captura y compilando MP4…", "ok");
        pollStatus();
      } else {
        showToast(data.error || "No se pudo detener", "error");
      }
    } catch (_) {
      showToast("Error de red al detener timelapse", "error");
    } finally {
      btn.disabled = false;
    }
  });

  // Camera config controls
  function readConfigForm() {
    const activePreset = document.querySelector("[data-preset].active");
    const preset = activePreset ? activePreset.dataset.preset : "lenscast";
    return {
      camera_base_url: $("cfg-url").value.trim(),
      preset,
      stream_path: $("cfg-stream-path").value.trim() || "/stream",
      snapshot_path: $("cfg-snapshot-path").value.trim() || "/snapshot",
      auth_user: $("cfg-user").value.trim(),
      auth_pass: $("cfg-pass").value,
      default_interval: Number($("tl-interval").value) || 5,
      default_fps: Number($("tl-fps").value) || 24,
    };
  }

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.preset;
      updatePresetUI(p);
      if (p === "lenscast") {
        $("cfg-stream-path").value = "/stream";
        $("cfg-snapshot-path").value = "/snapshot";
      } else if (p === "ipwebcam") {
        $("cfg-stream-path").value = "/video";
        $("cfg-snapshot-path").value = "/shot.jpg";
      }
    });
  });

  $("btn-cfg-test").addEventListener("click", () => testCamera(readConfigForm(), $("cfg-feedback")));

  $("btn-cfg-save").addEventListener("click", async () => {
    const fb = $("cfg-feedback");
    try {
      const res = await apiFetch("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(readConfigForm()),
      });
      const data = await res.json();
      if (!data.ok) {
        fb.className = "status-note error";
        fb.textContent = data.error || "Error al guardar";
        fb.hidden = false;
        return;
      }
      state.config = data.config;
      $("cfg-pass").value = "";
      $("cfg-pass").placeholder = data.config.has_auth_pass ? "Guardada (deja vacío para mantener)" : "Sin contraseña";
      $("lenscast-link").href = data.config.ui_url;
      $("offline-url").textContent = data.config.stream_url;
      fb.className = data.camera.online ? "status-note" : "status-note warn";
      fb.textContent = data.camera.online
        ? `Guardado · Cámara en línea (${data.camera.latency_ms} ms)`
        : `Guardado · Esperando señal (${data.camera.last_error})`;
      fb.hidden = false;
      showToast("Configuración guardada", "ok");
      if (data.camera.online) connectStream(true);
      pollStatus();
    } catch (_) {
      fb.className = "status-note error";
      fb.textContent = "Error de red al guardar";
      fb.hidden = false;
    }
  });

  // Gallery
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      const target = tab.dataset.tab;
      document.querySelectorAll(".tab").forEach((t) => {
        const active = t.dataset.tab === target;
        t.classList.toggle("active", active);
        t.setAttribute("aria-selected", String(active));
      });
      $("panel-timelapses").hidden = target !== "timelapses";
      $("panel-snapshots").hidden = target !== "snapshots";
    });
  });

  $("btn-refresh-gallery").addEventListener("click", loadGallery);

  function renderTimelapses(items) {
    $("count-timelapses").textContent = items.length;
    const panel = $("panel-timelapses");
    panel.innerHTML = "";
    if (!items.length) {
      panel.innerHTML = '<div class="empty-state">Todavía no hay timelapses compilados. Inicia uno desde el panel derecho.</div>';
      return;
    }
    items.forEach((item) => {
      const card = document.createElement("div");
      card.className = "media-card";
      card.innerHTML = `
        <div class="media-thumb" title="Reproducir">
          <div class="play-badge">
            <svg viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>
          </div>
        </div>
        <div class="media-info">
          <div class="media-name"></div>
          <div class="media-meta"></div>
        </div>
        <div class="media-actions">
          <a class="btn btn-ghost" download>Descargar</a>
          <button type="button" class="btn btn-danger">Borrar</button>
        </div>
      `;
      card.querySelector(".media-name").textContent = item.name;
      card.querySelector(".media-meta").textContent = `${item.size_mb} MB · ${item.created_at}`;
      card.querySelector(".media-thumb").addEventListener("click", () => openModal("timelapse", item));
      const dl = card.querySelector("a");
      dl.href = item.download_url;
      dl.setAttribute("download", item.name);
      card.querySelector("button").addEventListener("click", () => deleteMedia("timelapse", item));
      panel.appendChild(card);
    });
  }

  function renderSnapshots(items) {
    $("count-snapshots").textContent = items.length;
    const panel = $("panel-snapshots");
    panel.innerHTML = "";
    if (!items.length) {
      panel.innerHTML = '<div class="empty-state">Todavía no hay capturas guardadas. Usa «Capturar foto» cuando la cámara esté en línea.</div>';
      return;
    }
    items.forEach((item) => {
      const card = document.createElement("div");
      card.className = "media-card";
      card.innerHTML = `
        <div class="media-thumb" title="Ver captura">
          <img loading="lazy" alt="">
        </div>
        <div class="media-info">
          <div class="media-name"></div>
          <div class="media-meta"></div>
        </div>
        <div class="media-actions">
          <a class="btn btn-ghost" download>Descargar</a>
          <button type="button" class="btn btn-danger">Borrar</button>
        </div>
      `;
      const img = card.querySelector("img");
      img.src = item.url;
      img.alt = item.name;
      card.querySelector(".media-name").textContent = item.name;
      card.querySelector(".media-meta").textContent = `${item.size_kb} KB · ${item.created_at}`;
      card.querySelector(".media-thumb").addEventListener("click", () => openModal("snapshot", item));
      const dl = card.querySelector("a");
      dl.href = item.download_url;
      dl.setAttribute("download", item.name);
      card.querySelector("button").addEventListener("click", () => deleteMedia("snapshot", item));
      panel.appendChild(card);
    });
  }

  async function loadGallery() {
    try {
      const [tlRes, snRes] = await Promise.all([
        apiFetch("/api/timelapses", { cache: "no-store" }),
        apiFetch("/api/snapshots", { cache: "no-store" }),
      ]);
      if (tlRes.ok) {
        const d = await tlRes.json();
        renderTimelapses(d.items || []);
      }
      if (snRes.ok) {
        const d = await snRes.json();
        renderSnapshots(d.items || []);
      }
    } catch (_) {}
  }

  async function deleteMedia(type, item) {
    const label = type === "timelapse" ? "timelapse" : "captura";
    if (!window.confirm(`¿Eliminar ${label} «${item.name}»?`)) return;
    const endpoint = type === "timelapse" ? `/api/timelapses/${encodeURIComponent(item.name)}` : `/api/snapshots/${encodeURIComponent(item.name)}`;
    try {
      const res = await apiFetch(endpoint, { method: "DELETE" });
      if (res.ok) {
        showToast("Archivo eliminado", "ok");
        closeModal();
        loadGallery();
      } else {
        showToast("No se pudo eliminar el archivo", "error");
      }
    } catch (_) {
      showToast("Error de red al eliminar", "error");
    }
  }

  function openModal(type, item) {
    state.activeModal = { type, item };
    $("modal-title").textContent = item.name;
    $("modal-download").href = item.download_url;
    $("modal-download").setAttribute("download", item.name);
    const body = $("modal-body");
    body.innerHTML = "";
    if (type === "timelapse") {
      const v = document.createElement("video");
      v.src = item.url;
      v.controls = true;
      v.autoplay = true;
      v.playsInline = true;
      body.appendChild(v);
    } else {
      const img = document.createElement("img");
      img.src = item.url;
      img.alt = item.name;
      body.appendChild(img);
    }
    $("modal").hidden = false;
  }

  function closeModal() {
    $("modal").hidden = true;
    $("modal-body").innerHTML = "";
    state.activeModal = null;
  }

  $("modal-close").addEventListener("click", closeModal);
  $("modal-backdrop").addEventListener("click", closeModal);
  $("modal-delete").addEventListener("click", () => {
    if (state.activeModal) deleteMedia(state.activeModal.type, state.activeModal.item);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("modal").hidden) closeModal();
  });

  // Boot
  (async () => {
    await loadConfig();
    await loadGallery();
    await pollStatus();
    setInterval(pollStatus, 2500);
  })();
})();
