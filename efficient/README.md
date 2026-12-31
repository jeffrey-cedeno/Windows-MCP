# Windows-MCP con contexto reducido

Este adaptador opcional inicia el servidor original por stdio, conserva las
herramientas que anuncia al inicio y agrega Brief, RunLocal y UsageLocal.
El comando original sigue disponible sin cambios. Para clientes que dependan
de notificaciones de control espontáneas, recursos, prompts, progreso o
cambios del catálogo en caliente, usa el servidor original directamente.
El adaptador solo retransmite llamadas a herramientas y sus resultados.
No ejecutes ambos a la vez sobre el mismo escritorio.

## Configuración en Windows

Desde una carpeta de confianza, con Git y uv instalados, en PowerShell

```powershell
git clone --branch efficient https://github.com/jeffrey-cedeno/Windows-MCP.git
Set-Location Windows-MCP
uv sync --locked --python 3.14
uv run --no-project --python 3.12 --with mcp==1.29.0 --with jsonschema efficient/test_bridge.py
$bridge = (Resolve-Path efficient/bridge.py).Path
$native = (Resolve-Path .venv/Scripts/python.exe).Path
$recipes = (Resolve-Path efficient/recipes.json).Path
codex mcp add windows-efficient -- uv run --no-project --python 3.12 --script $bridge --python $native --recipes $recipes --compact
```

El primer --python selecciona el entorno aislado del adaptador y el segundo
indica el ejecutable del servidor original. Si el cliente ya tiene Windows-MCP,
desactiva la entrada duplicada. Tras reiniciar el cliente, comprueba la lista
de herramientas, abre el Bloc de notas con un documento vacío y prueba
Brief con window=notepad. Verifica también Screenshot por región y la entrega
de control con ControlStatus. Para retirar el adaptador usa
`codex mcp remove windows-efficient`. La skill en skills es opcional.

Los filtros --tools y --exclude-tools se pasan al servidor. Repite tus
restricciones en esta nueva entrada y revisa los permisos del cliente.
--compact acorta solo las descripciones de Snapshot y Screenshot.
El servidor original sigue exponiendo sus herramientas de escritura según
su propia configuración. Usa una sesión por cliente de confianza.

## Operación

- Brief admite window o region, dom, match, limit (120 elementos por defecto)
  y budget (4000 caracteres). Ejemplo: `{"window":"notepad","match":"File"}`.
  Conserva ocho vistas en memoria. Añade since con el rev anterior. Si devuelve
  edits, aplica cada triple [inicio, fin exclusivo, líneas] en orden sobre la
  base indicada. Ante pérdida de base, solicita la vista sin since. El filtrado
  puede ocultar avisos. Amplía la vista o usa Snapshot para verificar.
- RunLocal acepta `{"recipe":"check_editor"}` o
  `{"steps":[{"tool":"Snapshot","args":{"window":"notepad"},"expect":"Notepad"}]}`.
  Ajusta el texto de recipes.json al idioma real del equipo. Las recetas se
  cargan al arrancar. Conserva tus propias recetas fuera de Git y sin secretos.
  Usa hasta 20 pasos. Cada expect busca una subcadena literal sensible a
  mayúsculas. Los errores detienen la serie, sin deshacer acciones previas.
  Los índices de error empiezan en cero. El adaptador solicita liberar el
  control al terminar una secuencia iniciada.
- Por defecto solo se agrupan consultas y esperas. --actions habilita también
  entrada de teclado y ratón. Cada entrada requiere Snapshot con expect justo
  antes y el lote debe terminar con otra comprobación. Un texto coincidente
  no garantiza el foco correcto. El cliente autoriza el lote como una sola
  herramienta, sin confirmar pasos internos. Revisa cada lote, deja las
  acciones sensibles fuera y prueba primero con documentos desechables.
- UsageLocal cuenta peticiones, llamadas internas, imágenes, errores devueltos,
  tiempo y bytes UTF-8 de bloques de texto. No incluye imágenes en bytes,
  esquemas, historial, mensajes internos ni facturación. Las consultas al
  contador incrementan requests. Las excepciones de transporte no se contabilizan
  como respuestas. Compara sesiones nuevas con la misma tarea y verifica el
  resultado final, tiempo y consumo reportado por el cliente.

## Prueba reproducible

test_bridge.py usa datos sintéticos y una prueba de transporte con dos
subprocesos MCP. Cambia dos de cien líneas y reconstruye la segunda vista
exactamente. El par pasa de 4168 a 2532 bytes de texto. El ahorro depende
de cuánto cambia la pantalla. Falta validar en Windows con las aplicaciones
reales y medir tokens y latencia de extremo a extremo.
