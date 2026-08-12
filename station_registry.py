"""Registro local de estaciones recientes y caché de banderas."""
from __future__ import annotations

import json
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


class StationRegistry:
    """Mantiene estaciones únicas y descarga sus banderas sin bloquear DMR."""

    # RadioID usa estos nombres con frecuencia. Esta tabla permite mostrar y
    # descargar las banderas más comunes aun cuando RestCountries no responda.
    COUNTRY_CODES = {
        "argentina": "ar", "argentina republic": "ar", "australia": "au",
        "belgium": "be", "brazil": "br", "brasil": "br", "canada": "ca", "chile": "cl",
        "china": "cn", "colombia": "co", "costa rica": "cr", "dominican republic": "do",
        "ecuador": "ec", "france": "fr", "germany": "de", "guatemala": "gt",
        "india": "in", "indonesia": "id", "israel": "il", "italy": "it", "japan": "jp",
        "mexico": "mx", "new zealand": "nz", "norway": "no", "pakistan": "pk", "panama": "pa",
        "peru": "pe", "portugal": "pt", "puerto rico": "pr", "russia": "ru", "russian federation": "ru",
        "south africa": "za", "south korea": "kr", "spain": "es",
        "trinidad and tobago": "tt", "united kingdom": "gb",
        "united states": "us", "united states of america": "us", "uruguay": "uy",
        "venezuela": "ve", "turkiye": "tr", "turkey": "tr",
    }
    COUNTRY_ALIASES = {
        "Argentina Republic": "Argentina", "Korea Republic of": "South Korea",
        "Iran Islamic Republic of": "Iran", "Moldova Republic of": "Moldova",
        "Tanzania United Republic of": "Tanzania", "Venezuela Bolivarian Republic of": "Venezuela",
    }

    def __init__(self, base_dir: Path, config_getter):
        self.config_getter = config_getter
        self.path = base_dir / "stations_recent.json"
        self.flags_registry_path = base_dir / "flags_registry.json"
        self.flags_dir = base_dir / "banderas"
        self.flags_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.in_flight_countries: set[str] = set()
        self.last_errors: dict[str, str] = {}
        try:
            loaded_flags = json.loads(self.flags_registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded_flags = {}
        self.flag_records = loaded_flags if isinstance(loaded_flags, dict) else {}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded = []
        self.stations = self._deduplicate(loaded) if isinstance(loaded, list) else []
        if isinstance(loaded, list) and len(self.stations) != len(loaded):
            self._save()
        self._bootstrap_flag_records()
        if self._enabled():
            for country in {str(row.get("country") or "") for row in self.stations}:
                if country:
                    self._queue_flag(country)

    def _enabled(self) -> bool:
        return bool(self.config_getter().get("station_registry_enabled", False))

    @staticmethod
    def _key(contact: dict) -> str:
        dmr_id = str(contact.get("dmr_id") or "")
        return dmr_id if dmr_id.isdigit() else str(contact.get("callsign") or "").upper()

    def _deduplicate(self, rows: list[dict]) -> list[dict]:
        unique: list[dict] = []
        keys: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = self._key(row)
            if not key or key in keys:
                continue
            keys.add(key)
            unique.append(row)
        return unique

    @classmethod
    def _known_code(cls, country: str) -> str:
        return cls.COUNTRY_CODES.get(cls._country_key(country), "")

    @staticmethod
    def _country_key(country: str) -> str:
        normalized = unicodedata.normalize("NFKD", str(country or "")).encode("ascii", "ignore").decode()
        return " ".join(normalized.lower().split())

    def flag_code_for(self, contact: dict) -> str:
        """Obtiene el código ya conocido para que el dashboard no adivine prefijos."""
        key = self._key(contact)
        with self.lock:
            row = next((item for item in self.stations if self._key(item) == key), None)
        return str((row or {}).get("flag_code") or self._known_code(contact.get("country") or ""))

    def record(self, contact: dict) -> None:
        if not self._enabled():
            return
        key = self._key(contact)
        if not key:
            return
        country = str(contact.get("country") or "")
        item = {
            "dmr_id": str(contact.get("dmr_id") or "—"),
            "callsign": str(contact.get("callsign") or "—").upper(),
            "name": str(contact.get("name") or "Sin resolver"),
            "country": country,
            "talkgroup": str(contact.get("talkgroup") or "—"),
            "flag_code": self._known_code(country),
            "updated_at": datetime.now().isoformat(),
        }
        with self.lock:
            previous = next((row for row in self.stations if self._key(row) == key), {})
            if previous.get("country") == country:
                item["flag_code"] = previous.get("flag_code") or item["flag_code"]
            self.stations = [row for row in self.stations if self._key(row) != key]
            self.stations.insert(0, item)
            limit = min(100, max(1, int(self.config_getter().get("station_registry_limit", 10))))
            self.stations = self.stations[:limit]
            self._save()
        if country:
            self._queue_flag(country)
        else:
            threading.Thread(target=self._enrich, args=(key, item), daemon=True, name="station-enrichment").start()

    def _queue_flag(self, country: str) -> None:
        with self.lock:
            if country in self.in_flight_countries:
                return
            self.in_flight_countries.add(country)
        threading.Thread(target=self._ensure_flag_worker, args=(country,), daemon=True, name="flag-cache").start()

    def _ensure_flag_worker(self, country: str) -> None:
        try:
            self.ensure_flag(country)
        finally:
            with self.lock:
                self.in_flight_countries.discard(country)

    def _enrich(self, key: str, item: dict) -> None:
        """Respaldo para contactos que todavía no fueron resueltos por RadioID."""
        try:
            query = urlencode({"id": item["dmr_id"], "id_sel": "="}) if item["dmr_id"].isdigit() else urlencode({"callsign": item["callsign"], "callsign_sel": "="})
            request = Request(f"https://radioid.net/api/users?{query}&page=1", headers={"User-Agent": "PiStarDMRMonitor/1.0"})
            with urlopen(request, timeout=6) as response:
                rows = json.load(response).get("results", [])
            if not rows:
                return
            user = rows[0]
            country = str(user.get("country") or "")
            name = " ".join(filter(None, [user.get("fname"), user.get("lname")])).strip() or str(user.get("name") or item["name"])
            with self.lock:
                for row in self.stations:
                    if self._key(row) == key:
                        row.update(country=country, name=name, callsign=str(user.get("callsign") or row["callsign"]).upper(), dmr_id=str(user.get("id") or row["dmr_id"]), flag_code=self._known_code(country))
                        self._save()
                        break
            if country:
                self._queue_flag(country)
        except Exception as exc:
            self._set_error("RadioID", exc)

    def _set_error(self, country: str, exc: Exception | str) -> None:
        with self.lock:
            self.last_errors[country] = str(exc)

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.stations, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def _save_flag_records(self) -> None:
        temporary = self.flags_registry_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.flag_records, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.flags_registry_path)

    def _bootstrap_flag_records(self) -> None:
        """Registra las banderas que ya existían antes del registro detallado."""
        changed = False
        for file in self.flags_dir.glob("*.*"):
            if file.suffix.lower() not in (".png", ".svg") or len(file.stem) != 2:
                continue
            code = file.stem.lower()
            countries = sorted({str(row.get("country") or "") for row in self.stations if str(row.get("flag_code") or self._known_code(row.get("country") or "")) == code} - {""})
            if code not in self.flag_records:
                self.flag_records[code] = {"code": code, "countries": countries, "filename": file.name, "source": "Caché local existente", "created_at": datetime.fromtimestamp(file.stat().st_mtime).isoformat()}
                changed = True
        if changed:
            self._save_flag_records()

    def _record_flag(self, country: str, code: str, extension: str, source: str) -> None:
        filename = f"{code}{extension}"
        with self.lock:
            previous = self.flag_records.get(code, {})
            countries = set(previous.get("countries") or [])
            if country:
                countries.add(country)
            self.flag_records[code] = {"code": code, "countries": sorted(countries), "filename": filename, "source": source, "created_at": previous.get("created_at") or datetime.now().isoformat()}
            self._save_flag_records()

    def _flag_exists(self, code: str) -> bool:
        return (self.flags_dir / f"{code}.png").exists() or (self.flags_dir / f"{code}.svg").exists()

    def purge_resolved(self, country: str | None = None) -> int:
        """Conserva sólo estaciones que todavía no tienen una bandera local."""
        with self.lock:
            previous = len(self.stations)
            self.stations = [
                row for row in self.stations
                if not (
                    (country is None or row.get("country") == country)
                    and row.get("flag_code")
                    and self._flag_exists(str(row["flag_code"]))
                )
            ]
            removed = previous - len(self.stations)
            if removed:
                self._save()
            return removed

    def _resolve_country_code(self, country: str) -> str:
        known = self._known_code(country)
        if known:
            return known
        lookup = self.COUNTRY_ALIASES.get(country, country)
        key = self._country_key(lookup)
        errors = []
        try:
            request = Request(f"https://restcountries.com/v3.1/name/{quote(lookup, safe='')}?fields=cca2,name", headers={"Accept": "application/json", "User-Agent": "PiStarDMRMonitor/1.0"})
            with urlopen(request, timeout=8) as response:
                rows = json.load(response)
            for row in rows if isinstance(rows, list) else []:
                code = str(row.get("cca2") or "").lower()
                names = [row.get("name", {}).get("common", ""), row.get("name", {}).get("official", "")]
                if code and any(self._country_key(name) == key for name in names):
                    return code
        except Exception as exc:
            errors.append(f"REST Countries: {exc}")
        try:
            request = Request("https://raw.githubusercontent.com/mledoze/countries/master/countries.json", headers={"Accept": "application/json", "User-Agent": "PiStarDMRMonitor/1.0"})
            with urlopen(request, timeout=10) as response:
                rows = json.load(response)
            for row in rows if isinstance(rows, list) else []:
                name = row.get("name") or {}
                names = [name.get("common", ""), name.get("official", "")]
                names.extend(value.get("common", "") for value in (row.get("translations") or {}).values() if isinstance(value, dict))
                code = str(row.get("cca2") or "").lower()
                if code and any(self._country_key(item) == key for item in names):
                    return code
        except Exception as exc:
            errors.append(f"mledoze/countries: {exc}")
        try:
            request = Request("https://raw.githubusercontent.com/lukes/ISO-3166-Countries-with-Regional-Codes/master/all/all.json", headers={"Accept": "application/json", "User-Agent": "PiStarDMRMonitor/1.0"})
            with urlopen(request, timeout=10) as response:
                rows = json.load(response)
            for row in rows if isinstance(rows, list) else []:
                code = str(row.get("alpha-2") or row.get("alpha2") or "").lower()
                names = [row.get("name", ""), row.get("region", "")]
                if code and any(self._country_key(item) == key for item in names):
                    return code
        except Exception as exc:
            errors.append(f"ISO-3166 GitHub: {exc}")
        raise ValueError("No se encontró código ISO en los catálogos consultados: " + " | ".join(errors))

    @staticmethod
    def _twemoji_flag_url(code: str) -> str:
        """Convierte un ISO alpha-2 en los dos indicadores regionales emoji."""
        points = "-".join(f"{0x1F1E6 + ord(letter) - ord('A'):x}" for letter in code.upper())
        return f"https://raw.githubusercontent.com/twitter/twemoji/master/assets/svg/{points}.svg"

    def _write_generated_flag(self, code: str) -> None:
        """Último recurso local cuando ningún proveedor externo está disponible."""
        # El color estable permite reconocer el mismo país sin afirmar que es
        # una bandera oficial cuando no se pudo recuperar su diseño real.
        palette = ("#17577b", "#7a2637", "#246845", "#6e4d19", "#483575", "#2c6070")
        color = palette[sum(ord(letter) for letter in code) % len(palette)]
        svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="80" height="54" viewBox="0 0 80 54">
