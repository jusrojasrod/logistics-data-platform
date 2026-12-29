# Runbook

## 1. Servicios

| Servicio | Contenedor | Puerto local | Notas |
|---|---|---|---|
| PostgreSQL | `nexora-postgres` | 5432 | Warehouse y metadatos |
| MongoDB | `nexora-mongo` | 27017 | JSON y telemetría |
| Mock TMS API | `nexora-mock-api` | 8090 | `make api`; escucha en 8000 dentro del contenedor y publica solo en `127.0.0.1` |
| Airflow API | `nexora-airflow-api` | 8080 | Interfaz web y API |
| Airflow scheduler | `nexora-airflow-scheduler` | — | Programación |
| Airflow dag-processor | `nexora-airflow-dag-processor` | — | Parseo de DAGs |
| Airflow triggerer | `nexora-airflow-triggerer` | — | Tareas diferidas |
| Superset | `nexora-superset` | 8088 | Solo con perfil BI |
| Redis | `nexora-redis` | — | Caché y cola |
| Redpanda | `nexora-redpanda` | 9092 | Solo con perfil streaming |

## 2. Operación diaria

```bash
make up            # levantar
make ps            # estado y salud
make logs SERVICE=airflow-scheduler
make down          # detener sin borrar datos
make reset         # borrar contenedores y volúmenes
```

Airflow tarda cerca de un minuto en migrar la base la primera vez. Si `make up` falla, revisar `docker compose logs airflow-init`.

### 2.1 Construcción diaria

`dag_build_marts` construye y prueba todo el proyecto de dbt cada día a las 03:30, hora de Bogotá (`30 3 * * *`). No recupera ejecuciones atrasadas, admite una a la vez y queda pausado al crearse. Tiene dos tareas, con un reintento a los 5 minutos cada una:

| Tarea | Qué hace | Tiempo límite por intento |
|---|---|---|
| `prepare_inputs` | Instala los paquetes de dbt si faltan. Crea las tablas de `meta` que escribe el gobierno, si faltan: `marts.mart_data_quality` las lee. Si algún recurso de la API no tiene filas en `raw.api_items`, carga su última ejecución `ok`; si ya las tiene, no lo toca | 5 min |
| `dbt_build` | Un único `dbt build`, conectado como `etl_writer`: `stg`, `quarantine`, `core`, `marts`, semillas y pruebas | 10 min |

**Las cifras de negocio no cambian de un día a otro.** El generador usa una semilla y una fecha de corte fijas, así que cada construcción repite OTIF, costos y márgenes mientras no se carguen otros datos. Sí cambian los datos de gobierno. Los gráficos basados en los marts pueden tardar hasta una hora en mostrar una construcción nueva, por la caché de Superset. Los de `core.fact_shipments` y `marts.mart_data_quality` no usan caché: los primeros, porque una caché podría mostrar a un carrier los envíos de otro; los segundos, porque la calidad se mide después de construir y se vería la medición anterior.

**Base nueva.** La primera carga necesita una ejecución `ok` de cada recurso de la API. Hay que ejecutar antes `dag_ingest_batch` y `dag_ingest_apis`; si no, `prepare_inputs` falla con `sin ejecución ok:` y los recursos que faltan. La primera construcción se hace con `dag_build_marts`, no con `make dbt-build`: es `prepare_inputs` quien crea las tablas de `meta` que necesita dbt.

**Actualizar una instalación.** Al traer una versión nueva del código, primero la construcción y después los dashboards:

```bash
docker exec nexora-airflow-scheduler airflow dags test dag_build_marts <fecha ISO>
make import-superset
```

Al revés, la importación falla si un dataset usa una tabla o vista que todavía no existe, por ejemplo `marts.mart_data_quality no tiene [...]`. Se arregla construyendo e importando otra vez.

**Ver si falló.** No hay aviso por correo. El fallo se ve en la interfaz de Airflow, con el registro de cada tarea, y en `meta.pipeline_runs`:

```bash
docker exec nexora-postgres psql -U nexora -d nexora -c "select run_id, run_type, state, start_ts, end_ts from meta.pipeline_runs where dag_id = 'dag_build_marts' order by recorded_ts desc limit 5"
```

Los modelos y pruebas que fallaron están al final del registro de `dbt_build` y en `dbt/target/run_results.json`. Si dbt no llegó a construir nada, por ejemplo por un error de conexión, ese archivo sigue siendo el de la ejecución anterior:

```bash
python3 -c "import json; d = json.load(open('dbt/target/run_results.json')); print(d['metadata']['generated_at']); [print(r['status'], r['unique_id']) for r in d['results'] if r['status'] in ('error', 'fail', 'skipped')]"
```

**Qué queda publicado si falla:**

- Si falla un modelo, su tabla conserva la versión anterior. Lo que depende de él no se reconstruye.
- Si falla una prueba, la tabla probada ya es la nueva y así se queda. Lo que depende de ella no se reconstruye.
- Lo construido antes del fallo queda con la versión nueva, así que puede haber tablas de dos construcciones.
- `dag_governance_quality` se ejecuta igual a las 04:00 y mide lo que haya publicado.

**Relanzar.** Corregida la causa, y sin otra construcción en marcha:

```bash
docker exec nexora-airflow-scheduler airflow dags test dag_build_marts <fecha ISO>
docker exec nexora-airflow-scheduler airflow dags test dag_governance_quality <fecha ISO>
```

`dags test` ejecuta el DAG aunque esté pausado, muestra el registro en la terminal y deja su fila en `meta.pipeline_runs`. Repetir la construcción no duplica datos.

**Manifiesto de dbt.** El gobierno lee `dbt/target/manifest.json`. `dbt_build` lo actualiza al terminar, también si dbt acaba con error. No lo actualiza si vence el tiempo límite o si falla `prepare_inputs`: el gobierno usa entonces el anterior. En una instalación nueva todavía no existe y `dag_governance_quality` falla hasta la primera construcción que termine.

**Si se alarga.** Si solo falla `dbt_build` en sus dos intentos, la construcción acaba antes de las 04:00, salvo el día de la primera carga. El caso más largo son 40 minutos: las dos tareas agotan el tiempo del primer intento y necesitan el segundo. El gobierno de las 04:00 mide entonces lo publicado hasta ese momento.

**Construcción manual desde el equipo.** También se conecta como `etl_writer`; la contraseña sale de `.env`:

```bash
set -a; . ./.env; set +a
PATH="$PWD/.venv/bin:$PATH" make dbt-build
```

