"""Catálogo, estados e instalación local de plugins del monitor."""
from __future__ import annotations

import importlib.util
import io
import json
import re
import shutil
import tempfile
import threading
import zipfile
from pathlib import Path


class PluginManager:
    """Administra plugins integrados y paquetes locales explícitamente instalados."""

    CATALOG = {
        "tg_activity": {"name": "Actividad por TG", "description": "Registra tiempo TX por estación y TG con vistas por hora, día, semana, mes y año.", "icon": "TG"},
        "ponchos": {"name": "Ponchos", "description": "Avisos progresivos y estadísticas de transmisiones prolongadas.", "icon": "TX"},
        "listening": {"name": "A la escucha", "description": "Separa las transmisiones breves del historial principal.", "icon": "RX"},
        "station_registry": {"name": "Registro de estaciones", "description": "Guarda estaciones, resuelve países y conserva banderas locales.", "icon": "ID"},
        "dmr_round": {"name": "Rueda DMR", "description": "Detecta rondas, turnos y solicitudes de incorporación en un TG.", "icon": "TG"},
        "clocks": {"name": "Reloj", "description": "Muestra las horas local y UTC en la cabecera del monitor.", "icon": "UTC"},
        "identity": {"name": "Identificación", "description": "Habilita la base local de contactos y la actualización ENACOM.", "icon": "ID"},
        "alerts": {"name": "Alertas", "description": "Reproduce alertas sonoras al detectar una transmisión.", "icon": "SND"},
    }
    PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_-]{2,48}$")
    MAX_ARCHIVE_BYTES = 5 * 1024 * 1024
    MAX_UNPACKED_BYTES = 20 * 1024 * 1024
    MAX_FILES = 80

    def __init__(self, base_dir: Path, config_getter):
        self.path = base_dir / "plugins.json"
        self.plugins_dir = base_dir / "plugins"
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.config_getter = config_getter
        self.lock = threading.Lock()
        self.external_catalog = self._discover_external()
        self.load_errors: dict[str, str] = {}
        self.states = self._load()

    def _catalog(self) -> dict:
        return {**self.CATALOG, **self.external_catalog}

    def _discover_external(self) -> dict:
        catalog = {}
        for manifest_path in self.plugins_dir.glob("*/plugin.json"):
            try:
                manifest = self._validate_manifest(json.loads(manifest_path.read_text(encoding="utf-8")), external=True)
                catalog[manifest["id"]] = {**manifest, "external": True}
            except (OSError, ValueError, json.JSONDecodeError):
                continue
        return catalog

    def _load(self) -> dict[str, dict[str, bool]]:
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            stored = {}
        config = self.config_getter()
        defaults = {
            "ponchos": bool(config.get("poncho_enabled", True)), "listening": bool(config.get("listen_enabled", True)),
            "station_registry": bool(config.get("station_registry_enabled", False)), "dmr_round": bool(config.get("round_enabled", False)),
            "clocks": True, "identity": True, "alerts": True, "tg_activity": False,
        }
        states = {}
        for plugin_id in self._catalog():
            row = stored.get(plugin_id, {}) if isinstance(stored, dict) else {}
            states[plugin_id] = {"installed": bool(row.get("installed", True)), "enabled": bool(row.get("enabled", defaults.get(plugin_id, True)))}
        return states

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.states, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    @classmethod
    def _safe_relative_path(cls, value: str) -> Path:
        path = Path(value)
        if not value or path.is_absolute() or ".." in path.parts:
            raise ValueError("El paquete contiene una ruta no permitida")
        return path

    def _validate_manifest(self, manifest: dict, external: bool = False) -> dict:
        if not isinstance(manifest, dict):
            raise ValueError("plugin.json debe contener un objeto JSON")
        plugin_id = str(manifest.get("id") or "")
        if not self.PLUGIN_ID.fullmatch(plugin_id) or plugin_id in self.CATALOG:
            raise ValueError("Identificador de plugin inválido o reservado")
        result = {
            "id": plugin_id,
            "name": str(manifest.get("name") or plugin_id)[:80],
            "description": str(manifest.get("description") or "Plugin instalado localmente.")[:240],
            "icon": str(manifest.get("icon") or "EXT")[:8],
            "version": str(manifest.get("version") or "1.0.0")[:32],
        }
        for key, suffix in (("backend", ".py"), ("frontend", ".js")):
            value = manifest.get(key)
            if value:
                path = self._safe_relative_path(str(value))
                if path.suffix.lower() != suffix:
                    raise ValueError(f"{key} debe apuntar a un archivo {suffix}")
                result[key] = path.as_posix()
        if external and not (result.get("backend") or result.get("frontend")):
            raise ValueError("El plugin debe incluir backend.py o frontend.js")
        return result

    def install_archive(self, raw_archive: bytes) -> dict:
        """Instala un ZIP local sin ejecutar su código durante la carga."""
        if not raw_archive or len(raw_archive) > self.MAX_ARCHIVE_BYTES:
            raise ValueError("El paquete debe ser un ZIP de hasta 5 MB")
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw_archive))
        except zipfile.BadZipFile as exc:
            raise ValueError("El archivo no es un ZIP válido") from exc
        with archive:
            infos = archive.infolist()
            if len(infos) > self.MAX_FILES or sum(item.file_size for item in infos) > self.MAX_UNPACKED_BYTES:
                raise ValueError("El paquete excede los límites permitidos")
            names = [item.filename for item in infos if not item.is_dir()]
            if "plugin.json" not in names:
                raise ValueError("El ZIP debe incluir plugin.json en su carpeta raíz")
            for name in names:
                self._safe_relative_path(name)
            try:
                manifest = self._validate_manifest(json.loads(archive.read("plugin.json").decode("utf-8")), external=True)
            except UnicodeDecodeError as exc:
                raise ValueError("plugin.json debe estar codificado en UTF-8") from exc
            for asset in (manifest.get("backend"), manifest.get("frontend")):
                if asset and asset not in names:
                    raise ValueError(f"Falta el archivo declarado: {asset}")
            staging = Path(tempfile.mkdtemp(prefix="plugin-", dir=self.plugins_dir))
            backup = None
            target_dir = self.plugins_dir / manifest["id"]
            try:
                for item in infos:
                    if item.is_dir():
                        continue
                    target = staging / self._safe_relative_path(item.filename)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(item))
                if target_dir.exists():
                    backup = self.plugins_dir / f".{manifest['id']}.backup"
                    if backup.exists():
                        shutil.rmtree(backup)
                    target_dir.replace(backup)
                staging.replace(target_dir)
                if backup and backup.exists():
                    shutil.rmtree(backup)
            except Exception:
                shutil.rmtree(staging, ignore_errors=True)
                if backup and backup.exists() and not target_dir.exists():
                    backup.replace(target_dir)
                raise
        with self.lock:
            self.external_catalog[manifest["id"]] = {**manifest, "external": True}
            self.states[manifest["id"]] = {"installed": True, "enabled": True}
            self._save()
        return self._plugin(manifest["id"])

    def snapshot(self) -> list[dict]:
        with self.lock:
            catalog = self._catalog()
            return [{"id": plugin_id, **definition, **self.states[plugin_id], "load_error": self.load_errors.get(plugin_id, "")} for plugin_id, definition in catalog.items()]

    def enabled_map(self) -> dict[str, bool]:
        with self.lock:
            return {plugin_id: row["installed"] and row["enabled"] for plugin_id, row in self.states.items()}

    def is_enabled(self, plugin_id: str) -> bool:
        return self.enabled_map().get(plugin_id, False)

    def install(self, plugin_id: str) -> dict | None:
        with self.lock:
            state = self.states.get(plugin_id)
            if state is None: return None
            state.update(installed=True, enabled=True); self._save()
        return self._plugin(plugin_id)

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict | None:
        with self.lock:
            state = self.states.get(plugin_id)
            if state is None or not state["installed"]: return None
            state["enabled"] = bool(enabled); self._save()
        return self._plugin(plugin_id)

    def uninstall(self, plugin_id: str) -> dict | None:
        with self.lock:
            state = self.states.get(plugin_id)
            if state is None: return None
            state.update(installed=False, enabled=False); self._save()
        return self._plugin(plugin_id)

    def _plugin(self, plugin_id: str) -> dict:
        with self.lock:
            return {"id": plugin_id, **self._catalog()[plugin_id], **self.states[plugin_id], "load_error": self.load_errors.get(plugin_id, "")}

    def external_asset_path(self, plugin_id: str, asset: str) -> Path | None:
        """Devuelve sólo recursos que permanezcan dentro del paquete instalado."""
        with self.lock:
            if plugin_id not in self.external_catalog:
                return None
        try:
            candidate = (self.plugins_dir / plugin_id / self._safe_relative_path(asset)).resolve()
            root = (self.plugins_dir / plugin_id).resolve()
            return candidate if candidate.is_file() and root in candidate.parents else None
        except ValueError:
            return None

    def load_external_backends(self, app, context: dict) -> None:
        """Carga los backends instalados al inicio; cada paquete define register()."""
        for plugin_id, manifest in self.external_catalog.items():
            if not self.is_enabled(plugin_id) or not manifest.get("backend"):
                continue
            path = self.plugins_dir / plugin_id / manifest["backend"]
            try:
                spec = importlib.util.spec_from_file_location(f"monitor_plugin_{plugin_id}", path)
                if spec is None or spec.loader is None:
                    raise ValueError("No se pudo cargar el módulo")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                register = getattr(module, "register", None)
                if not callable(register):
                    raise ValueError("backend.py debe definir register(app, context)")
                register(app, context)
            except Exception as exc:
                self.load_errors[plugin_id] = str(exc)
