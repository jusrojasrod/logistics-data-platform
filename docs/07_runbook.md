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
| `prepare_inputs` | Instala los paquetes de dbt si faltan. Si algún recurso de la API no tiene filas en `raw.api_items`, carga su última ejecución `ok`; si ya las tiene, no lo toca | 5 min |
| `dbt_build` | Un único `dbt build`, conectado como `etl_writer`: `stg`, `quarantine`, `core`, `marts`, semillas y pruebas | 10 min |

**Las cifras de negocio no cambian de un día a otro.** El generador usa una semilla y una fecha de corte fijas, así que cada construcción repite OTIF, costos y márgenes mientras no se carguen otros datos. Sí cambian los datos de gobierno. Los gráficos basados en los marts pueden tardar hasta una hora en mostrar una construcción nueva, por la caché de Superset. Los de `core.fact_shipments` no usan caché y la muestran al momento.

**Base nueva.** La primera carga necesita una ejecución `ok` de cada recurso de la API. Hay que ejecutar antes `dag_ingest_batch` y `dag_ingest_apis`; si no, `prepare_inputs` falla con `sin ejecución ok:` y los recursos que faltan.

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

## 3. Diagnóstico por síntoma

| Síntoma | Revisar | Acción |
|---|---|---|
| Un DAG no aparece | `docker compose logs airflow-dag-processor` | Error de importación o ruta de DAGs |
| Tarea falla por conexión | Variables de entorno del contenedor | Verificar DSN y salud de Postgres |
| No hay datos nuevos | `meta.batch_watermarks` frente a `max(updated_at)` de `tms.<tabla>` (§4.1) | Si `tms` no tiene filas posteriores al watermark, falta publicar; si las tiene, ejecutar de nuevo la extracción |
| Los dashboards no reflejan lo último de `raw` | Última fila de `dag_build_marts` en `meta.pipeline_runs` (§2.1) | Corregir la causa y relanzar la construcción |
| dbt falla con `must be owner of` | Dueño de la tabla o vista: tiene que ser `etl_writer` | `make db-grants` le pasa los objetos de dbt; después, relanzar (§2.1). En la VM no hay `make`: comandos debajo de esta tabla |
| Cuarentena crece | `select rule_id, count(*) from quarantine.*` | Identificar regla y fuente |
| Dashboard lento | `pg_stat_statements` | Revisar consulta y caché |
| Superset no arranca | `docker compose logs superset` | Migración pendiente o secreto vacío |

**`must be owner of` en la VM.** Lo mismo que `make db-grants`, y su comprobación. Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`:

```bash
docker exec -i nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 < infra/postgres/init/05_grants.sql; echo "grants rc=$?"
docker exec nexora-postgres psql -U nexora -d nexora -At -c "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace where c.relkind in ('r', 'v') and pg_get_userbyid(c.relowner) <> 'etl_writer' and (n.nspname in ('stg', 'quarantine', 'core', 'marts') or (n.nspname = 'meta' and c.relname in ('kpi_targets', 'dq_rules', 'access_matrix')))" </dev/null
```

Salida esperada: `grants rc=0` y `0`. Después se relanza la construcción (§2.1).

## 4. Reproceso

1. Identificar la ventana afectada.
2. Reejecutar la ingesta: la extracción de `tms` continúa desde el watermark de cada tabla (§4.1) y los archivos ERP y CRM se deciden por su hash (§4.2).
3. Reconstruir. Para todo el proyecto, relanzar `dag_build_marts` (§2.1). Para un modelo y lo que depende de él, con `.env` cargado como en §2.1: `.venv/bin/dbt build --project-dir dbt --profiles-dir dbt --select <modelo>+`. En la VM, el comando de debajo de esta lista.
4. Verificar conteos contra la fuente.
5. Registrar el incidente y la causa.

**Un modelo en la VM (paso 3).** El `.venv` de la VM no trae dbt, así que se lanza dentro del contenedor, sin otra construcción en marcha. Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`:

```bash
docker exec nexora-airflow-scheduler dbt build --project-dir /opt/airflow/dbt --profiles-dir /opt/airflow/dbt --select '<modelo>+' </dev/null; echo "dbt build rc=$?"
```

Salida esperada: `Done.` con `ERROR=0` y `dbt build rc=0`. Conecta como `etl_writer` con las variables del contenedor, así que no hay que cargar `.env`. Necesita `dbt/dbt_packages`, que instala la primera ejecución de `dag_build_marts`.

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
- `data/archive/` no está versionado. Airflow escribe con el uid de `AIRFLOW_UID` en `.env`, que debe ser la salida de `id -u` (tu usuario; 50000 es solo el predeterminado de la imagen). Si la carpeta no existe o tiene otro dueño, `make archive-dir` la crea con dueño `AIRFLOW_UID:0` y modo `775`.

Archivo manual de una partición concreta:

```bash
$AIRFLOW dags test dag_archive_raw <fecha ISO> --conf '{"partition":"YYYY-MM"}'
ls data/archive/YYYY-MM/
```

### 5.2 Restauración de prueba

La restauración de prueba escribe en el esquema `archive_restore`, cuyo dueño es `etl_writer`. Lo crea de forma idempotente `make db-grants` (`infra/postgres/init/05_grants.sql`), sin conceder `CREATE` sobre la base. En la VM no hay `make`: se usa el comando equivalente de §3. En un volumen nuevo lo crea el init de PostgreSQL. Antes de restaurar, comprobar que existe con ese dueño:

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
- Permisos: cada carpeta de respaldo queda en `0700` y cada volcado y manifiesto en `0600`, fijados con `chmod` explícito antes de verificar, sea cual sea la umask. Solo el dueño (`AIRFLOW_UID`) puede leerlos. Si un `chmod` falla, la ejecución falla y borra la `.partial`.
- `apply_retention` borra las carpetas cuya fecha UTC del nombre tiene más de 30 días: las de 29 y 30 días se conservan y la de 31 se borra. La carpeta recién escrita nunca se borra. Las `.partial` huérfanas, por ejemplo las de un contenedor detenido a mitad de volcado, siguen la misma regla.
- Los callbacks del DAG registran cada ejecución, con éxito o fallo, en `meta.pipeline_runs`.
- `data/backups/` no está versionado. Airflow la ve montada en `/opt/airflow/backups` (`NEXORA_BACKUP_DIR`) y escribe con el uid de `AIRFLOW_UID`. Con `AIRFLOW_UID` = `id -u`, tu usuario verifica (`sha256sum -c`) y restaura los respaldos sin `sudo`.

### 6.2 Preparación

```bash
make backup-dir
make db-grants
```

- `AIRFLOW_UID` en `.env` debe ser la salida de `id -u`. `make backup-dir` y `make archive-dir` lo toman del entorno o, si no, de `.env` (50000 si no hay ninguno).
- `make backup-dir` crea `data/backups` con dueño `AIRFLOW_UID:0` y modo `700`.
- Si cambias `AIRFLOW_UID` en un entorno ya levantado, las carpetas y los respaldos existentes siguen siendo del uid anterior: hay que cambiar su dueño con `sudo chown -R <uid>:0 data/archive data/backups` y recrear el volumen de logs de Airflow (`nexora_airflow-logs`) con los contenedores de Airflow parados.
- En la VM de producción no hay `make`: `data/backups` se crea como el operador con `mkdir -p -m 700 data/backups` y ya queda con su dueño, porque allí `AIRFLOW_UID` es el uid del operador (§10.7). En un volumen nuevo de PostgreSQL, el rol `backup_reader` y `nexora_restore_check` los crea la inicialización de la base, con `BACKUP_READER_PASSWORD` del `.env`.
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

