"""Servidor web del monitor Pi-Star."""
from __future__ import annotations

import atexit
import json
import os
import threading
import time
from urllib.request import Request, urlopen
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from flask import Flask, jsonify, render_template, request, send_from_directory

from dmr_connector import DMRConnector
from enacom_importer import update_argentina
from plugin_manager import PluginManager
from round_detector import RoundDetector
from station_registry import StationRegistry
from tg_activity_log import TGActivityLog

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
KEY_PATH = BASE_DIR / ".secret.key"
DEFAULT_CONFIG = {"host": "", "tcp_port": 2222, "connection_mode": "direct", "ssh_port": 22,
                  "ssh_user": "pi", "ssh_key_path": "", "remote_command": "",
                  "use_local_contacts": False,
                  "contact_limit": 5, "alerts_enabled": False, "alert_sound": "", "show_clocks": True,
                  "poncho_enabled": True, "poncho_first_seconds": 60, "poncho_first_message": "Se viene el poncho…",
                  "poncho_second_seconds": 90, "poncho_second_message": "¡Ponchero!!",
                  "poncho_third_seconds": 120, "poncho_third_message": "Transmisión prolongada",
                  "poncho_fourth_seconds": 150, "poncho_fourth_message": "Atención: transmisión extensa",
                  "poncho_fifth_seconds": 180, "poncho_fifth_message": "Transmisión muy prolongada",
                  "ranking_enabled": True, "ranking_limit": 3, "brandmeister_refresh_hours": 24,
                  "listen_enabled": True, "listen_min_seconds": 4,
                  "station_registry_enabled": False, "station_registry_limit": 10, "station_registry_auto_purge": True,
                  "round_enabled": False, "round_visual_enabled": True,
                  "round_window_seconds": 600, "round_min_participants": 3,
                  "round_grace_seconds": 180, "round_idle_seconds": 600}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = PluginManager.MAX_ARCHIVE_BYTES


def cipher() -> Fernet:
    """La clave no se mezcla con config.json; manténgala fuera del control de versiones."""
    if not KEY_PATH.exists():
        KEY_PATH.write_bytes(Fernet.generate_key())
        try: os.chmod(KEY_PATH, 0o600)
        except OSError: pass
    return Fernet(KEY_PATH.read_bytes())


def load_config() -> dict:
    """Carga la configuración válida aunque un secreto ya no pueda descifrarse."""
    config = DEFAULT_CONFIG.copy()
    if not CONFIG_PATH.exists(): return config
    try:
        stored = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return config
    config.update({key: stored[key] for key in DEFAULT_CONFIG if key in stored})
    token = stored.get("ssh_password_encrypted")
    if token:
        try:
            config["ssh_password"] = cipher().decrypt(token.encode()).decode()
        except (InvalidToken, OSError):
            app.logger.warning("No se pudo descifrar la contraseña SSH guardada")
    return config


config = load_config()
plugin_manager = PluginManager(BASE_DIR, lambda: config.copy())


def runtime_config() -> dict:
    """Añade los estados de plugins sin cambiar el formato histórico de config."""
    current = config.copy()
    current["plugin_states"] = plugin_manager.enabled_map()
    # Los ajustes internos siguen existiendo, pero un plugin desactivado no corre.
    states = current["plugin_states"]
    current["poncho_enabled"] = bool(current.get("poncho_enabled", True) and states.get("ponchos", False))
    current["listen_enabled"] = bool(current.get("listen_enabled", True) and states.get("listening", False))
    current["station_registry_enabled"] = bool(current.get("station_registry_enabled", False) and states.get("station_registry", False))
    current["round_enabled"] = bool(current.get("round_enabled", False) and states.get("dmr_round", False))
    current["use_local_contacts"] = bool(current.get("use_local_contacts", False) and states.get("identity", False))
    return current
TG_CACHE_PATH = BASE_DIR / "talkgroup_cache.json"
try: TALKGROUP_CACHE = json.loads(TG_CACHE_PATH.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError): TALKGROUP_CACHE = {}

