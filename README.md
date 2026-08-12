# Pi-Star DMR Monitor

Dashboard Flask para visualizar eventos de una Pi-Star/MMDVMHost. Requiere Python 3.10+.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Abra `http://localhost:5000`. La primera pantalla dirige automáticamente a Configuración.

## Modos de conexión

- **TCP directo**: abre `IP:2222` directamente.
- **SSH + forwarding**: crea un canal SSH equivalente a un forwarding al puerto TCP configurado.
- **SSH logs remotos**: ejecuta el comando configurado (por defecto, `tail -F` de los logs de Pi-Star).

La contraseña se cifra con una clave Fernet local (`.secret.key`) antes de guardarse en `config.json`; ambos archivos están excluidos de Git. Para más seguridad, use una clave SSH y permisos de usuario adecuados en el equipo anfitrión.

El formato de eventos depende de la versión/configuración de Pi-Star. El parser reconoce líneas MMDVMHost habituales (RX/TX, TG, RSSI y `from CALL (DMR_ID)`). En Configuración se puede establecer la prioridad de fuentes (`cache,radioid`). Cada consulta exitosa se conserva localmente en `identity_cache.json`, por lo que los datos ya conocidos se muestran aunque no haya Internet. También puede agregar resoluciones locales prioritarias en un `callsigns.json` con el formato `{ "1234567": "Nombre" }`.
