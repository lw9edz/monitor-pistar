# Formato de plugins externos

Cada paquete es un archivo `.zip` que contiene `plugin.json` en la raiz.

```json
{
  "id": "mi-plugin",
  "name": "Mi plugin",
  "description": "Funcion adicional para el monitor.",
  "version": "1.0.0",
  "icon": "EXT",
  "backend": "backend.py",
  "frontend": "frontend.js"
}
```

`backend.py` es opcional. Si existe, debe definir `register(app, context)`.

```python
def register(app, context):
    @app.get("/api/mi-plugin/status")
    def status():
        return {"ok": True}
```

`frontend.js` es opcional y se carga cuando el plugin esta activo.

```javascript
console.log("Mi plugin esta activo");
```

El instalador acepta hasta 5 MB comprimidos, 20 MB sin comprimir y 80 archivos.
Los archivos se guardan en `plugins/<id>`. El backend se ejecuta solamente al
reiniciar el monitor.