**Medidas locales.** Una ejecución de cada caso, el 2026-12-27, en el equipo de desarrollo:

| Caso | Duración | Memoria máxima |
|---|---|---|
| Con la primera carga de la API (568722 elementos) | 94 s | 869130240 B |
| Ejecución diaria | 83 s | 818569216 B |

- **Comando:** `airflow dags test dag_build_marts 2026-12-27`, dentro del contenedor del scheduler. La duración es la del comando completo.
- **Origen de la memoria:** campo `anon` de `memory.stat` del contenedor, leído cada 0,5 s. Incluye el scheduler.
- **Condiciones:** contenedor limitado a 1280 MiB sin swap, base vacía al empezar y datos `demo`. No hubo cortes por falta de memoria.
- **Resultado de dbt en los dos casos:** `PASS=420 WARN=12 ERROR=0 TOTAL=432`. Los avisos `WARN` no hacen fallar el DAG. Cuando los datos cargados tienen más de 26 horas salen tres más, de las pruebas `assert_*_freshness`: es lo normal con datos fijos.

Son medidas locales; cambian con el equipo y el volumen de datos.

### 2.2 Ensayo en GitHub Actions

El workflow [`platform-rehearsal.yml`](../.github/workflows/platform-rehearsal.yml) levanta la plataforma desde cero en una máquina temporal de GitHub, ejecuta los DAGs `dag_ingest_batch`, `dag_ingest_apis`, `dag_build_marts` y `dag_governance_quality`, importa los dashboards, comprueba los resultados y prepara dos páginas estáticas:

- `index.html`: qué dicen los datos, en cuatro mensajes con su gráfico, su base y su límite. Es la portada. Cada titular tiene condiciones que se comprueban en el ensayo; si alguna no se cumple, no se genera ninguna página.
- `rehearsal.html`: la prueba técnica, con las medidas y las cinco capturas. Las dos se enlazan entre sí.

**Es un ensayo puntual. No es producción ni operación continua:**

- Solo se lanza a mano, no tiene horario y la máquina se destruye al terminar. No conserva datos.
- Los DAGs quedan registrados como `manual`, así que no cuentan para medir la tasa de éxito de las ejecuciones programadas: sigue por medir.
- Superset, Airflow y las bases no se exponen. Solo se publican las dos páginas.

**Preparación, una sola vez,** en la página del repositorio en GitHub:

1. `Settings` → `Secrets and variables` → `Actions`: los secretos `DOCKERHUB_USERNAME` y `DOCKERHUB_TOKEN`, los mismos del CI.
2. `Settings` → `Pages` → `Build and deployment` → `Source`: `GitHub Actions`.
3. `Settings` → `Environments` → `github-pages`: en `Required reviewers`, la persona que aprueba; en `Deployment branches and tags`, solo `main`. **Sin revisor, la página se publicaría sin pedir permiso.**

**Lanzar.**

1. Si hay una publicación pendiente de un ensayo anterior, rechazarla: en ese run, `Review deployments` → `github-pages` → `Reject`. Si no, sigue ocupando el turno y se podría aprobar por error una página antigua.
2. `Actions` → `platform-rehearsal` → `Run workflow`, rama `main`, con la casilla del fallo sin marcar. Siempre se lanza uno nuevo; no se usa `Re-run`.

El job `rehearsal` tardó unos 21 minutos en la suma de sus fases el 2026-12-28 ([medidas](../benchmarks/results/actions_rehearsal.md)). Su límite es de 270 minutos.

**Revisar y aprobar.** Con `rehearsal` en verde, `publish` queda esperando:

1. En el run, descargar el artefacto `rehearsal-page` y abrir las dos páginas:
   - `index.html`: el aviso de empresa ficticia y datos sintéticos, con la fecha del ensayo; que cada gráfico diga lo mismo que su titular; y el enlace a la prueba técnica.
   - `rehearsal.html`: las cinco capturas y el enlace para volver. Un gráfico con ejes pero sin puntos no se detecta de forma automática. Ningún gráfico sale vacío a propósito.
2. Descargar `page-preview`: las dos páginas a 360 y a 1280 px de ancho (PNG) e impresas (PDF). Sirve para ver cómo quedan en un móvil y en papel. No se publica.
3. Si está bien: `Review deployments` → `github-pages` → `Approve and deploy`. La historia queda en <https://jusrojasrod.github.io/logistics-data-platform/> y la prueba técnica, en la misma dirección con `rehearsal.html`; hasta la primera aprobación, responden 404.
4. Si no está bien: `Review deployments` → `github-pages` → `Reject`.

Los artefactos duran 7 días: pasado ese plazo hay que lanzar otro ensayo. Un ensayo fallido no publica nada y las páginas anteriores siguen igual, con su fecha.

**Actualizar las cifras del README.** El README no cambia solo: se actualiza a mano después de aprobar un ensayo con otras cifras.

1. Con la plataforma local levantada y los mismos datos que el ensayo, guardar las filas de las consultas en `tests/fixtures/story_rows.json`. Las devuelve `story.fetch(checks.story_query)`, de [`story.py`](../scripts/rehearsal/story.py) y [`checks.py`](../scripts/rehearsal/checks.py).
2. Rehacer los dibujos con `python -m scripts.rehearsal.readme_charts`.
3. Cambiar textos, fecha y ejecución en [`README.md`](../README.md), en [`README.en.md`](README.en.md) y en [`data_story.md`](../benchmarks/results/data_story.md). `pytest -q tests/unit/test_readme_story.py` dice qué falta. También pueden fallar otras pruebas que leen esas filas y llevan cifras escritas a mano; se actualizan en el mismo cambio: `test_rehearsal_readme_charts.py`, `test_rehearsal_charts.py`, `test_rehearsal_story.py`, `test_rehearsal_story_page.py` y `test_rehearsal_checks.py`.
4. Comparar las cifras con las tablas de la página publicada.

**Leer un fallo.** El paso en rojo dice qué fase falló. El resumen del run sale también cuando algo falla, con la duración, el disco y la memoria de cada fase.

