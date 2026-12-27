#!/usr/bin/env python3
"""3D Printer Cam - Lightweight local web monitor & timelapse server for Linux / Raspberry Pi."""

import os
import re
import ssl
import sys
import hmac
import json
import time
import shutil
import getpass
import secrets
import argparse
import threading
import subprocess
from datetime import datetime, timedelta
from urllib.parse import urlparse

import requests
from werkzeug.security import check_password_hash, generate_password_hash
from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    stream_with_context,
    url_for,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
SNAPSHOTS_DIR = os.path.join(DATA_DIR, "snapshots")
TIMELAPSES_DIR = os.path.join(DATA_DIR, "timelapses")
TMP_DIR = os.path.join(DATA_DIR, "tmp")
CERTS_DIR = os.path.join(DATA_DIR, "certs")
CERT_PATH = os.path.join(CERTS_DIR, "cert.pem")
KEY_PATH = os.path.join(CERTS_DIR, "key.pem")
AUTH_PATH = os.path.join(DATA_DIR, "auth.json")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")

for _d in (DATA_DIR, SNAPSHOTS_DIR, TIMELAPSES_DIR, TMP_DIR, CERTS_DIR):
    os.makedirs(_d, exist_ok=True)

PRESETS = {
    "lenscast": {"stream_path": "/stream", "snapshot_path": "/snapshot"},
    "ipwebcam": {"stream_path": "/video", "snapshot_path": "/shot.jpg"},
}

DEFAULT_CONFIG = {
    "camera_base_url": "http://192.168.1.100:8080",
    "preset": "lenscast",
    "stream_path": "/stream",
    "snapshot_path": "/snapshot",
    "auth_user": "",
    "auth_pass": "",
    "default_interval": 5,
    "default_fps": 24,
    "rotation": 0,
    "flip_h": False,
    "flip_v": False,
}

SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
SAFE_NAME_CLEAN_RE = re.compile(r"[^A-Za-z0-9_-]+")

app = Flask(__name__)

_auth_lock = threading.Lock()
_login_attempts_lock = threading.Lock()
_login_attempts = {}  # ip -> [timestamps]
LOGIN_MAX_ATTEMPTS = 8
LOGIN_WINDOW_SEC = 300


def _write_auth_config(data: dict) -> None:
    tmp_path = AUTH_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, AUTH_PATH)


def load_auth_config() -> dict:
    with _auth_lock:
        data = {}
        if os.path.exists(AUTH_PATH):
            try:
                with open(AUTH_PATH, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, json.JSONDecodeError):
                data = {}
        if not data.get("secret_key"):
            data["secret_key"] = secrets.token_hex(32)
            _write_auth_config(data)
        return data


def set_credentials(username: str, password: str) -> None:
    username = (username or "").strip()
    if not username:
        raise ValueError("El nombre de usuario no puede estar vacío.")
    if len(password) < 6:
        raise ValueError("La contraseña debe tener al menos 6 caracteres.")
    with _auth_lock:
        data = {}
        if os.path.exists(AUTH_PATH):
            try:
                with open(AUTH_PATH, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, json.JSONDecodeError):
                data = {}
        data["username"] = username
        data["password_hash"] = generate_password_hash(password, method="pbkdf2:sha256")
        if not data.get("secret_key"):
            data["secret_key"] = secrets.token_hex(32)
        _write_auth_config(data)


_AUTH = load_auth_config()
app.secret_key = _AUTH["secret_key"]
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.path.exists(CERT_PATH) and os.path.exists(KEY_PATH),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)


def _prune_attempts(ip: str, now: float) -> list:
    hits = [t for t in _login_attempts.get(ip, []) if now - t < LOGIN_WINDOW_SEC]
    if hits:
        _login_attempts[ip] = hits
    else:
        _login_attempts.pop(ip, None)
    return hits


def _is_rate_limited(ip: str) -> bool:
    now = time.monotonic()
    with _login_attempts_lock:
        return len(_prune_attempts(ip, now)) >= LOGIN_MAX_ATTEMPTS


def _record_failed_login(ip: str) -> None:
    now = time.monotonic()
    with _login_attempts_lock:
        hits = _prune_attempts(ip, now)
        hits.append(now)
        _login_attempts[ip] = hits


def _clear_failed_logins(ip: str) -> None:
    with _login_attempts_lock:
        _login_attempts.pop(ip, None)