#### Dimensionado del disco en la VM de producción

La VM (§10) necesita espacio libre para cuatro cosas a la vez: los respaldos retenidos, el SQL temporal de una restauración de prueba, la base `nexora_restore_check` restaurada y las respuestas de la API que se guardan durante la ventana de 7 días (§8.1). La estimación sale de mediciones locales, no de la VM:

| Concepto | Cálculo | Estimación |
|---|---|---|
| Respaldos retenidos | 5 carpetas semanales en 30 días × 103884993 B | ≈ 0,52 GB (519424965 B) |
| SQL temporal de la restauración | Medida local del SQL generado | ≈ 1,13 GB (1132332796 B) |
| Base restaurada | Medida local de `nexora_restore_check` | ≈ 1,29 GB (1287721443 B) |
| `raw.api_payloads` en 7 días | 168 ingestas horarias × 28270592 B por ingesta, con índices | ≈ 4,75 GB (4749459456 B) |
| Total | Suma de las cuatro | ≈ 7,69 GB (7688938660 B) |

Cada respaldo manual (§6.3) suma otra carpeta hasta que la retención la borra. La estimación es válida mientras `nexora` tenga un tamaño parecido al local; con otro volumen de datos se recalcula con el mismo método.

**`raw.api_payloads` crece sin límite.** `dag_ingest_apis` guarda cada hora una copia entera de las respuestas y nada las borra. Con datos iguales a los locales serían unos 248 GB en un año, más que el disco de 200 GB, que se llenaría en unos 9 meses como mucho. Hay que decidir cuánto se conserva de esa colección antes de que pasen 6 meses desde la apertura de la ventana:

| Dato | Valor |
|---|---|
| Fecha límite de la retención de `raw.api_payloads` (apertura de §8.1 + 6 meses) | por anotar al abrir la ventana |

Método en la VM, en la terminal SSH de la VM y la carpeta `~/logistics-data-platform/repo`, justo después de un respaldo y una restauración de prueba (§10.10):

```bash
df -B1 --output=avail . /var/lib/docker
du -sb "data/backups/$(ls -1 data/backups | grep -E '^[0-9]{8}T[0-9]{6}Z$' | sort | tail -1)"
docker exec nexora-postgres psql -U nexora -d nexora -At -c "select pg_database_size('nexora'), pg_database_size('nexora_restore_check')"
docker exec nexora-mongo du -sb /data/db
```

- `df` imprime una cabecera `Avail` y, por ruta, los bytes libres: la del checkout (respaldos y SQL temporal en `data/restore-tmp`) y la de Docker (la base restaurada vive en el volumen de PostgreSQL). Si las dos rutas están en el mismo disco, imprimen el mismo valor y la estimación completa se compara con él; si no, cada parte con la suya.
- `du -sb` da el tamaño real de la carpeta del último respaldo y `pg_database_size` el de las dos bases.
- `du -sb /data/db` da el tamaño de toda la MongoDB, con `raw.api_payloads` como parte principal. Repetirlo días después muestra su crecimiento real.
- Criterio: el espacio libre tiene que cubrir el total estimado. Si no lo cubre, no se sigue con la activación de los DAGs (§10.12) hasta resolverlo.

Valores en la VM:

| Medida | Valor | Fecha | Artefacto |
|---|---|---|---|
| Espacio libre (`df`) | por medir | por medir | por medir |
| Carpeta del último respaldo (`du -sb`) | por medir | por medir | por medir |
| `nexora` y `nexora_restore_check` (`pg_database_size`) | por medir | por medir | por medir |
| MongoDB (`du -sb /data/db`) | por medir | por medir | por medir |

## 7. Seguridad operativa

- SSH solo con llave, sin contraseña y sin `root` (`infra/oracle/bootstrap.sh`, §10.6).
- Dos cortafuegos: la Security List de Oracle Cloud admite solo 22/tcp desde la IP del operador, y en la VM `ufw` deniega toda la entrada salvo 22/tcp y la interfaz `tailscale0`. `fail2ban` vigila `sshd`.
- Sin puertos públicos: el acceso a Superset y Airflow va por Tailscale con HTTPS (`tailscale serve`, certificado de la tailnet), solo desde los dispositivos autorizados de la tailnet. Los contenedores publican sus puertos solo en `127.0.0.1`. La política de acceso de la tailnet se gestiona en la consola de Tailscale y da acceso solo a quien deba entrar.
- Superset y Airflow piden su propio usuario y contraseña: estar en la tailnet no basta para entrar. Airflow usa SimpleAuthManager (§7.2); en producción solo es alcanzable por la tailnet y su contraseña está en el `.env` de la VM.
- Actualizaciones de seguridad automáticas y diarias (`unattended-upgrades`, también para Tailscale), sin reinicio automático (§10.13).
- El grupo `docker` equivale a `root`: el operador de la VM pertenece a él para usar Docker sin `sudo`, y nadie más debe pertenecer (§10.15).
- Rotación de secretos documentada y ejecutada al menos cada trimestre.
- El token Bearer de la API, su rotación y el usuario de aplicación de MongoDB están en [`05_governance_policy.md`](05_governance_policy.md) §10.
- `.env` con permisos restringidos (600) y fuera de git. En la VM lo genera `infra/oracle/init_env.sh` con secretos aleatorios, sin mostrarlos (§10.7).
- Ni el nombre de la VM en la tailnet, ni sus direcciones, ni la IP pública se escriben en el repositorio: este runbook usa `<ts-host>` y `<ip-pública>`.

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
| `dq_runner` | Nada más: ningún servicio del stack se conecta hoy con este rol |
| `backup_reader` | `make up`, que recrea los contenedores de Airflow con la nueva `BACKUP_READER_PASSWORD`; después, un respaldo manual (§6.3) confirma el acceso |

### 7.2 Acceso a la UI y la API de Airflow

El usuario y la contraseña se toman de `AIRFLOW_ADMIN_USER` y `AIRFLOW_ADMIN_PASSWORD` en `.env`, sin valores por defecto publicados. Airflow usa SimpleAuthManager: el usuario configurado queda con rol `admin` y su contraseña se escribe en un archivo JSON dentro de un volumen de ejecución, fuera del repo. Las mismas credenciales valen para la interfaz web y para la API.

Para entrar en la UI, abrir `http://localhost:8080` (en producción, `https://<ts-host>:8443/` desde un dispositivo de la tailnet, §10.9) y usar esas credenciales. Para la API, obtener primero un token con el mismo usuario y contraseña:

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

Oracle Cloud puede reclamar una instancia Always Free ociosa: lo hace si, durante 7 días, el percentil 95 del uso de CPU, el de red y, en las formas Ampere A1, el de memoria quedan todos por debajo del 20 %. Basta con que uno de los tres supere el 20 % para que la instancia no se considere ociosa.

Mitigación:

1. Los DAGs del pipeline corren programados cada día (§10.12).
2. Se mide el uso real en una ventana de 7 días (§8.1 y §8.2).
3. Latido sintético solo si la medición lo exige: si los tres p95 de la ventana quedan por debajo del 20 %, hace falta una carga adicional; si alguno llega al 20 %, no. La decisión se anota en §8.2 con las cifras.
4. Si la instancia se detiene, se arranca desde la consola de Oracle Cloud; los volúmenes se conservan y los contenedores vuelven solos (`restart: unless-stopped`).