| Señal | Qué significa | Qué hacer |
|---|---|---|
| `SIN ESPACIO`, código 75 | Quedaba menos de 1 GiB libre y la fase se detuvo | Mirar en el resumen qué fase aumentó el disco |
| `TIEMPO AGOTADO`, código 124 | La fase pasó su límite | Buscar en su registro la última línea escrita |
| `<dag>: failed` | Un DAG falló | Debajo están las últimas líneas de cada tarea fallida |
| `checks:` | Una comprobación no se cumple: DAGs, dbt, conteos, calidad o contenedores | La línea dice cuál |
| `checks: M1…` a `checks: M4…`, o `checks: Todos los mensajes…` | Un titular de la historia ya no es cierto con estos datos. La línea dice la condición, su valor y el límite | Revisar los datos y, si el cambio es correcto, el mensaje. No ampliar el límite para que pase |
| `page:` | Falta un dato o una captura, o la página tiene un enlace o un recurso no permitido. No queda ninguna de las dos páginas | La línea dice cuál |
| `preview:` con `fallos: N` | Una página se desborda a lo ancho, es demasiado alta o le falta una imagen | Al final están todos los fallos; las imágenes, en el artefacto `capture-diagnostics` |
| `capture:` con `fallos: N` | Una o más páginas no se pudieron capturar | Al final están todas; las imágenes, en el artefacto `capture-diagnostics` |
| `capture: acceso de <usuario>, intento 1 de 2: <motivo>` | El primer acceso a Superset o Airflow falló o no terminó en 60 s, y se probó otra vez | Nada, si después sale `intento 2 de 2: correcto`. Si no, mirar el motivo |
| `credenciales rechazadas en el acceso de <usuario>` | Superset o Airflow rechazó el usuario o la contraseña. No se reintenta | Revisar la fase que crea los usuarios |
| `secret_scan:` con coincidencias | Una contraseña del ensayo aparece en un registro, en el resumen o en las páginas | No se sube nada. Corregir la causa antes de repetir |

Las contraseñas del ensayo se crean en cada ejecución y desaparecen con la máquina; en los registros salen como `***`.

**Comprobar que un fallo no publica.** Lanzar desde `main` con la casilla del fallo marcada (`simulate_failure`): `rehearsal` termina en rojo, `publish` no se ejecuta y no se sube ningún artefacto.

**Retirar las páginas.** `Settings` → `Pages` → `Unpublish site`.

## 3. Diagnóstico por síntoma

| Síntoma | Revisar | Acción |
|---|---|---|
| Un DAG no aparece | `docker compose logs airflow-dag-processor` | Error de importación o ruta de DAGs |
| Tarea falla por conexión | Variables de entorno del contenedor | Verificar DSN y salud de Postgres |
| No hay datos nuevos | `meta.batch_watermarks` frente a `max(updated_at)` de `tms.<tabla>` (§4.1) | Si `tms` no tiene filas posteriores al watermark, falta publicar; si las tiene, ejecutar de nuevo la extracción |
| Los dashboards no reflejan lo último de `raw` | Última fila de `dag_build_marts` en `meta.pipeline_runs` (§2.1) | Corregir la causa y relanzar la construcción |
| dbt falla con `must be owner of` | Dueño de la tabla o vista: tiene que ser `etl_writer` | `make db-grants` le pasa los objetos de dbt; después, relanzar (§2.1) |
| Cuarentena crece | `select rule_id, count(*) from quarantine.*` | Identificar regla y fuente |
| Dashboard lento | `pg_stat_statements` | Revisar consulta y caché |
| Superset no arranca | `docker compose logs superset` | Migración pendiente o secreto vacío |

## 4. Reproceso

1. Identificar la ventana afectada.
2. Reejecutar la ingesta: la extracción de `tms` continúa desde el watermark de cada tabla (§4.1) y los archivos ERP y CRM se deciden por su hash (§4.2).
3. Reconstruir. Para todo el proyecto, relanzar `dag_build_marts` (§2.1). Para un modelo y lo que depende de él, con `.env` cargado como en §2.1: `.venv/bin/dbt build --project-dir dbt --profiles-dir dbt --select <modelo>+`.
4. Verificar conteos contra la fuente.
5. Registrar el incidente y la causa.

Las dos vías son idempotentes: la extracción de `tms` por watermark y la carga de archivos por hash registrado en `meta.ingested_files`. Repetir una ingesta sin cambios en la fuente no inserta filas. `raw` es append-only: nada de lo que sigue borra filas de `raw`.

Consultas desde el host (no hay `psql` en el host; se usa el del contenedor):

```bash
PSQL="docker exec -i nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At"
```

### 4.1 Extracción de `tms` desde el watermark

```bash
python -m nexora.ingestion.batch.loaders --source tms
```

Cada ejecución recorre las catorce tablas de `tms` en el orden de publicación y extrae, por tabla, las filas de `tms.<tabla>` con `updated_at` posterior a su watermark; inserta `0` filas si no hay nuevas. Estado de los watermarks y filas pendientes de una tabla (`<tabla>` es cualquiera de las de `tms`, por ejemplo `shipment_events`):

```bash
$PSQL -c "select * from meta.batch_watermarks order by 1"
$PSQL -c "select count(*) from tms.<tabla> t left join meta.batch_watermarks w on w.source_table = 'tms.<tabla>' where w.watermark_ts is null or t.updated_at > w.watermark_ts"
```

Si una extracción falla, su transacción se revierte: la tabla afectada no recibe filas y su watermark no cambia, así que basta con ejecutarla de nuevo. Las tablas ya extraídas en esa ejecución conservan su avance.

Si falta una tabla en `tms`, la ejecución se detiene con `LookupError: no existe la tabla de origen tms.<tabla>`. Las tablas anteriores de esa misma ejecución ya quedaron extraídas, con sus filas en `raw` y su watermark; la que falta y las siguientes no se intentan, y no se crea nada para ellas en `raw` ni en `meta`. Se corrige publicando la carpeta completa y repitiendo la extracción; las tablas ya extraídas no traen filas repetidas:

```bash
bash scripts/seed_db.sh demo
python -m nexora.ingestion.batch.loaders --source tms
```

Retroceder un watermark vuelve a extraer la ventana entre el valor nuevo y el actual:

```bash
$PSQL -c "update meta.batch_watermarks set watermark_ts = '<instante ISO 8601>' where source_table = 'tms.shipments'"
$PSQL -c "delete from meta.batch_watermarks where source_table = 'tms.shipments'"   # vuelve a extraer la tabla completa
```

Solo procede si las filas de esa ventana no están en `raw`. Como `raw` es append-only, una ventana que ya está en `raw` entra de nuevo con otro `run_id`: un mismo `shipment_id` queda en dos `run_id` y los tests `unique` de `shipment_id` en `stg_tms__shipments_valid` y `fact_shipments` fallan en `dbt build`. Antes y después de retroceder, esta consulta debe devolver `0`:

