"""Registro persistente de actividad por TG, estación y duración de TX."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path


class TGActivityLog:
    """Conserva cada TX hasta que el operador purga el registro manualmente."""

    def __init__(self, base_dir: Path):
        self.path = base_dir / "tg_activity_log.json"
        self.lock = threading.RLock()
        self.data = self._load()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("events"), list):
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return {"events": []}

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _station_key(event: dict) -> str:
        return str(event.get("dmr_id") or event.get("callsign") or "")

    def record(self, contact: dict) -> None:
        """Registra una TX ya terminada; una TX sin estación o TG no es válida."""
        station = str(contact.get("dmr_id") or contact.get("callsign") or "")
        talkgroup = str(contact.get("talkgroup") or "")
        duration = max(0.0, float(contact.get("duration_seconds") or 0))
        if not station or not talkgroup or talkgroup == "—" or duration <= 0:
            return
        now = self._now()
        event = {
            "at": now.isoformat(), "talkgroup": talkgroup, "station": station,
            "callsign": str(contact.get("callsign") or "—"), "dmr_id": str(contact.get("dmr_id") or ""),
            "name": str(contact.get("name") or ""), "duration_seconds": round(duration, 2),
        }
        with self.lock:
            self.data["events"].append(event)
            self._save()

    @staticmethod
    def _period_start(now: datetime, period: str) -> datetime:
        if period == "hour":
            return now.replace(minute=0, second=0, microsecond=0)
        if period == "day":
            return now.replace(hour=0, minute=0, second=0, microsecond=0)
        if period == "week":
            day = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return day.replace(day=day.day) - __import__("datetime").timedelta(days=day.weekday())
        if period == "month":
            return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if period == "year":
            return now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        raise ValueError("Período inválido")

    def snapshot(self, talkgroup: str | None = None, period: str = "day", limit: int = 10) -> dict:
        now = self._now()
        start = self._period_start(now, period)
        selected_tg = str(talkgroup or "")
        with self.lock:
            events = list(self.data["events"])
        totals: dict[tuple[str, str], dict] = {}
        all_totals: dict[tuple[str, str], dict] = {}
        for event in events:
            if selected_tg and event.get("talkgroup") != selected_tg:
                continue
            try:
                at = datetime.fromisoformat(str(event["at"]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            key = (str(event.get("talkgroup") or ""), self._station_key(event))
            if not key[1]:
                continue
            row = all_totals.setdefault(key, {"talkgroup": key[0], "callsign": event.get("callsign") or "—", "dmr_id": event.get("dmr_id") or "", "name": event.get("name") or "", "transmissions": 0, "total_seconds": 0.0, "first_seen": at, "last_seen": at})
            row["transmissions"] += 1
            row["total_seconds"] += float(event.get("duration_seconds") or 0)
            row["first_seen"] = min(row["first_seen"], at)
            row["last_seen"] = max(row["last_seen"], at)
            if at >= start:
                period_row = totals.setdefault(key, {**row, "transmissions": 0, "total_seconds": 0.0})
                period_row["transmissions"] += 1
                period_row["total_seconds"] += float(event.get("duration_seconds") or 0)
                period_row["last_seen"] = max(period_row["last_seen"], at)
        # Se requiere historial total de al menos dos TX en el mismo TG.
        rows = []
        for key, row in totals.items():
            lifetime = all_totals[key]
            if lifetime["transmissions"] < 2:
                continue
            rows.append({**row, "lifetime_transmissions": lifetime["transmissions"], "first_seen": lifetime["first_seen"].isoformat(), "last_seen": lifetime["last_seen"].isoformat(), "active_for_seconds": max(0, int((now - lifetime["first_seen"]).total_seconds()))})
        rows.sort(key=lambda row: (row["total_seconds"], row["transmissions"]), reverse=True)
        qualified = [row for row in all_totals.values() if row["transmissions"] >= 2]
        first = min((row["first_seen"] for row in qualified), default=None)
        last = max((row["last_seen"] for row in qualified), default=None)
        talkgroups = sorted({str(event.get("talkgroup") or "") for event in events if event.get("talkgroup")})
        return {"period": period, "talkgroup": selected_tg, "rows": rows[:limit], "talkgroups": talkgroups, "events": len(events), "qualified_stations": len(qualified), "first_seen": first.isoformat() if first else None, "last_seen": last.isoformat() if last else None, "active_for_seconds": max(0, int((now - first).total_seconds())) if first else 0}

    def clear(self, talkgroup: str | None = None) -> int:
        """Purga todo el registro o sólo un TG, exclusivamente por acción manual."""
        target = str(talkgroup or "")
        with self.lock:
            before = len(self.data["events"])
            self.data["events"] = [event for event in self.data["events"] if target and str(event.get("talkgroup") or "") != target]
            removed = before - len(self.data["events"])
            if removed:
                self._save()
        return removed