### 8.1 Muestreo y ventana de medición

`bootstrap.sh` instala `/etc/cron.d/nexora-usage`, que cada minuto lanza `infra/oracle/usage_sampler.sh sample` como el operador. Cada ejecución añade una línea a `~/nexora-usage/usage.csv` (fuera del repo, carpeta 700 y archivo 600) con la hora UTC, los contadores de CPU de `/proc/stat`, la memoria total y disponible de `/proc/meminfo` y los bytes recibidos y enviados de la interfaz de la ruta por defecto. Comprobación, en la terminal SSH de la VM:

```bash
tail -n 2 ~/nexora-usage/usage.csv
```

Salida esperada: dos líneas de 15 campos separados por comas, la primera con una hora UTC (`AAAA-MM-DDTHH:MM:SSZ`) de hace menos de dos minutos.

**Apertura y cierre.** La ventana abre en la primera hora UTC completa tras terminar bien la ejecución que crea el último de los seis `unpause` (si termina a las 10:17:42Z, abre a las 11:00:00Z) y cierra 7 días después. El mismo bloque que despausa calcula las dos horas (§10.12). Las ejecuciones que lanzan los propios `unpause` empiezan antes de la apertura y quedan fuera de la ventana.

**Al abrir se anota** (en la terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`):

```bash
git rev-parse HEAD
docker inspect -f '{{.Name}} {{.Created}} {{.State.StartedAt}}' $(docker ps -q)
for d in dag_ingest_batch dag_ingest_apis dag_build_marts dag_governance_quality dag_archive_raw dag_backup_postgres; do docker exec nexora-airflow-scheduler airflow dags list-runs "$d" -o plain | awk '$1 ~ /^dag_/'; done
```

Salida esperada: el commit desplegado; una línea por contenedor con su nombre, `Created` y `StartedAt`; y, por DAG, la cabecera y todas sus ejecuciones (el `awk` quita el aviso de configuración que Airflow imprime por la salida estándar).

| Dato de la apertura | Valor |
|---|---|
| `ultimo_fin`: fin de la última ejecución creada al despausar | por medir |
| Apertura | por medir |
| Cierre | por medir |
| Commit desplegado | por medir |
| `Created` y `StartedAt` de cada contenedor | por medir |
| Ejecuciones creadas al despausar, y repetidas si las hubo | por medir: se espera una por DAG (§10.12) |

**Durante la ventana** no se despliega código ni se recrean contenedores, y no se lanzan DAGs a mano; si ocurre, se anota aquí con su hora. Las ejecuciones manuales no cuentan en el KPI 26, que solo toma `run_type = 'scheduled'`. Un fallo de una ejecución programada sí cuenta: es el dato.

**Regla de reinicio.** La ventana empieza de nuevo, con una apertura nueva y el motivo anotado en la tabla de incidencias de §8.2, si se cumple cualquiera de estas condiciones:

- (a) `usage_sampler.sh report` sobre la ventana da `hueco_max_s` mayor que 86400: la VM estuvo parada más de 24 horas. `hueco_max_s` es el mayor hueco entre dos muestras consecutivas dentro de la ventana; no cuenta el tiempo entre la apertura y la primera muestra ni entre la última muestra y el cierre.
- (b) `git rev-parse HEAD` en la VM no coincide con el commit anotado al abrir: hubo un redespliegue de código.
- (c) Algún contenedor tiene un `Created` posterior a la apertura: se recreó con `up`, es decir, hubo un redespliegue.

Un `StartedAt` posterior a la apertura con un `Created` anterior es un reinicio del contenedor (por `unless-stopped`, por una actualización de Docker o por un reinicio de la VM). Se anota y no reinicia la ventana, salvo que también se cumpla (a).

### 8.2 Cierre de la ventana

La consulta del KPI 26 se lanza **no antes de cierre + 2 horas**: los callbacks registran cada ejecución al terminar, y ese margen deja que las iniciadas cerca del cierre ya figuren en `meta.pipeline_runs`. En la terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`, con `<apertura>` y `<cierre>` de §8.1 y `<gbps>` el ancho de banda de la forma que muestra la consola de Oracle Cloud:

```bash
docker exec nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At -c "select to_char(100.0 * count(*) filter (where state = 'success') / nullif(count(*), 0), 'FM990.0'), count(*) from meta.pipeline_runs where run_type = 'scheduled' and start_ts >= '<apertura>'::timestamptz and start_ts < '<cierre>'::timestamptz"
bash infra/oracle/usage_sampler.sh report '<apertura>' '<cierre>' --nic-gbps <gbps>
git rev-parse HEAD
docker inspect -f '{{.Name}} {{.Created}} {{.State.StartedAt}}' $(docker ps -q)
```

Salida esperada:

- la consulta, una línea `<porcentaje>|<conteo>` con un conteo mayor que 0;
- `report`, las líneas `muestras=`, `intervalos_cpu=`, `intervalos_red=`, `cpu_p95_pct=`, `memoria_p95_pct=`, `red_rx_p95_bytes_s=`, `red_tx_p95_bytes_s=`, `red_p95_bytes_s=`, `red_p95_pct=` y `hueco_max_s=` (sin `--nic-gbps`, `red_p95_pct` sale como «por medir»);
- el mismo commit que en la apertura y ningún `Created` posterior a la apertura.

Si no se cumple la regla de reinicio de §8.1, la ventana empieza de nuevo y estos valores no se publican.

| Resultado de la ventana | Valor |
|---|---|
| KPI 26, tasa de éxito del pipeline (ejecuciones programadas) | por medir |
| Ejecuciones programadas en la ventana | por medir |
| p95 de CPU | por medir |
| p95 de memoria | por medir |
| p95 de red (bytes/s y % del ancho de banda de la forma) | por medir |
| `hueco_max_s` | por medir |
| Decisión sobre el latido | por medir |
| Fecha de la consulta | por medir |

El valor del KPI 26 se copia también a [`02_kpi_catalog.md`](02_kpi_catalog.md) (`DG-05`) con su fecha y su artefacto.

Incidencias de la ventana (reinicios de contenedores o de la VM, despliegues, ejecuciones manuales, reinicios de la ventana):

| Fecha (UTC) | Incidencia | Efecto en la ventana |
|---|---|---|
| — | Ninguna registrada todavía | — |

## 9. Contactos y escalamiento

| Nivel | Quién | Cuándo |
|---|---|---|
| 1 | Responsable técnico | Cualquier alerta |
| 2 | Responsable de datos | Incidente alto o crítico |
| 3 | Responsable de negocio | Afectación a indicadores publicados |

## 10. Producción en Oracle Cloud

La plataforma de producción corre en una VM Ampere A1 de Oracle Cloud (Always Free, [ADR-008](adr/ADR-008-oracle-always-free.md)) con acceso privado por Tailscale ([ADR-017](adr/ADR-017-tailscale-private-access.md)). Esta sección sigue el orden de una instalación nueva. Lo que solo se conoce tras ejecutarlo en la VM figura como «por medir» o «por anotar».

### 10.1 Convenciones

- **Terminal local:** la del equipo del operador, en la carpeta `repo/` del clon local.
- **Terminal SSH de la VM:** `ssh ubuntu@<ip-pública>` y, salvo que se diga otra cosa, la carpeta `~/logistics-data-platform/repo`. El operador es el usuario `ubuntu` que crea la imagen de Oracle Cloud con la llave SSH del operador; no se crea otro usuario.
- **Consola de Oracle Cloud** y **consola de Tailscale:** sus interfaces web.
- `<ip-pública>` es la IP pública de la VM; `<ts-host>`, el nombre completo de la VM en la tailnet (MagicDNS). Ni estos valores ni el nombre de la tailnet se escriben en el repositorio, en commits ni en issues.
- Lo que exige `root` en la VM se hace solo con `sudo bash infra/oracle/bootstrap.sh [--check]`. El resto se ejecuta como `ubuntu`, sin `sudo`.
- En la VM no hay `make`: se usan los comandos directos. Los de Compose llevan siempre los tres archivos; en cada sesión de la terminal SSH de la VM se define una vez:

```bash
cp_prod() { docker compose -f docker-compose.yml -f docker-compose.bi.yml -f infra/oracle/docker-compose.prod.yml "$@"; }
```

### 10.2 Crear la VM

Consola de Oracle Cloud, «Compute» → «Instances» → «Create instance»:

1. Nombre: uno genérico, sin datos personales ni de la empresa. Es también el nombre de máquina y, por tanto, el nombre en la tailnet, que queda en los registros públicos de Certificate Transparency al emitir el certificado HTTPS.
2. Imagen: Canonical Ubuntu 24.04 (la variante aarch64, que la consola elige al cambiar a una forma Ampere).
3. Forma: Ampere, `VM.Standard.A1.Flex`, con 2 OCPU y 12 GB de memoria.
4. Red: subred pública con IPv4 pública asignada.
5. Llave SSH: la llave pública del operador (`~/.ssh/<llave>.pub` del equipo local).
6. Volumen de arranque: tamaño personalizado de 200 GB.

Salida esperada: la instancia en estado «Running» y su IP pública en la página de detalle. Si la región no tiene capacidad A1, la creación falla con «Out of host capacity»: se reintenta más tarde o en otra región.

Comprobación, en la terminal local:

```bash
ssh ubuntu@<ip-pública> uname -m
ssh ubuntu@<ip-pública> grep VERSION_ID /etc/os-release
```

Salida esperada: `aarch64` y `VERSION_ID="24.04"`.

### 10.3 Security List

Consola de Oracle Cloud, «Networking» → «Virtual cloud networks» → la VCN de la instancia → «Security Lists» → la lista de la subred → «Ingress Rules»:

1. La regla de 22/tcp pasa de `0.0.0.0/0` a `<tu-ip>/32`, donde `<tu-ip>` es la IP pública actual del equipo local (por ejemplo, la que devuelve `curl -4 -s https://ifconfig.me` en la terminal local).
2. Ninguna otra regla de entrada TCP o UDP. Las reglas ICMP que Oracle Cloud crea por defecto no abren puertos y se dejan.

Salida esperada: la lista de reglas de entrada con una sola regla TCP, destino 22, origen `<tu-ip>/32`. En la terminal local, `ssh ubuntu@<ip-pública> true` sigue funcionando (salida 0).

**Si la IP del equipo local cambia,** SSH deja de responder (`Connection timed out`). Se corrige editando el origen de esa misma regla con la IP nueva.

### 10.4 Tailscale: cuenta y consola

Consola de Tailscale:

1. Crear una cuenta en el plan gratuito.
2. En «DNS», activar MagicDNS y, en el mismo apartado, los certificados HTTPS («HTTPS Certificates»).
3. En «Access controls», dejar acceso a la VM solo a quien deba entrar. Con la política por defecto, todo miembro de la tailnet alcanza todos los dispositivos.
4. Para comprobar el acceso desde el equipo local, instalar Tailscale en él e iniciar sesión con la misma cuenta.

Salida esperada: en «DNS», MagicDNS y HTTPS Certificates aparecen activados, y el nombre de la tailnet, que no se copia al repositorio.

El alta de la VM en la tailnet se hace en §10.6 y es solo interactiva: no se usan auth keys.

### 10.5 Código en la VM

Terminal SSH de la VM, carpeta `~` (el home de `ubuntu`), con `<url-del-repositorio>` la URL HTTPS pública del repositorio y `<rama>` la rama que se despliega (`main` en operación normal):

```bash
git clone --branch <rama> <url-del-repositorio> logistics-data-platform/repo
cd logistics-data-platform/repo
git rev-parse --abbrev-ref HEAD
```

Salida esperada: `Cloning into 'logistics-data-platform/repo'...` y, al final, el nombre de la rama. Los cambios posteriores llegan con `git pull --ff-only` desde esa carpeta; durante la ventana de medición de §8.1 no se actualiza el código.

La ruta del checkout no puede contener comillas simples, `%` ni saltos de línea: `bootstrap.sh` la escribe en el cron y lo rechaza.

### 10.6 Endurecimiento con `bootstrap.sh`

Antes de empezar, abre una segunda terminal SSH de la VM y déjala abierta hasta el final: si un cambio de SSH o del cortafuegos cortara el acceso, esa sesión sigue viva. Si ambas se pierden, queda la consola de Oracle Cloud (§10.14).

**1. Inventario de la VM recién creada.** Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`:

```bash
sudo bash infra/oracle/bootstrap.sh --check
```

Salida esperada: empieza por `== bootstrap --check (operador: ubuntu)`, imprime una línea `OK` o `FALLO` por comprobación, el bloque `-- Inventario (sin juzgar)` con `iptables -S INPUT` e `ip6tables -S INPUT`, y termina con `RESULTADO: <n> FALLOS` y salida 1. Es lo normal antes de aplicar. El inventario se guarda para compararlo con el del paso 4.

**2. Aplicar.** Misma terminal y carpeta:

```bash
sudo bash infra/oracle/bootstrap.sh
```

Salida esperada: los pasos `== Paquetes del archivo de Ubuntu`, `== Repositorio apt de Tailscale`, `== Actualizaciones automáticas`, `== SSH solo con llave y sin root`, `== fail2ban`, `== Cortafuegos (ufw)`, `== Docker y grupo docker` (con `ubuntu añadido al grupo docker` la primera vez), `== Cron del muestreo de uso` y `== Tailscale`. En el primer uso imprime `Abre en el navegador el enlace que aparece a continuación para dar de alta la VM.` y, a continuación, `tailscale up` muestra un enlace de inicio de sesión de Tailscale. Ábrelo en el navegador, inicia sesión con la cuenta de §10.4 y autoriza la máquina; el script sigue solo. Termina con:

```text
Bootstrap completo. Cierra y abre la sesión SSH y lanza: sudo bash infra/oracle/bootstrap.sh --check
```

Si `apt` tuviera que desinstalar algún paquete, el script se detiene sin tocar nada más (`apt no pudo instalar … sin desinstalar otros paquetes`). Si `sshd -t` falla, borra su archivo de configuración y SSH queda como estaba. El script es idempotente: se puede repetir.

**3. Cerrar y abrir la sesión.** El grupo `docker` solo vale en una sesión nueva. En la terminal SSH de la VM, `exit`; en la terminal local, `ssh ubuntu@<ip-pública>` otra vez, y:

```bash
id -nG
```

Salida esperada: la lista de grupos contiene `docker`.

**4. Comprobación.** Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`:

```bash
sudo bash infra/oracle/bootstrap.sh --check
```

Salida esperada, entre otras líneas `OK`:

- `passwordauthentication no`, `kbdinteractiveauthentication no`, `permitrootlogin no` y `pubkeyauthentication yes` (de `sshd -T`);
- `Status: active`, `Default: deny (incoming), allow (outgoing)…` y, como únicas reglas `ALLOW IN`, `22/tcp` y `Anywhere on tailscale0` (con sus variantes `(v6)`);
- la salida de `fail2ban-client status sshd`;
- `id -nG ubuntu:` con `docker`;
- `BackendState: Running` y la salida de `tailscale serve status` con los dos destinos de §10.9;
- el inventario de `iptables` e `ip6tables`;
- última línea `RESULTADO: OK`, con salida 0.

Comprobaciones desde la terminal local, sin `sudo`:

```bash
ssh -o PubkeyAuthentication=no -o PreferredAuthentications=password -o BatchMode=yes ubuntu@<ip-pública> true
ssh ubuntu@<ip-pública> systemctl is-active docker ufw fail2ban unattended-upgrades tailscaled
```

Salida esperada: `ubuntu@<ip-pública>: Permission denied (publickey).` y cinco líneas `active`.

**Inventario de `iptables` antes y después del bootstrap:** por anotar tras el primer bootstrap. Se compara el `iptables -S INPUT` y el `ip6tables -S INPUT` del paso 1 con los del paso 4 y aquí se escribe solo lo observado. Si alguna regla de la imagen impide que funcionen `ufw` o `tailscale0`, se detiene la instalación antes de cambiar `bootstrap.sh`.

Archivos del sistema que escribe `bootstrap.sh` (todos con dueño `root` y modo 644): `/etc/ssh/sshd_config.d/01-nexora-hardening.conf`, `/etc/fail2ban/jail.d/nexora-sshd.local`, `/etc/apt/apt.conf.d/20auto-upgrades`, `/etc/apt/apt.conf.d/52nexora-unattended-origins`, `/etc/apt/sources.list.d/tailscale.list`, `/usr/share/keyrings/tailscale-archive-keyring.gpg` y `/etc/cron.d/nexora-usage`.

### 10.7 `.env` de producción

Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`, sin `sudo`:

```bash
bash infra/oracle/init_env.sh
stat -c %a .env
```

El script pide, sin eco, `Contraseña para AIRFLOW_ADMIN_PASSWORD:` y `Contraseña para SUPERSET_ADMIN_PASSWORD:`. Teclea una contraseña fuerte para cada una; no pueden estar vacías ni llevar comilla simple. Salida esperada:

```text
init_env: .env escrito con modo 600; los valores no se muestran.
600
```

- Parte de `.env.example`. Genera al azar las contraseñas de los roles y servicios, `AIRFLOW_JWT_SECRET`, `NEXORA_API_TOKEN`, `SUPERSET_SECRET_KEY` y `AIRFLOW_FERNET_KEY`; pone en `NEXORA_MONGO_APP_DSN` la misma contraseña que en `MONGO_APP_PASSWORD`; fija `AIRFLOW_UID` con la salida de `id -u` y `NEXORA_SCALE=demo`. `SMTP_PASSWORD` queda vacía.
- Los usuarios de administrador son los de `.env.example` (`AIRFLOW_ADMIN_USER` y `SUPERSET_ADMIN_USER`).
- Ningún valor se imprime ni pasa por la línea de comandos de otro proceso.
- Si `.env` ya existe, falla con `init_env: .env ya existe; usa --force para reemplazarlo`. Reemplazarlo con `--force` cambia todos los secretos: las contraseñas de los roles de PostgreSQL solo se aplican al crear el volumen (§7.1).

### 10.8 Construcción y arranque

Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`, con `cp_prod` definida (§10.1):

```bash
mkdir -p -m 700 data/backups && mkdir -p -m 775 data/archive
cp_prod build
cp_prod up -d --wait; echo "up rc=$?"
```

Las imágenes se construyen en la VM para arm64, sin registro. Salida esperada: la construcción sin errores y `up rc=0`. `data/` no está versionada y se crea aquí con el operador como dueño.

Estado y memoria:

```bash
cp_prod config -q && echo config-ok
cp_prod ps --format '{{.Service}} {{.Health}}'
cp_prod ps -a --format '{{.Service}} {{.State}} {{.ExitCode}}' | grep '^airflow-init '
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
docker run --rm --entrypoint pg_dump nexora/airflow:3.4.0 --version
```

Salida esperada:

- `config-ok`;
- los 11 servicios de larga duración con `healthy`, incluidos `airflow-scheduler`, `airflow-dag-processor` y `airflow-triggerer`, cuyos healthchecks (`airflow jobs check --local`) añade el override de producción;
- `airflow-init exited 0`;
- en `docker stats`, tras la barra, los límites del override: Airflow API y scheduler 1.25GiB, dag-processor 896MiB, triggerer 640MiB, Superset 1.5GiB, worker 640MiB, beat 384MiB, PostgreSQL 2GiB, MongoDB 1GiB, Redis 512MiB y mock-api 256MiB (suma: 10 496 MiB);
- `pg_dump (PostgreSQL) 18.x`.

| Medida en la VM | Valor | Fecha |
|---|---|---|
| Memoria usada por contenedor (`docker stats --no-stream`) | por medir | por medir |
| Duración de la construcción de las imágenes | por medir | por medir |

### 10.9 Acceso por Tailscale con HTTPS

`bootstrap.sh` publica con `tailscale serve` por HTTPS, con el certificado de la tailnet:

| Servicio | URL desde la tailnet | Destino en la VM |
|---|---|---|
| Superset | `https://<ts-host>/` | `http://127.0.0.1:8088` |
| Airflow | `https://<ts-host>:8443/` | `http://127.0.0.1:8080` |

Comprobación en la terminal SSH de la VM:

```bash
tailscale status
tailscale serve status
```

Salida esperada: `tailscale status` lista la VM (y los dispositivos de la tailnet) con salida 0; `tailscale serve status` muestra solo `https://<ts-host>` → `http://127.0.0.1:8088` y `https://<ts-host>:8443` → `http://127.0.0.1:8080`, sin Funnel.

Desde un equipo de la tailnet (terminal local, si el equipo local está en ella; cualquier carpeta):

```bash
curl -sI https://<ts-host>/ | head -1
curl -sI https://<ts-host>/superset/welcome/ | grep -iE '^(HTTP|location)'
curl -sI https://<ts-host>:8443/ | grep -iE '^(HTTP|location)'
curl -m 5 http://<ts-host>:8088; echo "rc=$?"
curl -m 5 http://<ts-host>:8080; echo "rc=$?"
```

Salida esperada: Superset responde `200` o `302` hacia `/login/`; `/superset/welcome/` sin sesión responde `302` con `location` de login; Airflow en `:8443` responde `200` o redirige a login; todo sin `-k`, porque el certificado es válido. Los dos `curl` por HTTP en claro fallan (`rc` distinto de 0).

Desde fuera de la tailnet (terminal local con Tailscale desconectado, cualquier carpeta):

```bash
for u in http://<ip-pública>:8088 http://<ip-pública>:8080 http://<ip-pública>:80 https://<ip-pública>; do curl -m 5 -sk -o /dev/null "$u"; echo "$u rc=$?"; done
```

Salida esperada: `rc` distinto de 0 en las cuatro URL.

Sockets en escucha, en la terminal SSH de la VM:

```bash
ss -tlnH | awk '{print $4}' | grep -vE '^(127\.[0-9.]+|\[::1\])(%[a-z0-9]+)?:[0-9]+$|:22$'
```

Salida esperada: solo direcciones de la tailnet (rango CGNAT de Tailscale y su prefijo IPv6) o ninguna línea. Cualquier otra dirección, como `0.0.0.0` o `[::]` en un puerto distinto del 22, es un servicio expuesto que se corrige antes de seguir.

Entrada con usuario: en el navegador de un dispositivo de la tailnet, abrir las dos URL y entrar con `SUPERSET_ADMIN_USER` y `AIRFLOW_ADMIN_USER` y sus contraseñas de §10.7. Salida esperada: la página de inicio de cada aplicación tras el login.

### 10.10 Datos, pipeline, respaldo y restauración

Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`. Entorno Python del anfitrión (lo usan `scripts/seed_db.sh` y `scripts/restore_backup.py`; `python3-venv` lo instala `bootstrap.sh`):

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
```

Salida esperada: termina con `Successfully installed …` y salida 0.

Datos del perfil `demo` y una ejecución correcta de cada pieza del pipeline, en este orden y sin pasar al siguiente paso si uno falla (se diagnostica con §3). `<fecha ISO>` es la fecha del día (por ejemplo, `2027-01-04`). Todos los bloques van en la terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`.

**1. Datos e ingesta.** Crean las tablas de `raw` y `meta` que leen los modelos:

```bash
bash scripts/seed_db.sh demo </dev/null; echo "seed rc=$?"
for d in dag_ingest_batch dag_ingest_apis; do docker exec nexora-airflow-scheduler airflow dags test "$d" <fecha ISO> </dev/null; echo "$d rc=$?"; done
```

Salida esperada: `seed rc=0`, `dag_ingest_batch rc=0` y `dag_ingest_apis rc=0`.

**2. Construcción de `core` y `marts`.** La hace `dag_build_marts` (§2.1), que en la primera ejecución también carga la API en `raw.api_items`. Primero se comprueba la versión de dbt de la imagen, fijada en `infra/airflow/requirements.txt`:

```bash
docker exec nexora-airflow-scheduler dbt --version </dev/null
```

Salida esperada: `installed: 1.12.8` en el apartado `Core`. Con otra versión no se sigue: se reconstruye la imagen con el `requirements.txt` del repositorio (§10.13).

Construcción y comprobaciones:

```bash
docker exec nexora-airflow-scheduler airflow dags test dag_build_marts <fecha ISO> </dev/null > /tmp/build.log 2>&1; echo "dag_build_marts rc=$?"
grep -oE 'Done\. PASS.*TOTAL=[0-9]+' /tmp/build.log
docker exec nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At -c "select count(*), count(distinct dataset_name) from raw.api_items" </dev/null
for t in core.fact_shipments marts.mart_operations marts.mart_commercial marts.mart_governance; do echo "$t $(docker exec nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At -c "select count(*) from $t" </dev/null)"; done
docker exec nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At -c "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname in ('stg', 'quarantine', 'core', 'marts') and c.relkind in ('r', 'v') and pg_get_userbyid(c.relowner) <> 'etl_writer'" </dev/null
.venv/bin/python scripts/check_access_matrix.py </dev/null; echo "accesos rc=$?"
docker exec nexora-airflow-scheduler grep '^oom_kill ' /sys/fs/cgroup/memory.events </dev/null
git status --short
```

Salida esperada, en este orden:

- `dag_build_marts rc=0` y una línea `Done.` con `ERROR=0` y `TOTAL=432`. Los `WARN` se anotan en la tabla de medidas. Si falla con `sin ejecución ok:`, falta la ingesta de APIs del paso 1;
- `568722|3`: elementos de la API y recursos cargados;
- las tres tablas y la vista `mart_governance` con un conteo mayor que 0;
- `0` relaciones de otro dueño que `etl_writer` y `accesos rc=0`;
- `oom_kill 0` y `git status --short` sin líneas.

El registro completo queda en `/tmp/build.log`.

**3. Gobierno y archivo.** `dag_governance_quality` necesita `core`, `marts` y el manifiesto de dbt del paso 2:

```bash
for d in dag_governance_quality dag_archive_raw; do docker exec nexora-airflow-scheduler airflow dags test "$d" <fecha ISO> </dev/null; echo "$d rc=$?"; done
```

Salida esperada: `dag_governance_quality rc=0` y `dag_archive_raw rc=0`.

**4. Dashboards.** Antes del respaldo, para que `superset.dump` ya los incluya:

```bash
bash scripts/import_superset.sh </dev/null; echo "import rc=$?"
docker exec nexora-postgres psql -U nexora -d superset -At -c "select slug, published from dashboards order by slug" </dev/null
docker exec nexora-superset test ! -e /tmp/nexora_dashboards_import.zip </dev/null && echo sin-bundle
```

Salida esperada: cuatro líneas `Verificado dashboard: …` y `Accesos aplicados y objetos verificados por uuid`; `import rc=0`; `commercial-profitability|t`, `data-quality|t`, `my-operations|t` y `operations-overview|t`; y `sin-bundle`.

**5. Respaldo y restauración de prueba** (§6.3 y §6.4):

```bash
docker exec nexora-airflow-scheduler airflow dags test dag_backup_postgres <fecha ISO>; echo "rc=$?"
R2=$(ls -1 data/backups | grep -E '^[0-9]{8}T[0-9]{6}Z$' | sort | tail -1)
stat -c '%a %U %n' data/backups "data/backups/$R2" "data/backups/$R2"/*
(cd "data/backups/$R2" && sha256sum -c manifest.sha256)
mkdir -p data/restore-tmp && TMPDIR=$PWD/data/restore-tmp bash scripts/restore_backup.py --target-db nexora_restore_check </dev/null; echo "restore rc=$?"
```

Salida esperada: `rc=0`; `700 ubuntu` en `data/backups` y en la carpeta del respaldo, y `600 ubuntu` en los tres volcados y los dos manifiestos; `airflow.dump: OK`, `nexora.dump: OK` y `superset.dump: OK`; la tabla de conteos con origen y restaurado iguales y `restore rc=0`. Después, el dimensionado del disco con el método de §6.6.

#### Usuarios `bi_*`

La importación crea seis usuarios de prueba (`bi_operations`, `bi_commercial`, `bi_finance`, `bi_governance`, `bi_carrier_alpha` y `bi_carrier_beta`), que en producción comprueban la matriz de roles y la RLS. Comparten la contraseña aleatoria que `init_env.sh` escribe en `SUPERSET_BI_TEST_PASSWORD` (§10.7) y, como el resto de Superset, solo se alcanzan por la tailnet (§10.9).

**Cambiar `SUPERSET_BI_TEST_PASSWORD` en `.env` no rota la contraseña:** la importación solo la fija al crear cada usuario. Además, la siguiente importación falla, porque su comprobación HTTP entra con el valor nuevo. Para rotarla se edita el valor en `.env` y se restablece ese mismo valor en los seis usuarios, desde la interfaz de Superset como administrador o en la terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`:

```bash
for u in bi_operations bi_commercial bi_finance bi_governance bi_carrier_alpha bi_carrier_beta; do docker exec -it nexora-superset superset fab reset-password --username "$u"; done
```

El comando pide la contraseña dos veces por usuario, sin eco; no se usa `--password`, que la dejaría en la línea de comandos. Salida esperada: `User <usuario> reseted.` por cada uno. Para comprobarlo se repite el paso 4, con `import rc=0`.

#### Actualización de los dashboards

`dag_build_marts` reconstruye `core` y `marts` cada día a las 03:30, hora de Bogotá, y no hace falta volver a importar los dashboards. Con los datos fijos, las cifras de negocio no cambian de un día a otro; sí cambian las de gobierno (§2.1).

Las alertas diarias que quedan son las de la tabla de §5.3. En particular, DQ-006a (batch, 26 h) y DQ-006b (API, 2 h) siguen incumplidas y bajan el DQ Score y el «Cumplimiento de SLO». Reconstruir no las corrige, porque miden la antigüedad de la ingesta y no la de la construcción:

- los datos batch conservan la fecha de su carga en `raw` y no entran filas nuevas;
- la API se expone sola únicamente la primera vez; las ingestas horarias posteriores no llegan a `core` (§4.3).

El KPI 26 no cambia: ninguna de las dos reglas hace fallar un DAG.

Para relanzar la construcción completa se usan los dos comandos de §2.1, en la terminal SSH de la VM. Para un modelo y lo que depende de él, `dbt build --select` se lanza dentro del contenedor, porque el `.venv` del anfitrión no incluye dbt:

```bash
docker exec nexora-airflow-scheduler dbt build --project-dir /opt/airflow/dbt --profiles-dir /opt/airflow/dbt --select '<modelo>+' </dev/null; echo "dbt build rc=$?"
```

Salida esperada: `Done.` con `ERROR=0` y `dbt build rc=0`.

Durante la ventana de medición de §8.1 no se construye a mano; la construcción diaria forma parte de lo que se mide. Si es imprescindible relanzar, se anota en la tabla de incidencias de §8.2: no reinicia la ventana, pero añade carga y puede sesgar los p95.

#### Medidas

Prueba local del 2026-12-28, en el equipo de desarrollo y en un entorno separado; no son medidas de la VM. El scheduler ejecutó los DAGs, lanzados a la vez con `airflow dags trigger <dag>`, y todos terminaron en `success`, con `oom_kill 0`:

| DAGs a la vez | Memoria anónima máxima | Duración de cada uno |
|---|---|---|
| `dag_ingest_batch` | 439111680 B | 1 s |
| `dag_ingest_apis` | 604909568 B | 38 s |
| `dag_build_marts` | 823046144 B | 67 s |
| `dag_ingest_apis` y `dag_build_marts` | 874987520 B | 42 s y 71 s |
| `dag_ingest_apis` y `dag_governance_quality` | 738004992 B | 38 s y 4 s |
| `dag_ingest_apis` y `dag_ingest_batch` | 721711104 B | 38 s y 1 s |
| `dag_ingest_apis` y `dag_backup_postgres` | 815349760 B | 36 s y 12 s |
| `dag_ingest_apis` y `dag_archive_raw` | 793485312 B | 37 s y 2 s |

- **Origen de la memoria:** campo `anon` de `memory.stat` del contenedor del scheduler, leído cada 0,5 s. Incluye el propio scheduler y excluye la caché de disco.
- **Condiciones:** una ejecución de cada caso, con el scheduler limitado a 1280 MiB (1342177280 B) sin swap, con el healthcheck de producción y `AIRFLOW__CORE__PARALLELISM: "8"`. Los datos `demo` ya estaban cargados, así que el batch no encontró filas nuevas, y no había particiones que archivar.
- **Diferencia con la VM:** la ingesta usó páginas de 1000 elementos y hasta 200 peticiones por segundo. Los valores predeterminados, que son los de la VM, son 200 y 5, así que allí `dag_ingest_apis` tarda más y coincide más tiempo con los demás.
- **Por qué `PARALLELISM` es 8 en producción:** con el valor predeterminado de Airflow, 32, `dag_ingest_apis` y `dag_build_marts` a la vez llegaron a 1227300864 B. Terminaron bien, pero no dejaban sitio para el healthcheck, que ocupa unos 149 MiB. Con 32 también se midió `dag_build_marts` con la primera carga de la API: 1049628672 B y 100 s.

| Medida en la VM | Valor | Fecha |
|---|---|---|
| Duración de `seed_db.sh demo` | por medir | por medir |
| Duración de `dag_build_marts` y avisos (`WARN`) de dbt | por medir | por medir |
| Duración de la importación de los dashboards | por medir | por medir |
| Duración del respaldo y de la restauración | por medir | por medir |

### 10.11 Reinicio de la VM y comprobación

Antes de despausar los DAGs, se comprueba que todo vuelve solo tras un reinicio.

1. Consola de Oracle Cloud, «Compute» → «Instances» → la instancia → «Reboot» (reinicio normal). Salida esperada: la instancia pasa por «Stopping» y «Starting» y vuelve a «Running».
2. Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`:

```bash
sudo bash infra/oracle/bootstrap.sh --check
```

Salida esperada: `RESULTADO: OK` (las mismas comprobaciones de §10.6, paso 4).

3. Misma terminal y carpeta, sin `sudo` y sin ningún `up`, con `cp_prod` definida (§10.1):

```bash
uptime -s
systemctl is-active docker ufw fail2ban unattended-upgrades tailscaled cron
systemctl is-enabled docker ufw fail2ban unattended-upgrades tailscaled cron
cp_prod ps --format '{{.Service}} {{.Health}}' | grep -vc ' healthy$'
docker inspect -f '{{.Name}} {{.State.StartedAt}}' $(docker ps -q)
tail -n 2 ~/nexora-usage/usage.csv
tailscale serve status
```

Salida esperada: la hora de arranque posterior al reinicio; seis `active`; seis `enabled`; `0` servicios sin `healthy`; todos los `StartedAt` posteriores al arranque; dos líneas de muestreo con hora posterior al arranque; y los dos destinos de §10.9.

Si algo no vuelve solo, no se despausan los DAGs: se corrige en `bootstrap.sh` o en el override y se repite el reinicio.

### 10.12 Activación de los DAGs y apertura de la ventana

Los seis DAGs del pipeline nacen pausados y sin catchup. Se despausan por CLI, tras las ejecuciones correctas de §10.10 y el reinicio de §10.11. `dag_smoke` no tiene programación y sigue pausado.

Despausar un DAG lanza al momento la ejecución de su último horario vencido. En la prueba local del 2026-12-28 (§10.10), cada `unpause` creó una sola ejecución `scheduled` y las seis terminaron en `success`. Por eso se despausan de uno en uno, y cada uno espera a que termine la ejecución del anterior: los seis a la vez no respetarían el orden de los datos y podrían no caber en la memoria del scheduler.

**1. Despausar.** Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`. Espera hasta 40 minutos por DAG. Si la sesión se corta, se repite: un DAG ya despausado no crea otra ejecución por repetirlo.

```bash
bash <<'EOF'
runs() { docker exec nexora-postgres psql -U nexora -d airflow -At -c "select run_type, state from dag_run where dag_id = '$1' and run_type = 'scheduled' order by run_after desc limit 1" </dev/null; }
for d in dag_ingest_batch dag_ingest_apis dag_build_marts dag_governance_quality dag_archive_raw dag_backup_postgres; do
  docker exec nexora-airflow-scheduler airflow dags unpause "$d" </dev/null >/dev/null || { echo "FALLO unpause $d"; exit 1; }
  for i in $(seq 240); do sleep 10; r=$(runs "$d"); case "$r" in *success|*failed) break ;; esac; done
  echo "$d ${r:-sin-ejecucion}"
  [ "$r" = 'scheduled|success' ] || { echo "FALLO $d"; exit 1; }
done
t=$(date -u +%s)
echo "ultimo_fin=$(date -u -d "@$t" +%Y-%m-%dT%H:%M:%SZ)"
echo "apertura=$(date -u -d "@$(( (t / 3600 + 1) * 3600 ))" +%Y-%m-%dT%H:%M:%SZ)"
echo "cierre=$(date -u -d "@$(( (t / 3600 + 1) * 3600 + 7 * 86400 ))" +%Y-%m-%dT%H:%M:%SZ)"
docker exec nexora-airflow-scheduler grep '^oom_kill ' /sys/fs/cgroup/memory.events </dev/null
EOF
```

Salida esperada: seis líneas `<dag> scheduled|success`; `ultimo_fin`, `apertura` (la hora completa siguiente) y `cierre` (apertura + 7 días) en ISO 8601; y `oom_kill 0`.

**Si aparece `FALLO <dag>`,** los siguientes siguen pausados. Hay dos casos:

- La ejecución sigue en `running` o `queued`: se agotó la espera. Se repite el bloque 1.
- La ejecución está en `failed`: se corrige la causa con el registro de la tarea. Después se relanza esa misma ejecución con el bloque siguiente y se repite el bloque 1. Sin relanzarla, el bloque 1 volvería a leer `failed`.

Relanzar solo la última ejecución programada de un DAG, con `<dag_id>` cambiado por su nombre:

```bash
bash <<'EOF'
d='<dag_id>'
last="select * from dag_run where dag_id = '$d' and run_type = 'scheduled' order by run_after desc limit 1"
q() { docker exec nexora-postgres psql -U nexora -d airflow -At -c "$1" </dev/null; }
f=$(q "select to_char(logical_date at time zone 'UTC', 'YYYY-MM-DD') || 'T' || to_char(logical_date at time zone 'UTC', 'HH24:MI:SS.US') || '+00:00' from ($last) r where state = 'failed'")
if [ -n "$f" ]; then docker exec nexora-airflow-scheduler airflow tasks clear -y -s "$f" -e "$f" "$d" </dev/null; echo "clear rc=$?"; else echo "nada que repetir"; fi
q "select run_id, run_type, state, clear_number from ($last) r"
EOF
```

Salida esperada: `clear rc=0` y una fila `scheduled__…|scheduled|queued|1`, o ya `running`. Conserva su `run_id`, así que en `meta.pipeline_runs` queda una sola fila. No se lanza `airflow tasks clear` sin `-s` y `-e`: limpiaría todas las ejecuciones del DAG.

**2. Estado de los DAGs.**

```bash
docker exec nexora-airflow-scheduler airflow dags list -o plain </dev/null | awk '$1 ~ /^dag_/ && $1 != "dag_id" {print $1, $4}'
```

Salida esperada: `False` para los seis DAGs del pipeline y `True` para `dag_smoke`. Justo después se anotan en §8.1 las dos horas, el commit, los contenedores y las ejecuciones que hayan creado los `unpause`, con el bloque «Al abrir se anota»; y en §6.6, la fecha límite de la retención de `raw.api_payloads`.

**3. Primera construcción programada.** Se comprueba ahora y otra vez al día siguiente, después de las 04:00 de Bogotá:

```bash
docker exec nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At -c "select run_id, run_type, state, start_ts, end_ts from meta.pipeline_runs where dag_id = 'dag_build_marts' and run_type = 'scheduled' order by start_ts" </dev/null
docker exec nexora-airflow-scheduler grep '^oom_kill ' /sys/fs/cgroup/memory.events </dev/null
```

Salida esperada: al menos una fila con `scheduled` y `success`; al día siguiente, otra que empieza a las 03:30 de Bogotá (08:30 UTC); y `oom_kill 0`.

### 10.13 Actualizaciones

`unattended-upgrades` instala cada día las actualizaciones de seguridad de Ubuntu y las de Tailscale, sin reiniciar la VM, para no cortar ejecuciones. Una actualización de Docker reinicia los contenedores, que vuelven solos (`restart: unless-stopped`).

Cuando una actualización pide reinicio, existe `/var/run/reboot-required`. Terminal SSH de la VM, cualquier carpeta:

```bash
test -f /var/run/reboot-required && cat /var/run/reboot-required.pkgs
```

Salida esperada: sin salida si no hace falta reiniciar; si hace falta, la lista de paquetes que lo piden. En ese caso se reinicia desde la consola de Oracle Cloud y se comprueba como en §10.11, fuera del horario de los DAGs. Un reinicio durante la ventana de medición se anota en §8.2 y no la reinicia salvo que la VM pase más de 24 horas parada.

Para actualizar el código: terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`, `git pull --ff-only` y `cp_prod up -d --build --wait`. Salida esperada: `Fast-forward` (o `Already up to date.`) y salida 0. Recrear contenedores durante la ventana la reinicia (§8.1).

### 10.14 Rescate

| Situación | Qué hacer | Salida esperada |
|---|---|---|
| SSH no responde y la IP del equipo local cambió | Consola de Oracle Cloud: editar el origen de la regla 22/tcp de la Security List con la IP nueva (§10.3) | `ssh ubuntu@<ip-pública> true` sale 0 |
| SSH no responde por un cambio en la VM | Consola de Oracle Cloud, página de la instancia → «Console connection» → «Launch Cloud Shell connection», y entrar con un usuario con contraseña o revertir el cambio desde allí | Terminal de la VM en el navegador |
| La VM no aparece en la tailnet o la llave del nodo caducó | Terminal SSH de la VM, carpeta `~/logistics-data-platform/repo`: `sudo bash infra/oracle/bootstrap.sh`, que repite `tailscale up` si el nodo no tiene la sesión iniciada; abrir el enlace que imprime. Para evitar la caducidad, en la consola de Tailscale, «Machines» → la VM → «Disable key expiry» | `Bootstrap completo…` y, en `--check`, `BackendState: Running` |
| Tailscale caído | Se opera por SSH, que no depende de Tailscale | `ssh ubuntu@<ip-pública> true` sale 0 |
| La instancia está detenida | Consola de Oracle Cloud: «Start» en la página de la instancia y comprobación de §10.11 | «Running» y `RESULTADO: OK` |

La consola serie exige que la VM tenga un usuario con contraseña; si no lo tiene, el último recurso es reconstruir la VM desde esta sección, con los respaldos de `data/backups` copiados antes fuera de ella.

### 10.15 Grupo `docker`

`bootstrap.sh` añade a `ubuntu` al grupo `docker`, para que la operación diaria y las comprobaciones de este runbook usen Docker sin `sudo`. Pertenecer al grupo `docker` equivale a ser `root` en la VM: quien lo tiene puede montar cualquier carpeta del sistema en un contenedor. Por eso solo el operador pertenece a él, la VM no tiene otros usuarios con acceso SSH y la llave SSH del operador se trata como una credencial de administrador. Comprobación, en la terminal SSH de la VM: `getent group docker`. Salida esperada: `docker:x:<gid>:ubuntu`.