```bash
$PSQL -c "select count(*) from (select shipment_id from raw.shipments group by 1 having count(distinct run_id) > 1) s"
```

Generar y medir el perfil `benchmark` sin publicarlo. Solo se genera a archivos: el publicador rechaza su carpeta con código de salida 2 y no abre conexión, y `scripts/seed_db.sh` no acepta ese perfil. La salida va a una carpeta ignorada por git y se borra al terminar:

```bash
/usr/bin/time -v python -m nexora.generators.cli --scale benchmark --out data/tmp/benchmark 2> data/tmp/time_benchmark.txt
grep -E 'Elapsed \(wall clock\)|Maximum resident set size|Exit status' data/tmp/time_benchmark.txt
du -sb data/tmp/benchmark
rm -rf data/tmp/benchmark
```

Las cifras medidas se registran en `benchmarks/results/` con su fecha, comando y salida.

### 4.2 Archivos ERP y CRM

Los archivos de un perfil se cargan en dos pasos: primero la carpeta, con `customers.csv` y los nueve CSV del ERP y del CRM, y después su subcarpeta `late/`, con los nueve tardíos `<tabla>_late.csv`. Cada paso es una ejecución con su `run_id`:

```bash
python -m nexora.ingestion.batch.loaders --source files --input data/demo
python -m nexora.ingestion.batch.loaders --source files --input data/demo/late
```

`bash scripts/seed_db.sh demo` hace lo mismo tras generar el perfil y publicar `tms`, y la tarea `load_erp_files` de `dag_ingest_batch` también, sobre la carpeta de su escala. La carga no entra en subcarpetas: sin el segundo paso, los tardíos no llegan a `raw`.

Un archivo cuyo hash ya está en `meta.ingested_files` se omite con `0` filas (`omitido: <tabla> <- <archivo> …`), aunque tenga otro nombre; un archivo modificado tiene un hash nuevo y se carga (`cargado: …`). Repetir los dos pasos sin cambios en los archivos no inserta filas.

Si falta `late/`, el segundo paso falla con `FileNotFoundError: no existe la carpeta <carpeta>/late`, y en el DAG la tarea `load_erp_files` falla igual, después de haber cargado la carpeta principal. Pasa con una carpeta generada por una versión del generador anterior a los archivos tardíos. Se corrige generando de nuevo la carpeta y repitiendo la carga; los archivos ya registrados se omiten:

```bash
bash scripts/seed_db.sh demo          # o: make data SCALE=demo, y después los dos pasos de carga
```

Archivos registrados y tardíos por tabla. Tras cargar los dos pasos, cada tabla con tardíos tiene dos filas en el registro, con hashes distintos:

```bash
$PSQL -c "select target_table, source_file, source_file_hash, row_count from meta.ingested_files order by ingested_at"
$PSQL -c "select target_table, sum(row_count) filter (where source_file not like '%\_late.csv') as principal, sum(row_count) filter (where source_file like '%\_late.csv') as tardio, count(distinct source_file_hash) as hashes from meta.ingested_files group by 1 order by 1"
```

`source_file` guarda solo el nombre del archivo (`invoices_late.csv`), sin `late/`. Si una tabla muestra `principal` pero no `tardio`, falta el segundo paso. Entre los dos pasos, `raw` puede tener filas hijas sin su padre, por ejemplo líneas de factura cuya factura está en `invoices_late.csv`; tras el segundo paso no quedan huérfanos.

Para volver a cargar a propósito un archivo ya registrado, principal o tardío, se borra su fila del registro y se ejecuta de nuevo el paso que lo carga:

```bash
$PSQL -c "delete from meta.ingested_files where target_table = 'customers' and source_file_hash = '<hash>'"
$PSQL -c "delete from meta.ingested_files where target_table = 'invoices' and source_file = 'invoices_late.csv' and source_file_hash = '<hash>'"
python -m nexora.ingestion.batch.loaders --source files --input data/demo/late
```

La recarga añade otra copia de las filas del archivo en `raw.<tabla>`, porque `raw` es append-only. `stg_erp__customers` conserva una fila por `customer_id`, la de `ingested_at` más reciente; las nueve tablas ERP y CRM nuevas aún no tienen staging, así que una recarga deja en ellas filas repetidas por su clave natural.

### 4.3 Reproceso de una fuente de API

Las seis fuentes de `dag_ingest_apis` se reproducen por dataset:

```bash
python -m nexora.ingestion.api.cli extract --dataset <dataset> --run-id <id>
python -m nexora.ingestion.api.cli extract --dataset weather_api --run-id <id> --on-date YYYY-MM-DD
```

Los datasets son `tms_shipments`, `tms_shipment_events`, `tms_carrier_incidents`, `weather_api`, `geocoding_api` y `exchange_rate_api`. `--on-date` fija la fecha de los simuladores externos. Para reprocesar a propósito se usa un `run_id` nuevo: la clave de aterrizaje es `(run_id, endpoint, page)`, así que repetir el mismo `run_id` con el mismo contenido no inserta nada y repetirlo con contenido distinto falla con `PayloadRewriteError`. Nada de lo aterrizado en `raw.api_payloads` se borra ni se reescribe.

Para las tres fuentes TMS, contrastar las claves naturales con la tabla de origen:

```bash
python -m nexora.ingestion.api.cli verify-keys --dataset tms_shipments --run-id <id>
```

`verify-keys` falla si `tms.<tabla>` está vacía (`count(*) = 0`) y si el número de claves aterrizadas no coincide con el de la fuente. El DAG queda pausado al crearse; `airflow dags test dag_ingest_apis <fecha ISO>` lo ejecuta sin despausarlo y cada tarea genera su propio `run_id`.

Una extracción nueva no llega sola a `core`. `dag_build_marts` solo expone un recurso de la API cuando no tiene ninguna fila en `raw.api_items`. Para publicar otra ejecución de una fuente TMS, exponerla, comprobar los conteos y relanzar la construcción (§2.1):

```bash
python -m nexora.ingestion.api.expose expose --run-id <id>
python -m nexora.ingestion.api.expose verify --run-id <id>
```

Cada ejecución expuesta añade sus filas a las anteriores.

### 4.4 Activación del drift del mock

El drift se activa con `NEXORA_API_DRIFT=1` en el entorno del servicio `mock-api` y se desactiva con `0`, que es el valor por defecto:

```bash
NEXORA_API_DRIFT=1 docker compose up -d mock-api
# reproducir la fuente afectada con un run_id nuevo (§4.3)
NEXORA_API_DRIFT=0 docker compose up -d mock-api
```

