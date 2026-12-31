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

## Consultas agrupadas y verificación de lotes

Esta revisión implementa de forma independiente ideas de
[mcp-windows](https://github.com/sbroenne/mcp-windows) (lectura selectiva),
[DeskPilot](https://github.com/iamtahiralvi/DeskPilot) (compactación e informes)
y [WinAuto](https://github.com/PingPong2534/winauto-mcp) (comprobaciones previas).
No instala esos proyectos ni requiere sus servicios.

1. Pide Brief con `{"window":"notepad","any_of":["File","Edit"],"dedup":true}`.
   any_of admite hasta 32 cadenas literales, ignora mayúsculas y devuelve la
   unión en orden de pantalla. dedup elimina solo líneas idénticas. Omítelo
   cuando importe contar elementos. match y any_of son excluyentes.
2. Para buscar en la MISMA captura manda `{"cached":"REV","match":"Save"}`.
   El resultado histórico puede estar desactualizado. Solo úsalo para análisis.
   La memoria ahora incluye el texto capturado antes de aplicar filtros, hasta
   ocho revisiones con 1,5 millones de caracteres de origen en total por proceso.
   No compartas el proceso entre usuarios. Una revisión expulsada requiere
   captura nueva. Una captura demasiado grande se marca uncached.
3. Si aparece next_offset, pásalo como offset con cached y los mismos filtros.
   Los offsets son caracteres, pueden dividir una línea. El límite original del
   árbol sigue aplicando. Para ampliar el árbol repite una lectura en vivo.
4. since siempre vuelve a consultar Windows. Si toda la fuente textual
   normalizada coincide, reutiliza la revisión con edits vacío. Si solo cambia
   contenido fuera del filtro puede haber edits vacío con otra revisión.
5. RunLocal admite focus (parte del título de la ventana en primer plano).
   En Windows comprueba ese texto y el mismo HWND antes de cada paso. No
   impide cambios de foco durante una acción ni valida el control individual.
   report agrega tiempos y cambios entre capturas. changed en un Snapshot
   exige una diferencia textual respecto al Snapshot anterior con argumentos
   idénticos. Combínalo con expect para verificar el resultado específico.
   Ejemplo de solo lectura, ajustando el título al idioma local

   ```json
   {"focus":"Notepad","report":true,"steps":[{"tool":"Snapshot","args":{"window":"notepad"},"expect":"Notepad"}]}
   ```

### Comparación reproducible

Desde la raíz del repositorio con PowerShell y uv

```powershell
git show d9352e976cafa95c0e3e7f4fa3fcd767a0d7cb1d:efficient/bridge.py | Set-Content -Encoding utf8 "$env:TEMP/windows-mcp-baseline.py"
uv run --no-project --python 3.12 --with mcp==1.29.0 --with jsonschema efficient/benchmark.py "$env:TEMP/windows-mcp-baseline.py"
```

La prueba incluye una captura, nueve comprobaciones sin cambios y la lectura
de diez campos de una pantalla sintética estática. El script verifica que los
campos coincidan. En el último caso se agrupan en una sola consulta histórica.

| Variante | Solicitudes | Capturas | Bytes de respuesta textual |
| --- | ---: | ---: | ---: |
| Anterior | 20 | 20 | 4373 |
| Actual con consultas individuales en vivo | 20 | 20 | 3977 |
| Actual con consulta histórica agrupada | 11 | 10 | 3266 |

La consulta histórica solo es equivalente si se desea leer esa versión de la
pantalla. No se midieron tokens, imágenes, latencia real ni costes de modelos.