def refresh_brandmeister_cache():
    """Actualiza nombres/zonas de TG sin bloquear el dashboard."""
    while True:
        try:
            with urlopen(Request("https://api.brandmeister.network/v1.0/groups/", headers={"User-Agent": "PiStarDMRMonitor/1.0"}), timeout=10) as response:
                payload = json.load(response)
            if isinstance(payload, dict) and not any(key in payload for key in ("results", "talkgroups")):
                rows = [{"talkgroup": key, "name": value} for key, value in payload.items()]
            else:
                rows = payload if isinstance(payload, list) else payload.get("results", payload.get("talkgroups", []))
            changed = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                tg = str(row.get("talkgroup") or row.get("id") or row.get("tg") or "")
                label = row.get("name") or row.get("description") or row.get("country") or row.get("region")
                if isinstance(label, dict):
                    label = label.get("name") or label.get("description") or ""
                if tg and label: changed[tg] = {"label": label, "country": row.get("country") or row.get("region") or ""}
            if changed:
                TALKGROUP_CACHE.update(changed)
                TG_CACHE_PATH.write_text(json.dumps(TALKGROUP_CACHE, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        time.sleep(max(3600, int(config.get("brandmeister_refresh_hours", 24) * 3600)))
threading.Thread(target=refresh_brandmeister_cache, daemon=True, name="brandmeister-cache").start()


def public_config() -> dict:
    return {k: v for k, v in config.items() if k != "ssh_password"}


def save_config(incoming: dict):
    """Nunca escribe la contraseña en texto plano; conserva la existente si se omite."""
    global config
    # Parte de la configuración ya guardada para que paneles parciales no borren ajustes.
    new = DEFAULT_CONFIG.copy()
    new.update(config)
    for key in new:
        if key in incoming: new[key] = incoming[key]
    password = incoming.get("ssh_password")
    # Un campo vacío del formulario significa "conservar", porque nunca se devuelve el secreto al navegador.
    if password is None or password == "": password = config.get("ssh_password", "")
    new["ssh_password"] = password
    disk = {k: v for k, v in new.items() if k != "ssh_password"}
    if password: disk["ssh_password_encrypted"] = cipher().encrypt(password.encode()).decode()
    temporary_path = CONFIG_PATH.with_suffix(".tmp")
    temporary_path.write_text(json.dumps(disk, indent=2), encoding="utf-8")
    temporary_path.replace(CONFIG_PATH)
    config = new


# Mapa local opcional: agregue IDs y nombres en callsigns.json si lo necesita.
try:
    CALLSIGNS = json.loads((BASE_DIR / "callsigns.json").read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    CALLSIGNS = {}
def load_local_contacts() -> dict:
    contacts = {}
    for path in (BASE_DIR / "contactos" / "contactos_locales.json", BASE_DIR / "contactos" / "paises" / "argentina.json"):
        try: contacts.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError): pass
    return contacts


def load_argentina_callsigns() -> set[str]:
    """La lista oficial ENACOM permite asignar país aun cuando el log no trae DMR ID."""
    try:
        rows = json.loads((BASE_DIR / "contactos" / "paises" / "argentina.json").read_text(encoding="utf-8"))
        return {"".join(char for char in str(callsign).upper() if char.isalnum()) for callsign in rows if str(callsign).strip()}
    except (OSError, json.JSONDecodeError):
        return set()

LOCAL_CONTACTS = load_local_contacts()
ARGENTINA_CALLSIGNS = load_argentina_callsigns()
round_detector = RoundDetector(runtime_config)
station_registry = StationRegistry(BASE_DIR, runtime_config)
tg_activity_log = TGActivityLog(BASE_DIR)


def apply_known_country(contact: dict) -> None:
    callsign = "".join(char for char in str(contact.get("callsign") or "").upper() if char.isalnum())
    if not contact.get("country") and callsign in ARGENTINA_CALLSIGNS:
        contact["country"] = "Argentina"
        contact["flag_code"] = "ar"

def on_transmission_start(contact: dict):
    apply_known_country(contact)
    if plugin_manager.is_enabled("dmr_round"):
        round_detector.transmission_started(contact)
    if plugin_manager.is_enabled("station_registry"):
        station_registry.record(contact)

def on_contact_update(contact: dict):
    apply_known_country(contact)
    if plugin_manager.is_enabled("dmr_round"):
        round_detector.profile_updated(contact)
    if plugin_manager.is_enabled("station_registry"):
        station_registry.record(contact)


def on_transmission_end(contact: dict):
    if plugin_manager.is_enabled("dmr_round"):
        round_detector.transmission_ended(contact)
    if plugin_manager.is_enabled("tg_activity"):
        tg_activity_log.record(contact)

connector = DMRConnector(runtime_config, CALLSIGNS, LOCAL_CONTACTS,
                         on_transmission_start=on_transmission_start,
                         on_transmission_end=on_transmission_end,
                         on_contact_update=on_contact_update)
atexit.register(connector.shutdown)
enacom_status = {"running": False, "message": "Aún no se actualizó", "count": 0}


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/banderas/<path:filename>")
def flag_image(filename):
    """Sirve los íconos de banderas locales, sin depender de servicios externos."""
    requested = BASE_DIR / "banderas" / filename
    if not requested.exists() and requested.suffix.lower() == ".png":
        svg_name = requested.with_suffix(".svg").name
        if (BASE_DIR / "banderas" / svg_name).exists():
            return send_from_directory(BASE_DIR / "banderas", svg_name, mimetype="image/svg+xml")
    return send_from_directory(BASE_DIR / "banderas", filename)


@app.get("/audio/<path:filename>")
def audio_file(filename):
    return send_from_directory(BASE_DIR / "audio", filename)


@app.get("/api/audio-files")
def audio_files():
    folder = BASE_DIR / "audio"
    allowed = {".mp3", ".wav", ".ogg", ".m4a"}
    files = sorted(item.name for item in folder.iterdir() if item.is_file() and item.suffix.lower() in allowed) if folder.exists() else []
    return jsonify(files)


@app.get("/api/state")
def state():
    try: limit = min(max(int(request.args.get("limit", config.get("contact_limit", 5))), 1), 50)
    except ValueError: limit = 10
    snapshot = connector.snapshot(limit)
    states = plugin_manager.enabled_map()
    # La interfaz recibe el código ISO resuelto por el registro; no infiere
    # países desde prefijos de indicativo que son incompletos y ambiguos.
    if states["station_registry"]:
        for contact in snapshot.get("contacts", []):
            apply_known_country(contact)
            contact["flag_code"] = station_registry.flag_code_for(contact)
        if snapshot.get("active_contact"):
            apply_known_country(snapshot["active_contact"])
            snapshot["active_contact"]["flag_code"] = station_registry.flag_code_for(snapshot["active_contact"])
    tx_messages = [{"seconds": int(config.get(f"poncho_{name}_seconds", default)), "message": config.get(f"poncho_{name}_message", "")} for name, default in (("first", 60), ("second", 90), ("third", 120), ("fourth", 150), ("fifth", 180))]
    tg_info = TALKGROUP_CACHE.get(str(snapshot.get("talkgroup")), {})
    snapshot.update(alerts_enabled=bool(config.get("alerts_enabled") and states["alerts"]), alert_sound=config.get("alert_sound", ""), show_clocks=bool(config.get("show_clocks", True) and states["clocks"]), contact_limit=int(config.get("contact_limit", 5)), poncho_enabled=bool(config.get("poncho_enabled", True) and states["ponchos"]), tx_messages=tx_messages, ranking_enabled=bool(config.get("ranking_enabled", True)), ranking_limit=int(config.get("ranking_limit", 3)), ranking=connector.ranking(int(config.get("ranking_limit", 3)), snapshot.get("talkgroup")) if states["ponchos"] else [], talkgroup_region=tg_info.get("country") or tg_info.get("label") or "", listen_enabled=bool(config.get("listen_enabled", True) and states["listening"]), listen_min_seconds=int(config.get("listen_min_seconds", 4)), station_registry_enabled=bool(config.get("station_registry_enabled", False) and states["station_registry"]), station_registry=station_registry.snapshot() if states["station_registry"] else [], station_registry_status=station_registry.status() if states["station_registry"] else {"count": 0, "pending_flags": 0, "flags_created": 0, "limit": int(config.get("station_registry_limit", 10)), "errors": {}}, flag_registry=station_registry.flags_snapshot() if states["station_registry"] else [], round=round_detector.snapshot(), plugins=plugin_manager.snapshot())
    snapshot["tg_activity_enabled"] = bool(states.get("tg_activity"))
    snapshot["tg_activity"] = tg_activity_log.snapshot(snapshot.get("talkgroup"), "day") if states.get("tg_activity") else {"rows": [], "events": 0, "qualified_stations": 0, "active_for_seconds": 0, "talkgroups": []}
    return jsonify(snapshot)


@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    if request.method == "GET": return jsonify(public_config())
    data = request.get_json(force=True) or {}
    if not isinstance(data, dict): return jsonify(error="Configuración inválida"), 400
    candidate = config.copy(); candidate.update(data)
    try:
        port = int(candidate.get("tcp_port", 2222)); ssh_port = int(candidate.get("ssh_port", 22))
        if not (1 <= port <= 65535 and 1 <= ssh_port <= 65535): raise ValueError
    except (TypeError, ValueError):
        return jsonify(error="Los puertos deben estar entre 1 y 65535"), 400
    data["tcp_port"], data["ssh_port"] = port, ssh_port
    try: contact_limit = int(candidate.get("contact_limit", 5))
    except (TypeError, ValueError): contact_limit = 5
    if contact_limit not in (3, 5, 10, 20, 50):
        return jsonify(error="Cantidad de contactos inválida"), 400
    data["contact_limit"] = contact_limit
    try:
        names = ("first", "second", "third", "fourth", "fifth")
        times = [int(candidate.get(f"poncho_{name}_seconds", 60 * (index + 1))) for index, name in enumerate(names)]
        if any(seconds < 1 or seconds > 3600 for seconds in times) or times != sorted(times) or len(set(times)) != len(times): raise ValueError
    except (TypeError, ValueError):
        return jsonify(error="Los tiempos de mensajes TX deben ser válidos y crecientes"), 400
    for name, seconds in zip(names, times): data[f"poncho_{name}_seconds"] = seconds
    try: ranking_limit = int(candidate.get("ranking_limit", 3))
    except (TypeError, ValueError): ranking_limit = 3
    if ranking_limit not in (3, 5, 10): return jsonify(error="Cantidad de posiciones de ranking inválida"), 400
    data["ranking_limit"] = ranking_limit
    try: listen_min_seconds = int(candidate.get("listen_min_seconds", 4))
    except (TypeError, ValueError): listen_min_seconds = 4
    if not 1 <= listen_min_seconds <= 120: return jsonify(error="El tiempo de A la escucha debe estar entre 1 y 120 segundos"), 400
    data["listen_min_seconds"] = listen_min_seconds
    try: station_registry_limit = int(candidate.get("station_registry_limit", 10))
    except (TypeError, ValueError): station_registry_limit = 10
    if not 1 <= station_registry_limit <= 100: return jsonify(error="El registro debe guardar entre 1 y 100 estaciones"), 400
    data["station_registry_limit"] = station_registry_limit
    try:
        round_window = int(candidate.get("round_window_seconds", 600))
        round_minimum = int(candidate.get("round_min_participants", 3))
        round_grace = int(candidate.get("round_grace_seconds", 180))
        round_idle = int(candidate.get("round_idle_seconds", 600))
        if not (60 <= round_window <= 3600 and 3 <= round_minimum <= 50 and 15 <= round_grace <= 3600 and 60 <= round_idle <= 7200): raise ValueError
    except (TypeError, ValueError):
        return jsonify(error="Configuración de rueda inválida"), 400
    data.update(round_window_seconds=round_window, round_min_participants=round_minimum, round_grace_seconds=round_grace, round_idle_seconds=round_idle)
    if candidate.get("connection_mode") not in ("direct", "ssh_forward", "remote_logs"):
        return jsonify(error="Modo de conexión inválido"), 400
    connection_keys = {"host", "tcp_port", "connection_mode", "ssh_port", "ssh_user", "ssh_key_path", "ssh_password", "remote_command"}
    restart_needed = any(candidate.get(key) != config.get(key) for key in connection_keys)
    save_config(data)
    if restart_needed: connector.restart()
    return jsonify(ok=True, config=public_config())


@app.post("/api/station-registry/refresh")
def refresh_station_registry():
    if not plugin_manager.is_enabled("station_registry"):
        return jsonify(ok=False, message="Activá el plugin Registro de estaciones primero"), 409
    return jsonify(station_registry.refresh())


@app.post("/api/station-registry/purge")
def purge_station_registry():
    if not plugin_manager.is_enabled("station_registry"):
        return jsonify(ok=False, message="Activá el plugin Registro de estaciones primero"), 409
    removed = station_registry.purge_resolved()
    return jsonify(ok=True, message=f"Registro depurado: {removed} estación(es) eliminada(s).", removed=removed)


@app.get("/api/tg-activity")
def tg_activity():
    if not plugin_manager.is_enabled("tg_activity"):
        return jsonify(error="Activá el plugin Actividad por TG primero"), 409
    period = str(request.args.get("period", "day"))
    talkgroup = str(request.args.get("talkgroup", "") or "")
    if period not in {"hour", "day", "week", "month", "year"}:
        return jsonify(error="Período inválido"), 400
    return jsonify(tg_activity_log.snapshot(talkgroup, period))


@app.post("/api/tg-activity/clear")
def clear_tg_activity():
    if not plugin_manager.is_enabled("tg_activity"):
        return jsonify(error="Activá el plugin Actividad por TG primero"), 409
    data = request.get_json(silent=True) or {}
    talkgroup = str(data.get("talkgroup", "") or "")
    return jsonify(ok=True, removed=tg_activity_log.clear(talkgroup), talkgroup=talkgroup)


@app.get("/api/plugins")
def plugins():
    return jsonify(plugins=plugin_manager.snapshot())


@app.post("/api/plugins/<plugin_id>/install")
def install_plugin(plugin_id: str):
    plugin = plugin_manager.install(plugin_id)
    if plugin is None:
        return jsonify(error="Plugin no encontrado"), 404
    config_key = {"ponchos": "poncho_enabled", "listening": "listen_enabled", "station_registry": "station_registry_enabled", "dmr_round": "round_enabled"}.get(plugin_id)
    if config_key:
        save_config({config_key: True})
    return jsonify(ok=True, plugin=plugin)


@app.post("/api/plugins/upload")
def upload_plugin():
    package = request.files.get("package")
    if package is None or not package.filename.lower().endswith(".zip"):
        return jsonify(error="Seleccioná un paquete .zip de plugin"), 400
    try:
        plugin = plugin_manager.install_archive(package.read())
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except OSError as exc:
        return jsonify(error=f"No se pudo guardar el plugin: {exc}"), 500
    return jsonify(ok=True, plugin=plugin, message="Plugin instalado. Reiniciá el monitor para cargar su backend.")


@app.get("/plugins/<plugin_id>/<path:asset>")
def plugin_asset(plugin_id: str, asset: str):
    path = plugin_manager.external_asset_path(plugin_id, asset)
    if path is None:
        return "Recurso de plugin no encontrado.", 404
    return send_from_directory(path.parent, path.name)


@app.post("/api/plugins/<plugin_id>/enable")
def enable_plugin(plugin_id: str):
    plugin = plugin_manager.set_enabled(plugin_id, True)
    if plugin is None:
        return jsonify(error="Instalá el plugin antes de activarlo"), 409
    config_key = {"ponchos": "poncho_enabled", "listening": "listen_enabled", "station_registry": "station_registry_enabled", "dmr_round": "round_enabled"}.get(plugin_id)
    if config_key:
        save_config({config_key: True})
    return jsonify(ok=True, plugin=plugin)


@app.post("/api/plugins/<plugin_id>/disable")
def disable_plugin(plugin_id: str):
    plugin = plugin_manager.set_enabled(plugin_id, False)
    if plugin is None:
        return jsonify(error="Plugin no instalado"), 409
    if plugin_id == "dmr_round":
        round_detector.reset()
    return jsonify(ok=True, plugin=plugin)


@app.post("/api/plugins/<plugin_id>/uninstall")
def uninstall_plugin(plugin_id: str):
    plugin = plugin_manager.uninstall(plugin_id)
    if plugin is None:
        return jsonify(error="Plugin no encontrado"), 404
    if plugin_id == "dmr_round":
        round_detector.reset()
    return jsonify(ok=True, plugin=plugin)


@app.get("/registro-estaciones")
def station_registry_page():
    if not plugin_manager.is_enabled("station_registry"):
        return "El plugin Registro de estaciones está desactivado.", 404
    return render_template("stations.html")


@app.get("/registro-banderas")
def flags_registry_page():
    if not plugin_manager.is_enabled("station_registry"):
        return "El plugin Registro de estaciones está desactivado.", 404
    return render_template("flags.html")


@app.get("/api/flags-registry")
def flags_registry():
    if not plugin_manager.is_enabled("station_registry"):
        return jsonify(error="Activá el plugin Registro de estaciones primero"), 409
    return jsonify(flags=station_registry.flags_snapshot())


@app.post("/api/round/simulate")
def simulate_round():
    """Simulador local: no toca Pi-Star ni el historial de contactos."""
    if not plugin_manager.is_enabled("dmr_round") or not config.get("round_enabled"):
        return jsonify(ok=False, error="Primero habilitá el detector de ruedas"), 400
    return jsonify(ok=True, round=round_detector.simulate_demo())


@app.post("/api/round/reset")
def reset_round():
    round_detector.reset()
    return jsonify(ok=True, round=round_detector.snapshot())


@app.get("/api/enacom-status")
def api_enacom_status():
    return jsonify(enacom_status)


@app.post("/api/update-enacom")
def api_update_enacom():
    if not plugin_manager.is_enabled("identity"):
        return jsonify(ok=False, message="Activá el plugin Identificación primero"), 409
    if enacom_status["running"]:
        return jsonify(ok=False, message="La actualización ya está en curso"), 409
    def worker():
        global LOCAL_CONTACTS, ARGENTINA_CALLSIGNS
        try:
            enacom_status.update(running=True, message="Descargando listado ENACOM…")
            count = update_argentina(BASE_DIR / "contactos" / "paises" / "argentina.json")
            LOCAL_CONTACTS = load_local_contacts()
            ARGENTINA_CALLSIGNS = load_argentina_callsigns()
            connector.local_contacts = LOCAL_CONTACTS
            enacom_status.update(message=f"Actualizado: {count} distintivos argentinos", count=count)
        except Exception as exc:
            enacom_status.update(message=f"No se pudo actualizar: {exc}")
        finally:
            enacom_status["running"] = False
    threading.Thread(target=worker, daemon=True, name="enacom-updater").start()
    return jsonify(ok=True, message="Actualización iniciada")


@app.post("/api/test-connection")
def test_connection():
    """Prueba aislada; no interrumpe la conexión activa del dashboard."""
    data = request.get_json(force=True) or {}
    candidate = config.copy(); candidate.update(data)
    # El navegador nunca recibe la contraseña: un campo vacío debe usar la ya cifrada.
    if not data.get("ssh_password"):
        candidate["ssh_password"] = config.get("ssh_password", "")
    try:
        mode = candidate.get("connection_mode", "direct")
        if mode == "direct":
            import socket
            with socket.create_connection((candidate["host"], int(candidate.get("tcp_port", 2222))), timeout=6): pass
        else:
            client = connector._open_ssh(candidate)
            if mode == "ssh_forward":
                channel = client.get_transport().open_channel("direct-tcpip", (candidate["host"], int(candidate.get("tcp_port", 2222))), ("127.0.0.1", 0)); channel.close()
            client.close()
        return jsonify(ok=True, message="Conexión exitosa")
    except Exception as exc:
        return jsonify(ok=False, message=str(exc)), 400


# Los plugins externos sólo se ejecutan al iniciar, nunca durante la carga ZIP.
plugin_manager.load_external_backends(app, {"base_dir": BASE_DIR, "config_getter": runtime_config, "connector": connector, "plugin_manager": plugin_manager})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