Con la bandera encendida, la página 1 de cada recurso de `tms` lleva drift garantizado y el resto se elige por `sha256(endpoint + página) % 100 < 1`. Cada payload alterado cambia un solo campo no clave, con `added`, `removed` o `retyped`; la clave natural no se toca. El resultado observable es una fila por payload alterado en `meta.api_schema_drift` con `rule_id = DQ-008`, `endpoint`, `field` y `change_type`, una fila de `meta.api_runs` en `blocked` y el payload conservado en `raw.api_payloads`. La tarea falla y ese fallo es la alerta.

```bash
$PSQL -c "select dataset_name, status, drift_count from meta.api_runs where run_id = '<id>'"
set -a; . ./.env; set +a
docker compose exec -T mongo mongosh --quiet \
    -u nexora_app -p "$MONGO_APP_PASSWORD" --authenticationDatabase admin \
    --eval 'db.getSiblingDB("meta").api_schema_drift.countDocuments({run_id:"<id>"})'
```

Con la bandera apagada, las ejecuciones horarias no se bloquean por este motivo.

### 4.5 Frescura de las fuentes de API

```bash
python -m nexora.ingestion.api.cli freshness
```

Imprime una línea por dataset con `now() - max(ingested_at)` en minutos y su SLO. El objetivo está en `meta.datasets.freshness_slo_minutes = 120` para las seis fuentes (T1, DQ-006b) y la marca se lee del `endpoint` del dataset en `raw.api_payloads`. `dag_ingest_apis` corre cada hora (`0 * * * *`) con una tarea por fuente y 2 reintentos. Si una fuente supera el objetivo, revisar el estado de su última fila en `meta.api_runs` y, si hay cambios de esquema, aplicar §4.4 antes de reprocesar. El contrato de las colecciones y de los recursos está en [`03_data_dictionary.md`](03_data_dictionary.md) §11.

## 5. Archivo, restauración, alertas e incidentes

Las consultas de esta sección usan la variable `PSQL` de §4. Los comandos de Airflow se ejecutan dentro del scheduler:

```bash
AIRFLOW="docker exec nexora-airflow-scheduler airflow"
```

### 5.1 Archivo de `raw`

- El DAG mensual `dag_archive_raw` (`0 3 1 * *`, sin catchup, una ejecución activa a la vez) exporta a Parquet las particiones de `raw` fuera de la ventana caliente de 6 meses ([`05_governance_policy.md`](05_governance_policy.md) §5). Queda pausado al crearse.
- Una partición es un mes UTC de `ingested_at` (`YYYY-MM`). Sin parámetro, el DAG exporta las particiones frías que aún no tienen `manifest.json`.
- Cada partición queda en `data/archive/<YYYY-MM>/` con un `<tabla>.parquet` por tabla de `raw` y un `manifest.json` con, por tabla, el conteo de filas, `source_row_count`, el SHA-256 del Parquet y las columnas con su tipo de PostgreSQL. `jsonb` se exporta como texto.
- El conteo se comprueba antes y después de exportar: filas contadas en la fuente, filas escritas y filas leídas del Parquet deben coincidir. El archivo solo lee `raw`: no borra ni modifica filas.
- `data/archive/` no está versionado. Airflow escribe con `uid 50000`; si la carpeta no existe o tiene otro dueño, `make archive-dir` la crea con dueño `50000:0` y modo `775`.

Archivo manual de una partición concreta:

```bash
$AIRFLOW dags test dag_archive_raw <fecha ISO> --conf '{"partition":"YYYY-MM"}'
ls data/archive/YYYY-MM/
```

### 5.2 Restauración de prueba

La restauración de prueba escribe en el esquema `archive_restore`, cuyo dueño es `etl_writer`. Lo crea de forma idempotente `make db-grants` (`infra/postgres/init/05_grants.sql`), sin conceder `CREATE` sobre la base. En un volumen nuevo lo crea el init de PostgreSQL. Antes de restaurar, comprobar que existe con ese dueño:

```bash
make db-grants
$PSQL -c "select pg_get_userbyid(nspowner) from pg_namespace where nspname = 'archive_restore'"
```

Restauración:

```bash
PATH="$PWD/.venv/bin:$PATH" bash scripts/restore_from_archive.py --partition YYYY-MM --target-schema archive_restore
```

- El script conecta como `etl_writer` con `NEXORA_PG_DSN` y `ETL_WRITER_PASSWORD` (del entorno o de `.env`).
- Rechaza como destino los esquemas protegidos (`raw`, `stg`, `core`, `marts`, `meta`, `quarantine`, `tms`).
- Verifica el SHA-256 y el conteo de cada Parquet contra `manifest.json` antes de conectar. Una partición alterada sale con código 1 sin tocar la base.
- Restaura todas las tablas en una transacción y compara el conteo del manifiesto con el de cada tabla restaurada. Cualquier diferencia deshace la transacción y sale con código 1.
- `--replace` recrea las tablas que ya existan en el destino; sin él, una tabla existente hace fallar la restauración. `--archive-dir <carpeta>` restaura desde otra copia del archivo.

La restauración se prueba al menos una vez por trimestre. Si no cuadra, el archivo de esa partición se considera inválido: se repite la exportación con `dag_archive_raw` y la partición forzada (§5.1) y se vuelve a restaurar. Al terminar la prueba, las tablas de `archive_restore` se pueden eliminar; el esquema se conserva.

### 5.3 Triage de alertas de calidad

El DAG diario `dag_governance_quality` (`0 4 * * *`) evalúa las reglas de `meta.dq_rules` ([`06_quality_rules.md`](06_quality_rules.md) §3) y registra una alerta en `meta.dq_alerts` por cada regla que incumple su umbral. Solo DQ-008 y DQ-012 hacen fallar el DAG. En ese caso el callback de fallo escribe `DQ_ALERT_CALLBACK <run_id>` en el log de Airflow y marca `notified_at` en las alertas de esa ejecución. El resto de reglas deja la alerta y la ejecución termina.

**Alertas que salen cada día** con los datos sintéticos fijos. No indican un fallo de la construcción:

| Regla | Por qué se repite |
|---|---|
| DQ-004, DQ-005 | Hay envíos cuyo carrier o cliente no existe en su dimensión |
| DQ-007 | El volumen diario de `raw.shipments` se sale de ±30 % de la mediana en parte de los días |
| DQ-014 | Hay ofertas a carriers sin respuesta ni marca de expiración |
| DQ-006a | Los datos batch de `core` tienen más de 26 horas. Solo se cumple justo después de la carga inicial |
| DQ-006b | Los datos de la API en `core` tienen más de 2 horas. Solo se cumple justo después de la ingesta que se expuso |

