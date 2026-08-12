"""Importador acotado del listado público de radioaficionados de ENACOM."""
from __future__ import annotations

import html
import http.cookiejar
import json
import re
import ssl
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPSHandler, Request, build_opener

ENACOM_URL = "https://hertz.enacom.gob.ar/se/portal/arg/publico/ListadoRadioaficionado.php"
ENACOM_INTERMEDIATE_CERT = Path(__file__).resolve().parent / "certificates" / "sectigo-public-server-authentication-ca-dv-r36.pem"
CALL_PATTERN = re.compile(r"\b(?:LU|LW|AY|AZ)\d[A-Z]{1,4}\b", re.I)


class TableReader(HTMLParser):
    def __init__(self):
        super().__init__(); self.rows = []; self.row = []; self.cell = []; self.in_cell = False
    def handle_starttag(self, tag, attrs):
        if tag == "tr": self.row = []
        elif tag in ("td", "th"): self.in_cell = True; self.cell = []
    def handle_data(self, data):
        if self.in_cell: self.cell.append(data)
    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.row.append(" ".join(self.cell).strip()); self.in_cell = False
        elif tag == "tr" and self.row: self.rows.append(self.row)


def enacom_ssl_context() -> ssl.SSLContext:
    """Completa la cadena que el servidor oficial de ENACOM entrega incompleta."""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=ENACOM_INTERMEDIATE_CERT)
    return context


def download_enacom_listing() -> str:
    """Envía el formulario actual de ENACOM, que requiere sesión y token CSRF."""
    opener = build_opener(
        HTTPCookieProcessor(http.cookiejar.CookieJar()),
        HTTPSHandler(context=enacom_ssl_context()),
    )
    headers = {"User-Agent": "PiStarDMRMonitor/1.0 personal dashboard"}
    with opener.open(Request(ENACOM_URL, headers=headers), timeout=45) as response:
        form_page = response.read().decode(response.headers.get_content_charset() or "utf-8", errors="replace")
    token = re.search(r'name=["\']csrf_token["\']\s+value=["\']([^"\']+)', form_page, re.I)
    if not token:
        raise RuntimeError("ENACOM no entregó el token de consulta del listado")
    payload = urlencode({"csrf_token": token.group(1), "mostrarTodos": "1"}).encode()
    headers.update({"Content-Type": "application/x-www-form-urlencoded", "Referer": ENACOM_URL})
    with opener.open(Request(ENACOM_URL, data=payload, headers=headers), timeout=90) as response:
        return response.read().decode(response.headers.get_content_charset() or "utf-8", errors="replace")


def update_argentina(output_path: Path) -> int:
    """Descarga el listado y conserva solamente distintivo y nombre si está disponible."""
    page = download_enacom_listing()
    reader = TableReader(); reader.feed(page)
    records: dict[str, str] = {}
    for row in reader.rows:
        joined = " ".join(row).upper()
        match = CALL_PATTERN.search(joined)
        if not match: continue
        call = match.group(0).upper()
        # El listado puede cambiar columnas: se conserva texto no vacío de la fila como nombre.
        candidates = [cell.strip() for cell in row if cell.strip() and call not in cell.upper()]
        name = candidates[0] if candidates else ""
        records.setdefault(call, name)
    if not records:
        raise RuntimeError("ENACOM no devolvió distintivos; el formato del listado pudo haber cambiado")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(records, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return len(records)