<rect width="80" height="54" rx="4" fill="{color}"/><path d="M0 9h80M0 27h80M0 45h80" stroke="#ffffff" stroke-opacity=".2" stroke-width="2"/>
<text x="40" y="34" text-anchor="middle" font-family="sans-serif" font-size="21" font-weight="700" fill="#fff">{code.upper()}</text></svg>'''
        target = self.flags_dir / f"{code}.svg"
        temporary = target.with_suffix(".tmp")
        temporary.write_text(svg, encoding="utf-8")
        temporary.replace(target)

    def _download_flag(self, code: str) -> tuple[str, str]:
        """Prueba varios proveedores y devuelve el tipo de recurso guardado."""
        sources = (
            (f"https://flagcdn.com/w80/{code}.png", ".png", "FlagCDN PNG"),
            (f"https://flagsapi.com/{code.upper()}/flat/64.png", ".png", "FlagsAPI"),
            (f"https://flagcdn.com/{code}.svg", ".svg", "FlagCDN SVG"),
            (self._twemoji_flag_url(code), ".svg", "Twemoji"),
            (f"https://raw.githubusercontent.com/lipis/flag-icons/main/flags/4x3/{code}.svg", ".svg", "Flag Icons"),
        )
        for url, extension, source_name in sources:
            try:
                request = Request(url, headers={"User-Agent": "PiStarDMRMonitor/1.0"})
                with urlopen(request, timeout=8) as response:
                    image = response.read()
                if not image:
                    raise ValueError("respuesta vacía")
                target = self.flags_dir / f"{code}{extension}"
                temporary = target.with_suffix(".tmp")
                temporary.write_bytes(image)
                temporary.replace(target)
                return extension, source_name
            except Exception:
                continue
        self._write_generated_flag(code)
        return ".svg", "Insignia local generada"

    def ensure_flag(self, country: str) -> bool:
        """Obtiene/descarga la bandera y actualiza todas las estaciones del país."""
        if not country:
            return False
        try:
            code = self._resolve_country_code(country)
            if not code:
                raise ValueError("No se encontró código ISO de dos letras")
            png = self.flags_dir / f"{code}.png"
            svg = self.flags_dir / f"{code}.svg"
            created_now = not png.exists() and not svg.exists()
            if png.exists():
                extension, source = ".png", str(self.flag_records.get(code, {}).get("source") or "Caché local")
            elif svg.exists():
                extension, source = ".svg", str(self.flag_records.get(code, {}).get("source") or "Caché local")
            else:
                extension, source = self._download_flag(code)
            self._record_flag(country, code, extension, source)
            with self.lock:
                self.last_errors.pop(country, None)
                changed = False
                for row in self.stations:
                    if row.get("country") == country and row.get("flag_code") != code:
                        row["flag_code"] = code
                        changed = True
                if changed:
                    self._save()
            if created_now and self.config_getter().get("station_registry_auto_purge", True):
                self.purge_resolved(country)
            return True
        except Exception as exc:
            self._set_error(country, exc)
            return False

    def refresh(self) -> dict:
        if not self._enabled():
            return {"ok": False, "message": "El registro de estaciones está deshabilitado"}
        with self.lock:
            countries = {str(row.get("country") or "") for row in self.stations}
        completed = sum(1 for country in countries if country and self.ensure_flag(country))
        with self.lock:
            errors = dict(self.last_errors)
        message = f"Registro actualizado: {completed} bandera(s) disponible(s)"
        if errors:
            message += f"; {len(errors)} país(es) no se pudieron descargar"
        return {"ok": not errors, "message": message, "stations": self.snapshot(), "errors": errors}

    def snapshot(self) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.stations]

    def flags_snapshot(self) -> list[dict]:
        with self.lock:
            return sorted((dict(row) for row in self.flag_records.values()), key=lambda row: row.get("created_at", ""), reverse=True)

    def status(self) -> dict:
        with self.lock:
            pending = sum(1 for row in self.stations if not row.get("flag_code"))
            flags_created = len({item.name for item in self.flags_dir.glob("*.*") if item.suffix.lower() in (".png", ".svg")})
            return {"count": len(self.stations), "pending_flags": pending, "flags_created": flags_created, "limit": int(self.config_getter().get("station_registry_limit", 10)), "errors": dict(self.last_errors)}