Reconstruir no corrige DQ-006a ni DQ-006b: miden la antigüedad de la ingesta, no la de la construcción. Una regla que no esté en esta lista sí requiere revisión, igual que un cambio en el valor observado de las demás.

1. Localizar las alertas de la última ejecución:

   ```bash
   $PSQL -c "select run_id, rule_id, dataset_name, observed_value, threshold, severity, action, notified_at from meta.dq_alerts where run_id = (select run_id from meta.dq_alerts order by created_at desc limit 1) order by severity, rule_id"
   ```

2. Si el DAG falló, buscar `DQ_ALERT_CALLBACK` en el log de la tarea `evaluate_quality` (interfaz de Airflow o salida de `airflow dags test`) y confirmar que las alertas de ese `run_id` tienen `notified_at`.
3. Comparar el valor observado con el de ejecuciones anteriores en `meta.dq_results` (`rule_id`, `value`, `rows_evaluated`, `measured_on`) para distinguir un fallo puntual de una tendencia.
4. Aplicar la acción declarada en la alerta: «Cuarentena» y «Deduplicar» se revisan en la cuarentena y el staging de la fuente (§3); «Inferido + alerta», en los miembros inferidos de la dimensión; «Alerta», con el diagnóstico de §3; «Bloqueo + alerta» detiene la publicación hasta corregir la causa.
5. Corregir en la fuente o en el modelo, reconstruir (paso 3 de §4) y volver a ejecutar `$AIRFLOW dags test dag_governance_quality <fecha ISO>`. La regla debe dejar de generar alerta.
6. No ajustar umbrales para que una regla pase ([`06_quality_rules.md`](06_quality_rules.md) §6).

### 5.4 Ciclo de incidentes

Una alerta que afecta a lo publicado o al acceso se gestiona como incidente con la severidad de [`05_governance_policy.md`](05_governance_policy.md) §9, según su efecto. Por ejemplo, DQ-012 fallida es un posible acceso indebido a PII (Crítica), una frescura fuera de SLO es Alta y una cuarentena por encima del umbral es Media.

1. **Detección:** alerta en `meta.dq_alerts`, fallo de un DAG o aviso de un usuario.
2. **Clasificación:** severidad según §9 de la política y responsable según el dominio.
3. **Contención:** en Crítica, inmediata. Ante un acceso indebido, retirar el acceso del rol afectado en Superset y comprobar la matriz con `PATH="$PWD/.venv/bin:$PATH" python scripts/check_access_matrix.py`. Ante un dato incorrecto publicado, detener su publicación.
4. **Diagnóstico:** el mismo día en Alta y en 48 h en Media, con las consultas de §5.3.
5. **Corrección:** reproceso de §4 y nueva ejecución de `dag_governance_quality` hasta que la regla deje de generar alerta.
6. **Cierre:** registro con causa raíz y acciones. Las incidencias críticas llevan post-mortem.

## 6. Respaldos

| Qué | Cómo | Frecuencia | Retención |
|---|---|---|---|
| Bases `nexora` (warehouse), `airflow` y `superset` | `pg_dump --format=custom` del DAG `dag_backup_postgres` | Semanal, domingo 01:00 (`0 1 * * 0`, zona de Airflow) | 30 días |
| Definiciones de dashboards | Exportación versionada | En cada cambio | Indefinida (git) |

Las consultas de esta sección usan las variables `PSQL` de §4 y `AIRFLOW` de §5.

Los bloques que llaman a `$PSQL` o `$AIRFLOW` dependen de la división de palabras de bash. En zsh no funcionan tal cual (`command not found`): ejecútalos con `bash -c '…'`, definiendo las variables dentro, o activa antes `setopt sh_word_split`.

### 6.1 Respaldo semanal

- `dag_backup_postgres` (sin catchup, una ejecución activa a la vez, un reintento a los 5 minutos) tiene dos tareas: `dump_databases` y `apply_retention`. Queda pausado al crearse.
- `dump_databases` vuelca `airflow`, `nexora` y `superset` como `backup_reader` (§7.1), un rol de solo lectura miembro de `pg_read_all_data`. El DSN `NEXORA_BACKUP_PG_DSN` no lleva contraseña; `BACKUP_READER_PASSWORD` llega a `pg_dump` solo por `PGPASSWORD`.
- Cada ejecución escribe una carpeta `data/backups/<YYYYMMDDTHHMMSSZ>/`, con la hora UTC de la ejecución en el nombre (no la fecha lógica). Dentro van `airflow.dump`, `nexora.dump`, `superset.dump` y dos manifiestos:
  - `manifest.sha256`: una línea `<sha256>  <archivo>` por volcado, verificable con `sha256sum -c`.
  - `manifest.jsonl`: una línea JSON por volcado con `file`, `database`, `size_bytes`, `sha256`, `created_ts`, `format`, `pg_dump_version` y `run_name`. La línea de `nexora` añade `row_counts`, el conteo de cada tabla de `core`, `marts` y `meta`, y `snapshot_ts`. Los conteos y el volcado de `nexora` salen de la misma instantánea.
- La carpeta se escribe como `<nombre>.partial` y solo se renombra cuando los manifiestos están escritos y verificados. Si algo falla, la tarea borra la `.partial` y la ejecución queda fallida.
- `apply_retention` borra las carpetas cuya fecha UTC del nombre tiene más de 30 días: las de 29 y 30 días se conservan y la de 31 se borra. La carpeta recién escrita nunca se borra. Las `.partial` huérfanas, por ejemplo las de un contenedor detenido a mitad de volcado, siguen la misma regla.
- Los callbacks del DAG registran cada ejecución, con éxito o fallo, en `meta.pipeline_runs`.
- `data/backups/` no está versionado. Airflow la ve montada en `/opt/airflow/backups` (`NEXORA_BACKUP_DIR`) y escribe con `uid 50000`.

### 6.2 Preparación

```bash
make backup-dir
make db-grants
```

- `make backup-dir` crea `data/backups` con dueño `50000:0` y modo `775`.
- `make db-grants` crea de forma idempotente el rol `backup_reader`, con la contraseña de `BACKUP_READER_PASSWORD` en `.env`, y la base de prueba `nexora_restore_check`, cuyo dueño es `etl_writer` y a la que solo `etl_writer` puede conectarse. Sin `BACKUP_READER_PASSWORD`, falla. También pasa a `etl_writer` los objetos de dbt que sean de otro rol, porque dbt solo puede reemplazar los suyos (§2.1).

