"""Detector modular de ruedas DMR.

No depende de Flask ni del parser de Pi-Star: recibe inicios/finales de TX y
publica un resumen seguro para que la interfaz sólo tenga que renderizarlo.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from copy import deepcopy
from datetime import datetime
from typing import Callable


class RoundDetector:
    """Máquina de estados para conversaciones DMR por turnos."""

    IDLE = "sin_rueda"
    FORMING = "formacion"
    ACTIVE = "activa"
    JOINING = "incorporacion"
    DISSOLVING = "disolucion"

    def __init__(self, config_getter: Callable[[], dict]):
        self.config_getter = config_getter
        self.lock = threading.RLock()
        self.events: deque[dict] = deque(maxlen=500)
        self.participants: dict[str, dict] = {}
        self.turn_order: list[str] = []
        self.requests: dict[str, dict] = {}
        self.contexts: dict[str, dict] = {}
        self.state = self.IDLE
        self.active_key = ""
        self.last_transmitter_key = ""
        self.talkgroup = ""
        self.active_started = 0.0
        self.round_number = 0
        self.last_activity = 0.0
        self.message = ""

    @staticmethod
    def _key(contact: dict) -> str:
        value = str(contact.get("dmr_id") or "")
        return value if value.isdigit() else str(contact.get("callsign") or "").upper()

    @staticmethod
    def _station(contact: dict) -> dict:
        return {
            "dmr_id": str(contact.get("dmr_id") or "—"),
            "callsign": str(contact.get("callsign") or "—").upper(),
            "name": str(contact.get("name") or "Sin resolver"),
            "country": str(contact.get("country") or ""),
            "talkgroup": str(contact.get("talkgroup") or "—"),
        }

    def _settings(self) -> tuple[int, int, int, int]:
        cfg = self.config_getter()
        return (
            max(60, int(cfg.get("round_window_seconds", 600))),
            max(3, int(cfg.get("round_min_participants", 3))),
            max(15, int(cfg.get("round_grace_seconds", 180))),
            max(60, int(cfg.get("round_idle_seconds", 600))),
        )

    def reset(self) -> None:
        with self.lock:
            self.contexts.clear()
            self.events.clear()
            self.participants.clear()
            self.turn_order.clear()
            self.requests.clear()
            self.state = self.IDLE
            self.active_key = ""
            self.last_transmitter_key = ""
            self.talkgroup = ""
            self.round_number = 0
            self.last_activity = 0.0
            self.message = ""

    def _save_context(self) -> None:
        """Guarda el análisis del TG actual antes de ver tráfico de otro."""
        if not self.talkgroup:
            return
        self.contexts[self.talkgroup] = {
            "events": deque(self.events, maxlen=500), "participants": deepcopy(self.participants),
            "turn_order": list(self.turn_order), "requests": deepcopy(self.requests),
            "state": self.state, "active_key": self.active_key, "last_transmitter_key": self.last_transmitter_key, "active_started": self.active_started,
            "round_number": self.round_number, "last_activity": self.last_activity, "message": self.message,
        }

    def _switch_talkgroup(self, talkgroup: str) -> None:
        """Restaura una rueda previa del TG solicitado o inicia una nueva."""
        if talkgroup == self.talkgroup:
            return
        self._save_context()
        saved = self.contexts.get(talkgroup)
        if saved:
            self.events = deque(saved["events"], maxlen=500)
            self.participants = saved["participants"]
            self.turn_order = saved["turn_order"]
            self.requests = saved["requests"]
            self.state = saved["state"]
            self.active_key = saved["active_key"]
            self.last_transmitter_key = saved.get("last_transmitter_key", "")
            self.active_started = saved["active_started"]
            self.round_number = saved["round_number"]
            self.last_activity = saved["last_activity"]
            self.message = saved["message"]
        else:
            self.events = deque(maxlen=500)
            self.participants = {}
            self.turn_order = []
            self.requests = {}
            self.state = self.IDLE
            self.active_key = ""
            self.last_transmitter_key = ""
            self.active_started = 0.0
            self.round_number = 0
            self.last_activity = 0.0
            self.message = ""
        self.talkgroup = talkgroup

    def transmission_started(self, contact: dict, when: float | None = None) -> None:
        """Registra un inicio de TX real (nunca un replay de logs históricos)."""
        if not self.config_getter().get("round_enabled", False):
            return
        now = when if when is not None else time.time()
        station = self._station(contact)
        key = self._key(station)
        if not key or key == "—":
            return
        with self.lock:
            # Cada TG conserva su propia rueda: un tráfico breve de otro TG no
            # borra los turnos que ya se estaban formando en éste.
            self._switch_talkgroup(station["talkgroup"])
            self._expire(now)
            self.active_key, self.active_started, self.last_activity = key, now, now
            if key not in self.participants:
                if self.state in (self.ACTIVE, self.JOINING, self.DISSOLVING):
                    request = self.requests.setdefault(key, {**station, "first_round": self.round_number, "turns": 0, "requested_at": now})
                    request.update(station)
                    request["turns"] += 1
                    self.state = self.JOINING
                    self.message = f"{station['callsign']} solicita incorporarse"
                else:
                    self.participants[key] = {**station, "turns": 0, "last_seen": now, "joined_round": 0}
                    self.turn_order.append(key)
            participant = self.participants.get(key)
            if participant:
                participant.update(station)
                participant["turns"] += 1
                participant["last_seen"] = now
            self.events.append({"key": key, "at": now, **station})
            self._recalculate(now)

    def transmission_ended(self, contact: dict, when: float | None = None) -> None:
        """Conserva el cierre del TX sin alterar el turno que ya fue detectado."""
        if not self.config_getter().get("round_enabled", False):
            return
        with self.lock:
            key = self._key(contact)
            if key and key == self.active_key:
                self.last_transmitter_key = key
                self.active_key = ""
            self._expire(when if when is not None else time.time())

    def _recalculate(self, now: float) -> None:
        window, minimum, _, _ = self._settings()
        while self.events and now - self.events[0]["at"] > window:
            self.events.popleft()
        counts: dict[str, int] = {}
        for event in self.events:
            counts[event["key"]] = counts.get(event["key"], 0) + 1
        established = [key for key, count in counts.items() if count >= 2 and key in self.participants]
        if len(established) >= minimum:
            # Dos apariciones por estación equivalen a dos vueltas completas
            # dentro de la ventana configurada.
            self.round_number = min(counts[key] for key in established)
            for key, request in list(self.requests.items()):
                if request["turns"] >= 2 and self.round_number > request["first_round"]:
                    self.participants[key] = {**request, "last_seen": now, "joined_round": self.round_number}
                    self.turn_order.append(key)
                    del self.requests[key]
                    self.message = f"{request['callsign']} se incorporó a la rueda"
            if self.state not in (self.JOINING, self.DISSOLVING):
                self.state = self.ACTIVE
                self.message = "Rueda activa"
        elif len(self.participants) >= minimum:
            # Una rueda que ya fue validada no vuelve a formación sólo porque
            # venció la primera ventana de cálculo. Se conserva hasta que la
            # gracia/inactividad retire participantes de verdad.
            if self.state not in (self.ACTIVE, self.JOINING, self.DISSOLVING):
                self.state = self.FORMING
                self.message = "Formación: faltan completar dos vueltas"
        else:
            self.state = self.IDLE
            self.message = ""

    def _expire(self, now: float) -> None:
        _, minimum, grace, idle = self._settings()
        expired = [key for key, item in self.participants.items() if now - item.get("last_seen", now) > grace]
        if expired:
            for key in expired:
                self.participants.pop(key, None)
                if key in self.turn_order:
                    self.turn_order.remove(key)
            if self.state in (self.ACTIVE, self.JOINING):
                self.state = self.DISSOLVING
                self.message = "Participantes retirados por falta de actividad"
        for key, item in list(self.requests.items()):
            if now - item.get("requested_at", now) > grace:
                self.requests.pop(key, None)
        if self.last_activity and now - self.last_activity > idle:
            self.state = self.IDLE
            self.participants.clear()
            self.turn_order.clear()
            self.requests.clear()
            self.events.clear()
            self.message = ""
        elif self.state == self.DISSOLVING and len(self.participants) < minimum:
            self.state = self.IDLE
            self.message = ""

    def snapshot(self) -> dict:
        with self.lock:
            now = time.time()
            self._expire(now)
            # La actualización tardía de RadioID puede cambiar la clave de una
            # estación. Normalizamos el orden y agregamos cualquier miembro
            # que todavía no estuviera en la cola.
            keys = list(dict.fromkeys(key for key in self.turn_order if key in self.participants))
            keys.extend(key for key in self.participants if key not in keys)
            self.turn_order = keys
            ordered = [(key, self.participants[key]) for key in keys]
            # Una estación nueva puede estar transmitiendo mientras solicita
            # permiso: también debe ocupar el centro aunque aún no integre la
            # ronda formal.
            active = self.participants.get(self.active_key) or self.requests.get(self.active_key)
            ring = [{**item, "key": key} for key, item in ordered if key != self.active_key]
            next_station = None
            turn_anchor = self.active_key if self.active_key in keys else self.last_transmitter_key
            if ordered and turn_anchor:
                if turn_anchor in keys:
                    next_station = self.participants.get(keys[(keys.index(turn_anchor) + 1) % len(keys)])
            return {
                "enabled": bool(self.config_getter().get("round_enabled", False)),
                "visual_enabled": bool(self.config_getter().get("round_visual_enabled", True)),
                "state": self.state,
                "talkgroup": self.talkgroup,
                "active": self.state in (self.ACTIVE, self.JOINING, self.DISSOLVING),
                "message": self.message,
                "round_number": self.round_number,
                "active_station": deepcopy(active) if active else None,
                "participants": deepcopy(ring),
                "next_station": deepcopy(next_station) if next_station else None,
                "permission_requests": deepcopy(list(self.requests.values())),
            }

    def profile_updated(self, contact: dict) -> None:
        """Actualiza los nombres que RadioID resuelve después del inicio del TX."""
        station = self._station(contact)
        key = self._key(station)
        with self.lock:
            # Una cabecera puede llegar sin DMR ID y RadioID lo completa unos
            # instantes después. Se migra la clave de la distintiva al ID para
            # que los siguientes turnos no creen un participante duplicado.
            for item_key, item in list(self.participants.items()):
                if item_key == key or (station["callsign"] != "—" and item.get("callsign") == station["callsign"]):
                    item.update(station)
                    if item_key != key and key and key != "—":
                        self.participants[key] = item
                        del self.participants[item_key]
                        self.turn_order = [key if value == item_key else value for value in self.turn_order]
                        for event in self.events:
                            if event["key"] == item_key:
                                event["key"] = key
                        if self.active_key == item_key:
                            self.active_key = key
            for item_key, item in self.requests.items():
                if item_key == key or (station["callsign"] != "—" and item.get("callsign") == station["callsign"]):
                    item.update(station)

    def simulate_demo(self) -> dict:
        """Genera una rueda ficticia para probar la interfaz sin radio conectada."""
        self.reset()
        base = time.time() - 45
        demo = [
            ("2141001", "EA1RDA", "Ana"), ("2141002", "EA2RDA", "Bruno"),
            ("2141003", "EA3RDA", "Carla"), ("2141001", "EA1RDA", "Ana"),
            ("2141002", "EA2RDA", "Bruno"), ("2141003", "EA3RDA", "Carla"),
        ]
        for index, (dmr_id, callsign, name) in enumerate(demo):
            self.transmission_started({"dmr_id": dmr_id, "callsign": callsign, "name": name, "talkgroup": "214", "country": "Spain"}, base + index * 7)
        return self.snapshot()
