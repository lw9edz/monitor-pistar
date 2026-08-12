"""Consulta RadioID y conserva únicamente resultados confirmados en caché local."""
from __future__ import annotations

import json
import queue
import threading
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class RadioIDResolver:
    """Resuelve en segundo plano para no demorar la lectura del módem."""

    API_URL = "https://radioid.net/api/users"

    def __init__(self, callback):
        self.callback = callback
        self.pending: queue.Queue[tuple[str, dict]] = queue.Queue()
        self.cache_path = Path(__file__).resolve().parent / "identity_cache.json"
        try:
            self.cache: dict[str, dict] = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.cache = {}
        self.queued: set[str] = set()
        self.lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True, name="radioid-resolver").start()

    def resolve(self, dmr_id: str, callsign: str | None = None):
        if dmr_id.isdigit():
            lookup_key, query = f"id:{dmr_id}", {"id": dmr_id, "id_sel": "="}
        elif callsign and callsign != "—":
            call = callsign.upper()
            lookup_key, query = f"call:{call}", {"callsign": call, "callsign_sel": "="}
        else:
            return
        with self.lock:
            cached = self.cache.get(lookup_key)
            # Las cachés antiguas solo guardaban "name"; se renuevan una vez
            # para obtener nombre y apellido cuando RadioID los publica.
            if cached and cached.get("full_name"):
                self.callback(lookup_key, cached)
            elif lookup_key not in self.queued:
                self.queued.add(lookup_key)
                self.pending.put((lookup_key, query))

    def _run(self):
        while True:
            lookup_key, query = self.pending.get()
            profile, cacheable = self._lookup(query)
            with self.lock:
                self.queued.discard(lookup_key)
                if cacheable:
                    self.cache[lookup_key] = profile
                    self._save_cache()
            self.callback(lookup_key, profile)

    def _save_cache(self):
        try:
            temporary = self.cache_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.cache_path)
        except OSError:
            pass

    def _lookup(self, query_params: dict) -> tuple[dict, bool]:
        request = Request(
            f"{self.API_URL}?{urlencode({**query_params, 'page': 1})}",
            headers={"Accept": "application/json", "User-Agent": "PiStarDMRMonitor/1.0 (personal dashboard)"},
        )
        try:
            with urlopen(request, timeout=6) as response:
                results = json.load(response).get("results", [])
            if not results:
                return self._unresolved(), True
            user = results[0]
            full_name = " ".join(filter(None, [user.get("fname"), user.get("lname")])).strip()
            name = full_name or user.get("name") or "Sin resolver"
            return {
                "name": name or "Sin resolver", "callsign": user.get("callsign"),
                "dmr_id": str(user.get("id") or ""), "country": user.get("country"),
                "full_name": True,
            }, True
        except Exception:
            # Los errores temporales de Internet no contaminan la caché permanente.
            return self._unresolved(), False

    @staticmethod
    def _unresolved() -> dict:
        return {"name": "Sin resolver", "callsign": None, "dmr_id": None, "country": None}