### 6.3 Respaldo manual y verificación

```bash
$AIRFLOW dags test dag_backup_postgres <fecha ISO>
R=$(ls -1 data/backups | grep -E '^[0-9]{8}T[0-9]{6}Z$' | sort | tail -1)
(cd data/backups/$R && sha256sum -c manifest.sha256)
wc -l < data/backups/$R/manifest.jsonl
```

`sha256sum -c` debe imprimir `airflow.dump: OK`, `nexora.dump: OK` y `superset.dump: OK`, y `manifest.jsonl` debe tener 3 líneas. Para comprobar que la ejecución quedó registrada:

```bash
$PSQL -c "select dag_id, run_id, state, start_ts, end_ts from meta.pipeline_runs where dag_id = 'dag_backup_postgres' order by recorded_ts desc limit 1"
```

### 6.4 Restauración de prueba

La restauración escribe en la base aparte `nexora_restore_check`, nunca en `nexora`:

```bash
mkdir -p data/restore-tmp
PATH="$PWD/.venv/bin:$PATH" TMPDIR="$PWD/data/restore-tmp" bash scripts/restore_backup.py --target-db nexora_restore_check
```

- El script conecta como `etl_writer` con `NEXORA_PG_DSN` y `ETL_WRITER_PASSWORD`, del entorno o de `.env`.
- `--target-db` tiene que terminar en `_restore_check`, no ser `nexora`, `airflow`, `superset`, `postgres`, `template0` ni `template1`, existir y ser de `etl_writer`. Si no, sale con código 2 sin leer nada.
- Toma la carpeta completa más reciente de `--backup-dir`, que por defecto es `NEXORA_BACKUP_DIR` o `data/backups`, y verifica el SHA-256 y el tamaño de los tres volcados contra `manifest.sha256` y `manifest.jsonl`. Si algo no cuadra, sale con código 1 sin tocar ninguna base.
- `pg_restore` y `psql` son los de la imagen de Airflow (versión 18) y se ejecutan con `docker exec` en el scheduler, así que la carpeta debe estar dentro del destino montado (`data/backups`).
- `pg_restore` 18 convierte `nexora.dump` en SQL sin conectar a ninguna base, con `--clean --if-exists --no-owner --no-privileges` y sin la extensión `pg_stat_statements`, que no forma parte de los datos y que `etl_writer` no puede crear.
- Del SQL se quita la línea `SET transaction_timeout = 0;`, que `pg_restore` 18 siempre escribe y que el servidor, PostgreSQL 16, no admite. Si aparece más de una vez, o si `pg_restore` falla, el script sale con código 1 sin aplicar nada. El resto del SQL no cambia.
- `psql` aplica el SQL en una sola transacción con `ON_ERROR_STOP=1`: cualquier error deshace la restauración entera y sale con código 1.
- Al terminar compara el conteo de cada tabla restaurada con `row_counts` del manifiesto e imprime `tabla | origen (volcado) | restaurado`. También cuenta `nexora` antes y después para comprobar que no cambió. Sale con 0 solo si todo cuadra.
- La contraseña de `etl_writer` llega a `psql` solo por `PGPASSWORD` y nunca aparece en la línea de comandos.

El SQL generado se guarda en un archivo temporal, con permisos `0600`, que se borra al terminar pase lo que pase. Ocupa unas once veces más que `nexora.dump` (§6.6), así que hace falta ese espacio libre en disco. `TMPDIR` apunta a una carpeta en disco porque `/tmp` puede estar en memoria. `data/restore-tmp` no está versionado y se puede borrar al terminar.

`--clean --if-exists` hace la restauración repetible, tanto si `nexora_restore_check` está vacía como si ya tiene una restauración anterior. Si la restauración no cuadra, el respaldo de esa carpeta se considera inválido: se repite el respaldo (§6.3) y se vuelve a restaurar.

**Excepción, una sola vez.** `marts.mart_governance` era una tabla y ahora es una vista. Si `nexora_restore_check` conserva una restauración anterior a ese cambio, la siguiente falla con `"mart_governance" is not a view` y no aplica nada. Para saber si es el caso:

```bash
docker exec nexora-postgres psql -U nexora -d nexora_restore_check -At -c "select relkind from pg_class where oid = to_regclass('marts.mart_governance')"
```

`v` o ninguna salida: no hay que hacer nada. `r`: antes de restaurar, borrar esa tabla, solo en la base de prueba:

```bash
docker exec nexora-postgres psql -U nexora -d nexora_restore_check -c "drop table marts.mart_governance"
```

### 6.5 Prueba de alteración

Una copia del último respaldo con un byte cambiado tiene que rechazarse antes de tocar ninguna base:

```bash
T=$(mktemp -d)
cp -r data/backups/$R "$T/"
printf '\x00' | dd of="$T/$R/nexora.dump" bs=1 seek=4096 conv=notrunc status=none
PATH="$PWD/.venv/bin:$PATH" bash scripts/restore_backup.py --target-db nexora_restore_check --backup-dir "$T"; echo "exit=$?"
rm -rf "$T"
```

Resultado esperado: `exit=1`, con `nexora.dump: sha256 no coincide con manifest.jsonl` y `nexora.dump: sha256 no coincide con manifest.sha256`. La copia queda fuera del destino montado, pero la verificación de SHA-256 la rechaza antes de llegar a ese paso.

### 6.6 Tamaños y duraciones medidos

Medidos el 2026-12-22 (UTC) en el entorno local:

| Medida | Valor | Artefacto |
|---|---|---|
| `nexora.dump` | 103472837 B | Respaldo `20261222T015905Z`, ejecución `manual__2026-12-22T01:59:02.094810+00:00` de `dag_backup_postgres` (`manifest.jsonl`) |
| `airflow.dump` | 203937 B | Idem |
| `superset.dump` | 206040 B | Idem |
| Carpeta del respaldo, con manifiestos | 103884993 B | Idem (`du -sb`) |
| Duración de la ejecución completa | 14,6 s | `start_ts` → `end_ts` de esa ejecución en `meta.pipeline_runs` |
| Volcado de `nexora` | 11 s, con resolución de un segundo | `snapshot_ts` → `created_ts` de `nexora` en `manifest.jsonl` del respaldo `20261222T015905Z` |
| SQL generado por la restauración | 1132332796 B | `scripts/restore_backup.py --target-db nexora_restore_check` sobre `20261222T015905Z` |
| Duración de la restauración, de extremo a extremo | 25,09 s, con la verificación de SHA-256 y los conteos | Idem, medida puntual de esa ejecución del script; no queda un artefacto persistente |
| Tamaño de `nexora_restore_check` restaurada | 1287721443 B (1228 MB) | `pg_database_size` justo después de esa restauración; medida puntual, sin artefacto persistente (cambia con cada restauración) |
| Tablas comparadas | 37 tablas de `core`, `marts` y `meta`, con conteos iguales al manifiesto | Esa ejecución de `scripts/restore_backup.py`, contra `row_counts` de `manifest.jsonl` |