def _ensure_csrf_token() -> str:
    tok = session.get("csrf_token")
    if not tok:
        tok = secrets.token_hex(16)
        session["csrf_token"] = tok
    return tok


def _get_client_ip() -> str:
    return request.remote_addr or "unknown"


@app.after_request
def add_security_headers(resp: Response) -> Response:
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.is_secure:
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return resp


@app.before_request
def require_auth():
    if request.endpoint == "login":
        return None
    if request.endpoint == "static" and request.view_args and request.view_args.get("filename") == "style.css":
        return None
    if session.get("user"):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "No autenticado"}), 401
    return redirect(url_for("login"))


_config_lock = threading.Lock()
_cam_cache_lock = threading.Lock()
_cam_cache = {
    "ts": 0.0,
    "online": False,
    "latency_ms": None,
    "last_error": "Aún no verificado",
}

_tl_lock = threading.Lock()
_tl_stop_event = threading.Event()
_tl_state = {
    "state": "idle",  # idle | recording | compiling
    "job_id": None,
    "name": "",
    "frames_captured": 0,
    "failed_frames": 0,
    "interval_sec": 5,
    "fps": 24,
    "started_at": None,
    "last_video": None,
    "last_message": "",
    "last_error": "",
}


def load_config() -> dict:
    with _config_lock:
        cfg = dict(DEFAULT_CONFIG)
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                if isinstance(saved, dict):
                    cfg.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG})
            except (OSError, json.JSONDecodeError):
                pass
        return cfg


def save_config(cfg: dict) -> None:
    tmp_path = CONFIG_PATH + ".tmp"
    with _config_lock:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, CONFIG_PATH)


def normalize_url(raw: str) -> str:
    url = (raw or "").strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("La URL de la cámara debe empezar por http:// o https://")
    return url


def normalize_path(raw: str, fallback: str) -> str:
    p = (raw or "").strip() or fallback
    if not p.startswith("/"):
        p = "/" + p
    return p


def build_urls(cfg: dict) -> dict:
    base = cfg["camera_base_url"].rstrip("/")
    return {
        "ui_url": base + "/",
        "stream_url": base + cfg["stream_path"],
        "snapshot_url": base + cfg["snapshot_path"],
    }


def get_auth(cfg: dict):
    user = cfg.get("auth_user") or ""
    pwd = cfg.get("auth_pass") or ""
    if user:
        return (user, pwd)
    return None


def is_valid_jpeg(data: bytes) -> bool:
    return bool(data) and len(data) > 64 and data[:2] == b"\xff\xd8"


def check_camera_now(cfg: dict = None) -> dict:
    if cfg is None:
        cfg = load_config()
    urls = build_urls(cfg)
    t0 = time.monotonic()
    online = False
    latency_ms = None
    size_kb = None
    last_error = ""
    try:
        resp = requests.get(
            urls["snapshot_url"],
            auth=get_auth(cfg),
            timeout=(2.5, 4.0),
            headers={"Cache-Control": "no-cache"},
        )
        try:
            latency_ms = int((time.monotonic() - t0) * 1000)
            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code}"
            elif not is_valid_jpeg(resp.content):
                last_error = "Respuesta no válida (no es JPEG)"
            else:
                online = True
                size_kb = round(len(resp.content) / 1024.0, 1)
        finally:
            resp.close()
    except requests.exceptions.ConnectTimeout:
        last_error = "Tiempo de espera agotado"
    except requests.exceptions.ConnectionError:
        last_error = "Sin conexión con la cámara"
    except requests.exceptions.ReadTimeout:
        last_error = "La cámara tardó demasiado en responder"
    except requests.RequestException as exc:
        last_error = str(exc)[:120]

    result = {
        "online": online,
        "latency_ms": latency_ms,
        "size_kb": size_kb,
        "last_error": last_error,
        **urls,
    }
    with _cam_cache_lock:
        _cam_cache.update(
            {
                "ts": time.monotonic(),
                "online": online,
                "latency_ms": latency_ms,
                "last_error": last_error,
            }
        )
    return result


def get_cached_camera_status(cfg: dict) -> dict:
    with _cam_cache_lock:
        age = time.monotonic() - _cam_cache["ts"]
        cached = dict(_cam_cache)
    if age > 4.0:
        return check_camera_now(cfg)
    urls = build_urls(cfg)
    return {
        "online": cached["online"],
        "latency_ms": cached["latency_ms"],
        "last_error": cached["last_error"],
        **urls,
    }


