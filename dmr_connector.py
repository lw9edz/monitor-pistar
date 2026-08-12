"""Conexión no bloqueante y procesamiento de eventos de una Pi-Star."""
from __future__ import annotations

import queue
import re
import socket
import threading
import time
import json
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable

from radioid_resolver import RadioIDResolver

try:
    import paramiko
except ImportError:  # La aplicación puede iniciar aunque no se instaló SSH todavía.
    paramiko = None


class DMRConnector:
    LIVE_MARKER = "__PISTAR_MONITOR_LIVE__"
    """Mantiene una conexión en segundo plano y conserva el último estado conocido."""

    def __init__(self, config_getter: Callable[[], dict], callsigns: dict | None = None, local_contacts: dict | None = None,
                 on_transmission_start: Callable[[dict], None] | None = None,
                 on_transmission_end: Callable[[dict], None] | None = None,
                 on_contact_update: Callable[[dict], None] | None = None):
        self.config_getter = config_getter
        self.callsigns = callsigns or {}
        self.local_contacts = local_contacts or {}
        self.on_transmission_start = on_transmission_start
        self.on_transmission_end = on_transmission_end
        self.on_contact_update = on_contact_update
        self.events: queue.Queue[dict] = queue.Queue(maxsize=1000)
        self.lock = threading.Lock()
        self.connection_lock = threading.Lock()
        self.active_client = None
        self.active_stream = None
        self.logs = deque(maxlen=30)
        self.contacts = deque(maxlen=50)
        self.listening = deque(maxlen=10)
        self.ranking_talkgroup = ""
        self.ranking_session_talkgroups: set[str] = set()
        self.stats_path = Path(__file__).resolve().parent / "activity_ranking.json"
        try:
            self.stats = json.loads(self.stats_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.stats = {}
        # Compatibilidad con registros anteriores a los niveles de poncho.
        if self._normalize_stats():
            self._save_stats()
        self.state = {
            "online": False, "activity": "idle", "modem": "Desconocido",
            "talkgroup": "—", "rssi": "—", "updated_at": None, "last_error": None,
            "active_contact": None, "voice_start_id": 0,
        }
        self.resolver = RadioIDResolver(self._apply_radioid_profile)
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="dmr-connector")
        self.thread.start()

    def restart(self):
        """Despierta el worker cuando se cambia la configuración."""
        self.wake_event.set()
        with self.connection_lock:
            for resource in (self.active_stream, self.active_client):
                try:
                    if resource:
                        resource.close()
                except Exception:
                    pass
            self.active_stream = None
            self.active_client = None

    def shutdown(self):
        self.stop_event.set()
        self.restart()

    def snapshot(self, limit: int = 10) -> dict:
        with self.lock:
            talkgroup = str(self.state.get("talkgroup") or "—")
            contacts = [item for item in self.contacts if str(item.get("talkgroup") or "—") == talkgroup]
            listening = [item for item in self.listening if str(item.get("talkgroup") or "—") == talkgroup]
            active = self.state.get("active_contact")
            active_view = active.copy() if active else None
            if active_view:
                # El reloj monotónico no cambia con zonas horarias ni ajustes del sistema.
                active_view["duration_seconds"] = max(0.0, time.monotonic() - active_view.get("started_monotonic", time.monotonic()))
            return {**self.state, "active_contact": active_view, "contacts": contacts[:limit], "listening": listening, "logs": list(self.logs)}

    def ranking(self, limit: int = 3, talkgroup: str | None = None) -> list[dict]:
        with self.lock:
            rows = [row for row in self.stats.values() if row.get("poncho_level", 0) >= 3 and (talkgroup is None or str(row.get("poncho_talkgroup") or row.get("talkgroup") or "—") == str(talkgroup))]
        rows.sort(key=lambda item: (item.get("poncho_level", 0), item.get("ponchos", 0), item.get("transmissions", 0)), reverse=True)
        return rows[:limit]

    def _save_stats(self):
        try:
            temporary = self.stats_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.stats, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.stats_path)
        except OSError:
            pass

    def _normalize_stats(self) -> bool:
        """Completa campos de ranking faltantes en el archivo historico."""
        changed = False
        if not isinstance(self.stats, dict):
            self.stats = {}
            return True
        for old_key, row in list(self.stats.items()):
            if not isinstance(row, dict):
                continue
            if "poncho_level" not in row and int(row.get("ponchos", 0) or 0) > 0:
                row["poncho_level"] = 3
                changed = True
            if "poncho_talkgroup" not in row and row.get("talkgroup"):
                row["poncho_talkgroup"] = row["talkgroup"]
                changed = True
            identity = row.get("callsign") or row.get("dmr_id") or ""
            talkgroup = str(row.get("talkgroup") or row.get("poncho_talkgroup") or "")
            if re.search(r"[A-Z0-9]", str(identity).upper()) and talkgroup and "|" not in old_key:
                new_key = f"{identity}|{talkgroup}"
                existing = self.stats.get(new_key)
                if existing and existing is not row:
                    existing["transmissions"] = int(existing.get("transmissions", 0)) + int(row.get("transmissions", 0))
                    existing["ponchos"] = int(existing.get("ponchos", 0)) + int(row.get("ponchos", 0))
                else:
                    self.stats[new_key] = row
                del self.stats[old_key]
                changed = True
        return changed

    def _register_contact_stat(self, contact: dict):
        self._ensure_ranking_session(str(contact.get("talkgroup") or "-"))
        identity = contact["callsign"] if contact["callsign"] != "—" else contact["dmr_id"]
        key = f"{identity}|{contact.get('talkgroup', '—')}"
        if not identity or identity == "—": return
        with self.lock:
            row = self.stats.setdefault(key, {"callsign": contact["callsign"], "dmr_id": contact["dmr_id"], "name": contact["name"], "talkgroup": contact.get("talkgroup", "—"), "transmissions": 0, "ponchos": 0, "last_seen": ""})
            row.update(callsign=contact["callsign"], dmr_id=contact["dmr_id"], name=contact["name"], talkgroup=contact.get("talkgroup", "—"), last_seen=contact["time"])
            row["transmissions"] += 1
        self._save_stats()

    def _ensure_ranking_session(self, talkgroup: str) -> None:
        """Inicia una sesión aislada por TG sin borrar las otras sesiones."""
        reset = False
        with self.lock:
            if talkgroup not in self.ranking_session_talkgroups:
                # Purga sólo registros heredados de este TG. El tráfico de un
                # TG diferente no puede borrar el ranking que se está viendo.
                removed = [key for key, row in self.stats.items() if str(row.get("poncho_talkgroup") or row.get("talkgroup") or "") == talkgroup]
                for key in removed:
                    del self.stats[key]
                reset = bool(removed)
                self.ranking_session_talkgroups.add(talkgroup)
            self.ranking_talkgroup = talkgroup
        if reset:
            self._save_stats()
            self._log(f"Ranking de ponchos reiniciado: sesión TG {talkgroup}", "info")

    def _update_stats_profile(self, profile: dict):
        """Propaga nombres resueltos al ranking persistente."""
        callsign = str(profile.get("callsign") or "").upper()
        dmr_id = str(profile.get("dmr_id") or "")
        if not callsign and not dmr_id:
            return
        changed = False
        with self.lock:
            for row in self.stats.values():
                matches_call = callsign and str(row.get("callsign") or "").upper() == callsign
                matches_id = dmr_id and str(row.get("dmr_id") or "") == dmr_id
                if matches_call or matches_id:
                    row["name"] = profile.get("name") or row.get("name")
                    if callsign:
                        row["callsign"] = callsign
                    if dmr_id:
                        row["dmr_id"] = dmr_id
                    changed = True
        if changed:
            self._save_stats()

    def _register_poncho_stat(self, contact: dict, level: int):
        if contact.get("poncho_counted"): return
        identity = contact["callsign"] if contact["callsign"] != "—" else contact["dmr_id"]
        key = f"{identity}|{contact.get('talkgroup', '—')}"
        if not identity or identity == "—": return
        with self.lock:
            row = self.stats.get(key)
            if row:
                row["ponchos"] = row.get("ponchos", 0) + 1
                row["poncho_level"] = max(row.get("poncho_level", 0), level)
                row["poncho_talkgroup"] = contact.get("talkgroup", "—")
                row["poncho_duration_seconds"] = contact.get("duration_seconds", 0)
            contact["poncho_counted"] = True
        self._save_stats()

    def _log(self, message: str, level: str = "info"):
        with self.lock:
            self.logs.appendleft({"time": datetime.now().strftime("%H:%M:%S"), "message": message, "level": level})

    def _set_state(self, **values):
        with self.lock:
            self.state.update(values)

    def _apply_radioid_profile(self, lookup_key: str, profile: dict):
        """Actualiza historial y tarjeta activa cuando llega la consulta asíncrona."""
        with self.lock:
            for contact in self.contacts:
                matches_id = lookup_key == f"id:{contact['dmr_id']}"
                matches_call = lookup_key == f"call:{contact['callsign']}"
                if matches_id or matches_call:
                    contact["name"] = profile["name"]
                    contact["country"] = profile.get("country") or ""
                    if contact["dmr_id"] == "—" and profile.get("dmr_id"):
                        contact["dmr_id"] = profile["dmr_id"]
                    if contact["callsign"] == "—" and profile.get("callsign"):
                        contact["callsign"] = profile["callsign"].upper()
            active = self.state.get("active_contact")
            if active and (lookup_key == f"id:{active['dmr_id']}" or lookup_key == f"call:{active['callsign']}"):
                active["name"] = profile["name"]
                active["country"] = profile.get("country") or ""
                if active["dmr_id"] == "—" and profile.get("dmr_id"):
                    active["dmr_id"] = profile["dmr_id"]
                if active["callsign"] == "—" and profile.get("callsign"):
                    active["callsign"] = profile["callsign"].upper()
        self._update_stats_profile(profile)
        if self.on_contact_update and active:
            self.on_contact_update(active.copy())
        if profile["name"] == "Sin resolver":
            self._log(f"RadioID: no se encontró {lookup_key}", "error")
        else:
            self._log(f"RadioID: {lookup_key} resuelto como {profile['name']}", "success")

    def _run(self):
        while not self.stop_event.is_set():
            config = self.config_getter()
            if not config.get("host"):
                self._set_state(online=False, modem="Sin configurar", last_error="Ingrese la IP de la Pi-Star")
                self.wake_event.wait(1)
                self.wake_event.clear()
                continue
            try:
                mode = config.get("connection_mode", "direct")
                self._log(f"Conectando a {config['host']} ({mode})…")
                if mode == "remote_logs":
                    self._read_remote_logs(config)
                else:
                    self._read_tcp(config, through_ssh=(mode == "ssh_forward"))
            except Exception as exc:
                self._set_state(online=False, modem="Offline", last_error=str(exc))
                self._log(f"Pi-Star Offline: {exc}", "error")
            # Reintento automático. wake_event permite no esperar tras guardar cambios.
            self.wake_event.wait(5)
            self.wake_event.clear()

    def _open_ssh(self, config):
        if paramiko is None:
            raise RuntimeError("Paramiko no está instalado; ejecute pip install -r requirements.txt")
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kwargs = {"hostname": config["host"], "port": int(config.get("ssh_port", 22)),
                  "username": config.get("ssh_user") or "pi", "timeout": 8,
                  "look_for_keys": False, "allow_agent": False}
        if config.get("ssh_key_path"):
            kwargs["key_filename"] = config["ssh_key_path"]
        elif config.get("ssh_password"):
            kwargs["password"] = config["ssh_password"]
        client.connect(**kwargs)
        return client

    def _read_tcp(self, config, through_ssh=False):
        client = None
        if through_ssh:
            client = self._open_ssh(config)
            stream = client.get_transport().open_channel("direct-tcpip", (config["host"], int(config.get("tcp_port", 2222))), ("127.0.0.1", 0))
        else:
            stream = socket.create_connection((config["host"], int(config.get("tcp_port", 2222))), timeout=8)
        try:
            with self.connection_lock:
                self.active_client, self.active_stream = client, stream
            stream.settimeout(2)
            self._set_state(online=True, modem="Conectado", last_error=None)
            self._log("Conexión de datos establecida", "success")
            buffer = ""
            last_frame = time.monotonic()
            while not self.stop_event.is_set() and not self.wake_event.is_set():
                try:
                    raw = stream.recv(4096)
                    if not raw:
                        raise ConnectionError("La Pi-Star cerró la conexión")
                    last_frame = time.monotonic()
                    buffer += raw.decode("utf-8", errors="replace")
                    lines = buffer.splitlines()
                    if buffer and not buffer.endswith(("\n", "\r")):
                        buffer = lines.pop() if lines else buffer
                    else:
                        buffer = ""
                    for line in lines:
                        self._enqueue_line(line)
                    self._drain_events()
                except socket.timeout:
                    # Si no hay tramas por unos segundos, el semáforo vuelve a inactivo.
                    # No marcar inactivo por silencio: una transmisión puede
                    # no emitir líneas intermedias.
                    if time.monotonic() - last_frame > 60:
                        self._set_state(online=False, modem="Sin datos", last_error="Sin tramas durante 60 segundos")
                        raise TimeoutError("Flujo TCP sin datos durante 60 segundos")
                    self._drain_events()
        finally:
            with self.connection_lock:
                if self.active_stream is stream:
                    self.active_stream = None
                if self.active_client is client:
                    self.active_client = None
            try: stream.close()
            except Exception: pass
            if client: client.close()

    def _read_remote_logs(self, config):
        client = self._open_ssh(config)
        try:
            with self.connection_lock:
                self.active_client = client
            command = config.get("remote_command") or (
                "tail -n 80 /var/log/pi-star/MMDVM*.log; "
                f"echo {self.LIVE_MARKER}; tail -n 0 -F /var/log/pi-star/MMDVM*.log"
            )
            _, stdout, stderr = client.exec_command(command, timeout=10)
            self._set_state(online=True, modem="SSH conectado", last_error=None)
            self._log("Leyendo logs remotos por SSH", "success")
            replaying = True
            while not self.stop_event.is_set() and not self.wake_event.is_set():
                line = stdout.readline()
                if line:
                    if self.LIVE_MARKER in line:
                        replaying = False
                        continue
                    self._enqueue_line(line, replaying=replaying)
                    self._drain_events()
                elif stdout.channel.exit_status_ready():
                    error = stderr.read().decode(errors="replace").strip()
                    raise ConnectionError(error or "El comando remoto terminó")
                else:
                    time.sleep(.2)
        finally:
            with self.connection_lock:
                if self.active_client is client:
                    self.active_client = None
            client.close()

    def _enqueue_line(self, line: str, replaying: bool = False):
        event = {"line": line, "when": datetime.now(), "replaying": replaying}
        try: self.events.put_nowait(event)
        except queue.Full:
            try: self.events.get_nowait()
            except queue.Empty: pass
            self.events.put_nowait(event)

    def _drain_events(self):
        while True:
            try: event = self.events.get_nowait()
            except queue.Empty: return
            self._parse_line(event["line"], event["when"], event.get("replaying", False))

    def _parse_line(self, line: str, when: datetime, replaying: bool = False):
        """Parser tolerante para líneas habituales de MMDVMHost/Pi-Star."""
        text = line.strip()
        upper = text.upper()
        # Ruta interna de la base MMDVMHost; no es actividad ni un usuario DMR.
        if "/usr/local/etc/dmrid" in text.lower():
            return
        # La hora histórica viene del propio log MMDVMHost, no del momento en que se reconecta el dashboard.
        log_time = re.search(r"\b(20\d{2}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})(?:\.\d+)?", text)
        try:
            # La Pi-Star normalmente guarda hora local. No se fuerza UTC para no desplazarla.
            contact_when = datetime.strptime(log_time.group(1), "%Y-%m-%d %H:%M:%S") if log_time else when
        except ValueError:
            contact_when = when
        updates = {"updated_at": when.isoformat()}
        previous_activity = self.state.get("activity")
        source = re.search(r"(?:from|source)\s+([A-Z0-9/\-]+)", text, re.I)
        # Rutas y nombres internos de MMDVM no son distintivas. Sólo se
        # aceptan indicativos con una zona numérica (ej. LU9ABC, EA5IWG).
        if source:
            candidate = source.group(1).upper()
            if candidate.startswith("/") or not re.fullmatch(r"[A-Z0-9]{1,4}[0-9][A-Z0-9]{1,4}(?:/[A-Z0-9]{1,4})?", candidate):
                source = None
        dmr = re.search(r"(?:DMR(?:\s*ID)?|ID)\s*[=:]?\s*\(?([0-9]{4,10})", text, re.I)
        voice_header = bool(re.search(r"(?:received|receive|RF|network).{0,32}voice\s+header|voice\s+header.{0,48}(?:from|source)", text, re.I))
        # No todos los MMDVMHost emiten un "end" perfecto. También aceptamos
        # un header si todavía no hay una tarjeta activa.
        is_new_voice_start = voice_header and (previous_activity == "idle" or not self.state.get("active_contact"))
        # MMDVMHost escribe "received ... voice header" (no la palabra RECEIVE),
        # por eso se detectan expresamente las frases reales del log.
        if "END OF VOICE TRANSMISSION" in upper:
            updates.update(activity="idle", modem="Conectado")
            duration = re.search(r"(?:,|duration\s*[:=]?)\s*([0-9]+(?:\.[0-9]+)?)\s*(?:seconds?|secs?|s)\b", text, re.I)
            if duration or self.state.get("active_contact"):
                active = None
                with self.lock:
                    active = self.state.get("active_contact")
                    if active:
                        active["duration_seconds"] = float(duration.group(1)) if duration else max(0.0, time.monotonic() - active.get("started_monotonic", time.monotonic()))
                configured_times = sorted(int(self.config_getter().get(f"poncho_{name}_seconds", fallback)) for name, fallback in (("first", 60), ("second", 90), ("third", 120), ("fourth", 150), ("fifth", 180)))
                poncho_enabled = bool(self.config_getter().get("poncho_enabled", True))
                poncho_level = 5 if poncho_enabled and active and active["duration_seconds"] >= configured_times[4] else 4 if poncho_enabled and active and active["duration_seconds"] >= configured_times[3] else 3 if poncho_enabled and active and active["duration_seconds"] >= configured_times[2] else 0
                if active and not replaying and poncho_level:
                    self._register_poncho_stat(active, poncho_level)
                threshold = int(self.config_getter().get("listen_min_seconds", 4))
                if active and not replaying and self.config_getter().get("listen_enabled", True) and active["duration_seconds"] < threshold:
                    with self.lock:
                        try: self.contacts.remove(active)
                        except ValueError: pass
                        self.listening.appendleft(active.copy())
                if active and not replaying and self.on_transmission_end:
                    self.on_transmission_end(active)
                if active:
                    with self.lock:
                        if self.state.get("active_contact") is active:
                            self.state["active_contact"] = None
        elif re.search(r"received\s+network\s+voice", text, re.I) or "TRANSMIT" in upper or re.search(r"\bTX\b", upper):
            updates.update(activity="tx", modem="DMR activo")
        elif re.search(r"received\s+RF\s+(?:voice\s+)?(?:header|data)", text, re.I) or "RECEIVE" in upper or re.search(r"\bRX\b", upper):
            updates.update(activity="rx", modem="DMR activo")
        elif "MODE SET TO IDLE" in upper or re.search(r"\bIDLE\b", upper):
            updates.update(activity="idle", modem="Conectado")
        rssi = re.search(r"RSSI\s*[=:]?\s*(-?\d+(?:\.\d+)?)", text, re.I)
        if rssi: updates["rssi"] = rssi.group(1) + " dBm"
        tg = re.search(r"(?:TG|Talkgroup)\s*[=:]?\s*(\d+)", text, re.I)
        if tg:
            updates["talkgroup"] = tg.group(1)
            # El ranking es por sesión: el cambio de TG se aplica en el
            # instante en que aparece en el log, sin esperar otro contacto.
            self._ensure_ranking_session(tg.group(1))
        # Identificador estable: aumenta una sola vez cuando comienza una transmisión.
        # Señal inequívoca de inicio de voz; se usa para alertas, una vez por QSO.
        if is_new_voice_start and not replaying:
            updates["voice_start_id"] = self.state.get("voice_start_id", 0) + 1
        self._set_state(**updates)
        # Admite formatos con distintiva, DMR ID o ambos.
        if is_new_voice_start:
            callsign = source.group(1).upper() if source else "—"
            # En ciertos logs el ID va inmediatamente después del indicativo.
            following_id = re.search(r"(?:from|source)\s+[A-Z0-9/\-]+\s*\(?([0-9]{4,10})", text, re.I)
            dmr_id = (dmr or following_id).group(1) if (dmr or following_id) else "—"
            if callsign.isdigit():
                dmr_id, callsign = callsign, "—"
            if not dmr_id.isdigit() and not source:
                # Cabecera sin estación identificable: conserva estado de
                # módem, pero no agrega basura al historial ni a la rueda.
                return
            local_name = self.local_contacts.get(callsign, "") if self.config_getter().get("use_local_contacts") else ""
            contact = {"time": contact_when.strftime("%H:%M:%S"), "started_at": contact_when.isoformat(), "timestamp": contact_when.isoformat(), "duration_seconds": None, "dmr_id": dmr_id, "callsign": callsign,
                       "name": local_name or self.callsigns.get(dmr_id, "Resolviendo…" if (dmr_id.isdigit() or callsign != "—") else "Sin resolver"),
                       "talkgroup": tg.group(1) if tg else self.state["talkgroup"], "country": ""}
            contact["started_monotonic"] = time.monotonic()
            with self.lock:
                self.state["active_contact"] = contact
                self.contacts.appendleft(contact)
            if not replaying:
                self._register_contact_stat(contact)
                if self.on_transmission_start:
                    self.on_transmission_start(contact)
            self._log(f"DMR: {callsign} · ID {dmr_id} · TG {contact['talkgroup']}", "info")
            if dmr_id not in self.callsigns and not local_name:
                self.resolver.resolve(dmr_id, callsign)