Son mediciones de una sola ejecución con los datos sintéticos locales; cambian con el volumen de datos.

## 7. Seguridad operativa

- SSH con llave; contraseña deshabilitada.
- Cortafuegos cerrado salvo SSH desde IP conocida.
- Sin puertos públicos: el acceso a BI va por túnel con autenticación.
- Rotación de secretos documentada y ejecutada al menos cada trimestre.
- El token Bearer de la API, su rotación y el usuario de aplicación de MongoDB están en [`05_governance_policy.md`](05_governance_policy.md) §10.
- `.env` con permisos restringidos y fuera de git.

### 7.1 Rotación de contraseñas locales de los roles

Las contraseñas de `airflow`, `superset`, `etl_writer`, `bi_reader`, `dq_runner` y `tms_writer` salen de `<ROL>_PASSWORD` en `.env` y se aplican solo al crear el volumen de PostgreSQL. La de `backup_reader` sale de `BACKUP_READER_PASSWORD` y se aplica al crear el rol, con el volumen nuevo o con el primer `make db-grants` (§6.2). Cambiar `.env` con el rol ya creado no cambia la contraseña en la base. El valor va dentro de URLs de conexión: sin `@`, `:` ni `/`.

**Opción A, con borrado de datos.** Editar `.env` y recrear el volumen. `make reset` borra el warehouse y los metadatos de Airflow y Superset:

```bash
make reset
make up
```

**Opción B, sin borrar datos.** Editar `<ROL>_PASSWORD` en `.env` y aplicar el mismo valor con `ALTER ROLE`. La contraseña se pasa como variable de entorno y `\getenv` la lee dentro de `psql`, así no queda escrita en el comando SQL. Ejemplo para `etl_writer`:

```bash
set -a; . ./.env; set +a
NEW_PASSWORD="$ETL_WRITER_PASSWORD" docker exec -i -e NEW_PASSWORD nexora-postgres \
    psql -U nexora -d nexora -v ON_ERROR_STOP=1 <<'SQL'
\getenv new_password NEW_PASSWORD
ALTER ROLE etl_writer PASSWORD :'new_password';
SQL
make up
```

`make up` recrea los contenedores cuya configuración cambió, de modo que Airflow toma las nuevas `AIRFLOW_PASSWORD` y `ETL_WRITER_PASSWORD`. Después de rotar:

| Rol | Qué más hacer |
|---|---|
| `airflow` | `make up` |
| `etl_writer` | `make up`. Lo usan la ingesta, `dag_build_marts` y el gobierno. Una construcción manual toma `ETL_WRITER_PASSWORD` del entorno, así que hay que volver a cargar `.env` (§2.1) |
| `superset` | `make up-bi` |
| `bi_reader` | `make import-superset`, que fija la contraseña de la conexión de Superset desde `.env` |
| `tms_writer` | Nada más: el publicador lee `TMS_WRITER_PASSWORD` del entorno o de `.env` en cada ejecución |
| `dq_runner` | Nada más: solo lo usa la comprobación del ensayo (§2.2), en solo lectura y sin contraseña, desde dentro del contenedor de PostgreSQL |
| `backup_reader` | `make up`, que recrea los contenedores de Airflow con la nueva `BACKUP_READER_PASSWORD`; después, un respaldo manual (§6.3) confirma el acceso |

### 7.2 Acceso a la UI y la API de Airflow

El usuario y la contraseña se toman de `AIRFLOW_ADMIN_USER` y `AIRFLOW_ADMIN_PASSWORD` en `.env`, sin valores por defecto publicados. Airflow usa SimpleAuthManager: el usuario configurado queda con rol `admin` y su contraseña se escribe en un archivo JSON dentro de un volumen de ejecución, fuera del repo. Las mismas credenciales valen para la interfaz web y para la API.

Para entrar en la UI, abrir `http://localhost:8080` y usar esas credenciales. Para la API, obtener primero un token con el mismo usuario y contraseña:

```bash
set -a; . ./.env; set +a
curl -sS -X POST http://localhost:8080/auth/token \
    -H 'Content-Type: application/json' \
    -d "{\"username\":\"$AIRFLOW_ADMIN_USER\",\"password\":\"$AIRFLOW_ADMIN_PASSWORD\"}"
```

La respuesta correcta incluye `access_token`; se envía en las peticiones siguientes como `Authorization: Bearer <token>`. Con una contraseña incorrecta la petición se rechaza y no devuelve token, así que esa misma llamada sirve para comprobar el acceso.

Para rotar la contraseña, editar solo `AIRFLOW_ADMIN_PASSWORD` en `.env` y repetir `make up`. No se usa `make reset` ni se borran volúmenes: el contenedor de inicialización reescribe el archivo de contraseñas en cada arranque y la API lo relee al emitir un token. La contraseña anterior deja de funcionar; verificar el cambio repitiendo `POST /auth/token` con ambos valores.

SimpleAuthManager está pensado para desarrollo: guarda las contraseñas en texto plano en un archivo de un volumen de ejecución, fuera del repo y del directorio de datos. No es un mecanismo para producción; mantener `.env` con permisos restringidos y no imprimir ni registrar credenciales ni tokens.

## 8. Instancia gratuita: inactividad

Los proveedores gratuitos pueden reclamar instancias ociosas. Mitigaciones:

1. Pipeline diario y latido sintético moderado.
2. Monitoreo de disponibilidad con alerta.
3. Si la instancia se detiene, reiniciar; los volúmenes se conservan.
4. Documentar el estado en el registro de incidentes.

## 9. Contactos y escalamiento

| Nivel | Quién | Cuándo |
|---|---|---|
| 1 | Responsable técnico | Cualquier alerta |
| 2 | Responsable de datos | Incidente alto o crítico |
| 3 | Responsable de negocio | Afectación a indicadores publicados |