def get_server_health() -> dict:
    temp_c = None
    try:
        with open("/sys/class/thermal/thermal_zone0/temp", "r", encoding="utf-8") as fh:
            temp_c = round(int(fh.read().strip()) / 1000.0, 1)
    except OSError:
        pass

    mem_total = mem_avail = mem_used = None
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2:
                    info[parts[0].rstrip(":")] = int(parts[1])
        if "MemTotal" in info and "MemAvailable" in info:
            mem_total = round(info["MemTotal"] / 1024.0)
            mem_avail = round(info["MemAvailable"] / 1024.0)
            mem_used = mem_total - mem_avail
    except OSError:
        pass

    disk = shutil.disk_usage(DATA_DIR)
    load1 = round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else 0.0

    return {
        "temp_c": temp_c,
        "ram_used_mb": mem_used,
        "ram_avail_mb": mem_avail,
        "ram_total_mb": mem_total,
        "disk_free_gb": round(disk.free / (1024 ** 3), 1),
        "disk_total_gb": round(disk.total / (1024 ** 3), 1),
        "load1": load1,
    }


def sanitize_filename(name: str, expected_ext: str) -> str:
    base = os.path.basename(name or "")
    if not base or base in (".", "..") or not SAFE_FILENAME_RE.match(base):
        abort(400, description="Nombre de archivo no válido")
    if not base.lower().endswith(expected_ext):
        abort(400, description="Extensión no permitida")
    return base


def list_media(directory: str, ext: str, route_prefix: str) -> list:
    items = []
    if not os.path.isdir(directory):
        return items
    for fname in os.listdir(directory):
        if not fname.lower().endswith(ext) or not SAFE_FILENAME_RE.match(fname):
            continue
        full = os.path.join(directory, fname)
        if not os.path.isfile(full):
            continue
        st = os.stat(full)
        items.append(
            {
                "name": fname,
                "size_bytes": st.st_size,
                "size_mb": round(st.st_size / (1024 * 1024), 2),
                "size_kb": round(st.st_size / 1024, 1),
                "mtime": st.st_mtime,
                "created_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "url": f"{route_prefix}/{fname}",
                "download_url": f"{route_prefix}/{fname}?download=1",
            }
        )
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def public_config(cfg: dict) -> dict:
    return {
        "camera_base_url": cfg["camera_base_url"],
        "preset": cfg["preset"],
        "stream_path": cfg["stream_path"],
        "snapshot_path": cfg["snapshot_path"],
        "auth_user": cfg["auth_user"],
        "has_auth_pass": bool(cfg.get("auth_pass")),
        "default_interval": cfg["default_interval"],
        "default_fps": cfg["default_fps"],
        "rotation": cfg["rotation"],
        "flip_h": cfg["flip_h"],
        "flip_v": cfg["flip_v"],
        **build_urls(cfg),
    }


def _compile_timelapse(job_id: str, out_name: str, fps: int, tmp_job_dir: str) -> None:
    pattern = os.path.join(tmp_job_dir, "frame_%06d.jpg")
    out_path = os.path.join(TIMELAPSES_DIR, out_name)
    cmd = [
        "nice",
        "-n",
        "19",
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-framerate",
        str(fps),
        "-i",
        pattern,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-threads",
        "2",
        out_path,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0:
            err = (proc.stderr or "Error desconocido en ffmpeg").strip()[-240:]
            with _tl_lock:
                _tl_state["state"] = "idle"
                _tl_state["last_error"] = f"Error al compilar timelapse: {err}"
                _tl_state["last_message"] = ""
            return
        shutil.rmtree(tmp_job_dir, ignore_errors=True)
        with _tl_lock:
            _tl_state["state"] = "idle"
            _tl_state["last_video"] = out_name
            _tl_state["last_error"] = ""
            _tl_state["last_message"] = f"Timelapse listo: {out_name}"
    except subprocess.TimeoutExpired:
        with _tl_lock:
            _tl_state["state"] = "idle"
            _tl_state["last_error"] = "Tiempo de espera agotado al compilar el video"
    except Exception as exc:
        with _tl_lock:
            _tl_state["state"] = "idle"
            _tl_state["last_error"] = f"Error interno al compilar: {str(exc)[:180]}"


def _timelapse_loop(job_id: str, out_name: str, interval_sec: int, fps: int) -> None:
    tmp_job_dir = os.path.join(TMP_DIR, job_id)
    os.makedirs(tmp_job_dir, exist_ok=True)
    frame_idx = 0

    while not _tl_stop_event.is_set():
        cycle_start = time.monotonic()
        cfg = load_config()
        urls = build_urls(cfg)
        try:
            resp = requests.get(
                urls["snapshot_url"],
                auth=get_auth(cfg),
                timeout=(3.0, 6.0),
                headers={"Cache-Control": "no-cache"},
            )
            try:
                if resp.status_code == 200 and is_valid_jpeg(resp.content):
                    frame_idx += 1
                    fpath = os.path.join(tmp_job_dir, f"frame_{frame_idx:06d}.jpg")
                    with open(fpath, "wb") as fh:
                        fh.write(resp.content)
                    with _tl_lock:
                        _tl_state["frames_captured"] = frame_idx
                        _tl_state["last_error"] = ""
                else:
                    with _tl_lock:
                        _tl_state["failed_frames"] += 1
            finally:
                resp.close()
        except requests.RequestException:
            with _tl_lock:
                _tl_state["failed_frames"] += 1

        elapsed = time.monotonic() - cycle_start
        wait_time = max(0.2, interval_sec - elapsed)
        _tl_stop_event.wait(wait_time)

    # Recording stopped; check frames
    if frame_idx < 2:
        shutil.rmtree(tmp_job_dir, ignore_errors=True)
        with _tl_lock:
            _tl_state["state"] = "idle"
            _tl_state["last_message"] = "Timelapse cancelado (menos de 2 fotogramas capturados)."
            _tl_state["last_error"] = ""
        return

    with _tl_lock:
        _tl_state["state"] = "compiling"
        _tl_state["last_message"] = f"Compilando {frame_idx} fotogramas en {out_name}…"
        _tl_state["last_error"] = ""

    _compile_timelapse(job_id, out_name, fps, tmp_job_dir)


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user"):
        return redirect(url_for("index"))

    error = ""
    status_code = 200
    ip = _get_client_ip()

    if request.method == "POST":
        if _is_rate_limited(ip):
            error = "Demasiados intentos fallidos. Espera 5 minutos."
            status_code = 429
        else:
            expected_csrf = session.get("csrf_token", "")
            sent_csrf = request.form.get("csrf_token", "")
            if not expected_csrf or not hmac.compare_digest(expected_csrf, sent_csrf):
                error = "Sesión expirada. Intenta nuevamente."
                status_code = 400
            else:
                auth = load_auth_config()
                username = (request.form.get("username") or "").strip()
                password = request.form.get("password") or ""
                expected_user = auth.get("username") or ""
                pwd_hash = auth.get("password_hash") or ""
                user_ok = bool(expected_user) and hmac.compare_digest(username, expected_user)
                pwd_ok = bool(pwd_hash) and check_password_hash(pwd_hash, password)
                if user_ok and pwd_ok:
                    _clear_failed_logins(ip)
                    remember = bool(request.form.get("remember"))
                    session.clear()
                    session["user"] = username
                    session["csrf_token"] = secrets.token_hex(16)
                    session.permanent = remember
                    return redirect(url_for("index"))
                _record_failed_login(ip)
                error = "Usuario o contraseña incorrectos."
                status_code = 401

    csrf_token = _ensure_csrf_token()
    return render_template("login.html", error=error, csrf_token=csrf_token), status_code


@app.route("/logout", methods=["POST"])
def logout():
    expected_csrf = session.get("csrf_token", "")
    sent_csrf = request.form.get("csrf_token", "")
    if expected_csrf and hmac.compare_digest(expected_csrf, sent_csrf):
        session.clear()
    return redirect(url_for("login"))


@app.route("/")
def index():
    return render_template(
        "index.html",
        csrf_token=_ensure_csrf_token(),
        current_user=session.get("user", ""),
    )


@app.route("/api/config", methods=["GET"])
def api_get_config():
    return jsonify(public_config(load_config()))


@app.route("/api/config", methods=["POST"])
def api_save_config():
    payload = request.get_json(silent=True) or {}
    cfg = load_config()
    try:
        if "camera_base_url" in payload:
            cfg["camera_base_url"] = normalize_url(payload["camera_base_url"])

        preset = str(payload.get("preset", cfg["preset"])).strip().lower()
        if preset in PRESETS:
            cfg["preset"] = preset
            cfg["stream_path"] = PRESETS[preset]["stream_path"]
            cfg["snapshot_path"] = PRESETS[preset]["snapshot_path"]
        elif preset == "custom":
            cfg["preset"] = "custom"
            cfg["stream_path"] = normalize_path(payload.get("stream_path", cfg["stream_path"]), "/stream")
            cfg["snapshot_path"] = normalize_path(payload.get("snapshot_path", cfg["snapshot_path"]), "/snapshot")
        else:
            raise ValueError("Preset no válido")

        if "auth_user" in payload:
            cfg["auth_user"] = str(payload["auth_user"]).strip()
        if payload.get("clear_auth_pass"):
            cfg["auth_pass"] = ""
        elif "auth_pass" in payload and str(payload["auth_pass"]) != "":
            cfg["auth_pass"] = str(payload["auth_pass"])

        if "default_interval" in payload:
            iv = int(payload["default_interval"])
            if not (1 <= iv <= 3600):
                raise ValueError("El intervalo debe estar entre 1 y 3600 segundos")
            cfg["default_interval"] = iv

        if "default_fps" in payload:
            fps = int(payload["default_fps"])
            if not (1 <= fps <= 60):
                raise ValueError("FPS debe estar entre 1 y 60")
            cfg["default_fps"] = fps

        if "rotation" in payload:
            rot = int(payload["rotation"]) % 360
            if rot not in (0, 90, 180, 270):
                raise ValueError("Rotación inválida")
            cfg["rotation"] = rot

        if "flip_h" in payload:
            cfg["flip_h"] = bool(payload["flip_h"])
        if "flip_v" in payload:
            cfg["flip_v"] = bool(payload["flip_v"])
    except (ValueError, TypeError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    save_config(cfg)
    cam = check_camera_now(cfg)
    return jsonify({"ok": True, "config": public_config(cfg), "camera": cam})


@app.route("/api/camera/test", methods=["POST"])
def api_camera_test():
    payload = request.get_json(silent=True) or {}
    cfg = load_config()
    if payload.get("camera_base_url"):
        try:
            cfg["camera_base_url"] = normalize_url(payload["camera_base_url"])
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
    preset = str(payload.get("preset", cfg["preset"])).strip().lower()
    if preset in PRESETS:
        cfg["stream_path"] = PRESETS[preset]["stream_path"]
        cfg["snapshot_path"] = PRESETS[preset]["snapshot_path"]
    elif preset == "custom":
        if "stream_path" in payload:
            cfg["stream_path"] = normalize_path(payload["stream_path"], "/stream")
        if "snapshot_path" in payload:
            cfg["snapshot_path"] = normalize_path(payload["snapshot_path"], "/snapshot")
    if "auth_user" in payload:
        cfg["auth_user"] = str(payload["auth_user"]).strip()
    if payload.get("auth_pass"):
        cfg["auth_pass"] = str(payload["auth_pass"])

    res = check_camera_now(cfg)
    return jsonify(
        {
            "ok": res["online"],
            "latency_ms": res["latency_ms"],
            "size_kb": res.get("size_kb"),
            "error": res["last_error"],
            "snapshot_url": res["snapshot_url"],
            "stream_url": res["stream_url"],
        }
    )


@app.route("/api/status", methods=["GET"])
def api_status():
    cfg = load_config()
    cam = get_cached_camera_status(cfg)
    with _tl_lock:
        tl = dict(_tl_state)
    if tl["state"] == "recording" and tl["started_at"]:
        tl["elapsed_sec"] = int(time.time() - tl["started_at"])
    else:
        tl["elapsed_sec"] = 0
    return jsonify(
        {
            "pi": get_server_health(),
            "camera": cam,
            "timelapse": tl,
        }
    )


@app.route("/api/stream", methods=["GET"])
def api_stream():
    cfg = load_config()
    urls = build_urls(cfg)
    try:
        upstream = requests.get(
            urls["stream_url"],
            auth=get_auth(cfg),
            stream=True,
            timeout=(3.0, 12.0),
            headers={"Cache-Control": "no-cache"},
        )
    except requests.RequestException as exc:
        return jsonify({"ok": False, "error": f"Cámara no disponible: {str(exc)[:100]}"}), 503

    if upstream.status_code != 200:
        status_code = upstream.status_code
        upstream.close()
        return jsonify({"ok": False, "error": f"Error HTTP {status_code} de la cámara"}), 503

    content_type = upstream.headers.get("Content-Type", "multipart/x-mixed-replace; boundary=frame")

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=16384):
                if chunk:
                    yield chunk
        except (requests.RequestException, GeneratorExit, BrokenPipeError, ConnectionResetError):
            pass
        finally:
            upstream.close()

    headers = {
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "Pragma": "no-cache",
    }
    return Response(stream_with_context(generate()), content_type=content_type, headers=headers)


@app.route("/api/snapshot", methods=["GET"])
def api_snapshot():
    cfg = load_config()
    urls = build_urls(cfg)
    try:
        resp = requests.get(
            urls["snapshot_url"],
            auth=get_auth(cfg),
            timeout=(3.0, 6.0),
            headers={"Cache-Control": "no-cache"},
        )
        try:
            if resp.status_code != 200 or not is_valid_jpeg(resp.content):
                return jsonify({"ok": False, "error": "No se pudo obtener imagen JPEG válida"}), 503
            data = resp.content
        finally:
            resp.close()
    except requests.RequestException as exc:
        return jsonify({"ok": False, "error": str(exc)[:120]}), 503

    return Response(
        data,
        content_type="image/jpeg",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.route("/api/capture", methods=["POST"])
def api_capture():
    cfg = load_config()
    urls = build_urls(cfg)
    try:
        resp = requests.get(
            urls["snapshot_url"],
            auth=get_auth(cfg),
            timeout=(3.0, 6.0),
            headers={"Cache-Control": "no-cache"},
        )
        try:
            if resp.status_code != 200 or not is_valid_jpeg(resp.content):
                return jsonify({"ok": False, "error": "La cámara no devolvió un JPEG válido"}), 503
            data = resp.content
        finally:
            resp.close()
    except requests.RequestException as exc:
        return jsonify({"ok": False, "error": f"Sin conexión con la cámara: {str(exc)[:100]}"}), 503

    fname = f"captura_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
    fpath = os.path.join(SNAPSHOTS_DIR, fname)
    with open(fpath, "wb") as fh:
        fh.write(data)

    return jsonify(
        {
            "ok": True,
            "name": fname,
            "size_kb": round(len(data) / 1024.0, 1),
            "url": f"/api/snapshots/{fname}",
        }
    )


@app.route("/api/timelapse/start", methods=["POST"])
def api_timelapse_start():
    payload = request.get_json(silent=True) or {}
    cfg = load_config()
    try:
        interval_sec = int(payload.get("interval_sec", cfg["default_interval"]))
        fps = int(payload.get("fps", cfg["default_fps"]))
        if not (1 <= interval_sec <= 3600):
            raise ValueError("El intervalo debe estar entre 1 y 3600 s")
        if not (1 <= fps <= 60):
            raise ValueError("FPS debe estar entre 1 y 60")
    except (ValueError, TypeError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    raw_name = str(payload.get("name") or "").strip()
    clean_name = SAFE_NAME_CLEAN_RE.sub("_", raw_name).strip("_")[:48]
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    job_id = f"tl_{ts_tag}"
    out_name = f"{clean_name}_{ts_tag}.mp4" if clean_name else f"timelapse_{ts_tag}.mp4"

    with _tl_lock:
        if _tl_state["state"] != "idle":
            return jsonify({"ok": False, "error": "Ya hay un timelapse grabando o compilando"}), 409
        _tl_stop_event.clear()
        _tl_state.update(
            {
                "state": "recording",
                "job_id": job_id,
                "name": out_name,
                "frames_captured": 0,
                "failed_frames": 0,
                "interval_sec": interval_sec,
                "fps": fps,
                "started_at": time.time(),
                "last_message": f"Grabando fotogramas cada {interval_sec} s…",
                "last_error": "",
            }
        )

    t = threading.Thread(
        target=_timelapse_loop,
        args=(job_id, out_name, interval_sec, fps),
        daemon=True,
    )
    t.start()
    return jsonify({"ok": True, "timelapse": dict(_tl_state)})


@app.route("/api/timelapse/stop", methods=["POST"])
def api_timelapse_stop():
    with _tl_lock:
        if _tl_state["state"] != "recording":
            return jsonify({"ok": False, "error": "No hay ningún timelapse en grabación"}), 409
        _tl_stop_event.set()
        _tl_state["last_message"] = "Deteniendo captura y preparando compilación…"
    return jsonify({"ok": True})


@app.route("/api/timelapses", methods=["GET"])
def api_list_timelapses():
    return jsonify({"items": list_media(TIMELAPSES_DIR, ".mp4", "/api/timelapses")})


@app.route("/api/timelapses/<name>", methods=["GET"])
def api_get_timelapse(name: str):
    fname = sanitize_filename(name, ".mp4")
    as_att = request.args.get("download") == "1"
    return send_from_directory(
        TIMELAPSES_DIR,
        fname,
        mimetype="video/mp4",
        as_attachment=as_att,
        conditional=True,
    )


@app.route("/api/timelapses/<name>", methods=["DELETE"])
def api_delete_timelapse(name: str):
    fname = sanitize_filename(name, ".mp4")
    fpath = os.path.join(TIMELAPSES_DIR, fname)
    if not os.path.isfile(fpath):
        return jsonify({"ok": False, "error": "Archivo no encontrado"}), 404
    os.remove(fpath)
    return jsonify({"ok": True})


@app.route("/api/snapshots", methods=["GET"])
def api_list_snapshots():
    return jsonify({"items": list_media(SNAPSHOTS_DIR, ".jpg", "/api/snapshots")})


@app.route("/api/snapshots/<name>", methods=["GET"])
def api_get_snapshot(name: str):
    fname = sanitize_filename(name, ".jpg")
    as_att = request.args.get("download") == "1"
    return send_from_directory(
        SNAPSHOTS_DIR,
        fname,
        mimetype="image/jpeg",
        as_attachment=as_att,
    )


@app.route("/api/snapshots/<name>", methods=["DELETE"])
def api_delete_snapshot(name: str):
    fname = sanitize_filename(name, ".jpg")
    fpath = os.path.join(SNAPSHOTS_DIR, fname)
    if not os.path.isfile(fpath):
        return jsonify({"ok": False, "error": "Archivo no encontrado"}), 404
    os.remove(fpath)
    return jsonify({"ok": True})


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="3D Printer Cam — Monitor web local y servidor de timelapses para red local (LAN)."
    )
    parser.add_argument(
        "--set-credentials",
        action="store_true",
        help="Configura o actualiza el usuario y contraseña de acceso en data/auth.json.",
    )
    parser.add_argument(
        "--user",
        default="",
        help="Nombre de usuario a configurar con --set-credentials.",
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Lee la contraseña desde stdin al usar --set-credentials (útil para automatización).",
    )
    return parser.parse_args()


def _cli_set_credentials(args: argparse.Namespace) -> int:
    username = (args.user or "").strip()
    if not username:
        try:
            username = input("Usuario para el portal web [admin]: ").strip() or "admin"
        except EOFError:
            print("Error: falta el nombre de usuario.", file=sys.stderr)
            return 1

    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Contraseña (mínimo 6 caracteres): ")
        confirm = getpass.getpass("Repite la contraseña: ")
        if password != confirm:
            print("Error: las contraseñas no coinciden.", file=sys.stderr)
            return 1

    try:
        set_credentials(username, password)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Credenciales guardadas de forma segura en {AUTH_PATH} (usuario: {username}).")
    return 0


if __name__ == "__main__":
    cli_args = _parse_args()
    if cli_args.set_credentials:
        sys.exit(_cli_set_credentials(cli_args))

    auth_cfg = load_auth_config()
    if not auth_cfg.get("username") or not auth_cfg.get("password_hash"):
        print(
            "No hay credenciales configuradas todavía.\n"
            "Ejecuta primero:\n"
            "  python3 app.py --set-credentials\n"
            "o bien usa el instalador ./install.sh",
            file=sys.stderr,
        )
        sys.exit(1)

    host = os.environ.get("PRINTER_CAM_HOST", "0.0.0.0")
    port = int(os.environ.get("PRINTER_CAM_PORT", "8090"))

    ssl_ctx = None
    if os.path.exists(CERT_PATH) and os.path.exists(KEY_PATH):
        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.load_cert_chain(CERT_PATH, KEY_PATH)

    app.run(host=host, port=port, threaded=True, debug=False, ssl_context=ssl_ctx)
