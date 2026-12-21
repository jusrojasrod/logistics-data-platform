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

## 3. Diagnóstico por síntoma

| Síntoma | Revisar | Acción |
|---|---|---|
| Un DAG no aparece | `docker compose logs airflow-dag-processor` | Error de importación o ruta de DAGs |
| Tarea falla por conexión | Variables de entorno del contenedor | Verificar DSN y salud de Postgres |
| No hay datos nuevos | `meta.batch_watermarks` frente a `max(updated_at)` de `tms.<tabla>` (§4.1) | Si `tms` no tiene filas posteriores al watermark, falta publicar; si las tiene, ejecutar de nuevo la extracción |
| Cuarentena crece | `select rule_id, count(*) from quarantine.*` | Identificar regla y fuente |
| Dashboard lento | `pg_stat_statements` | Revisar consulta y caché |
| Superset no arranca | `docker compose logs superset` | Migración pendiente o secreto vacío |

## 4. Reproceso

1. Identificar la ventana afectada.
2. Reejecutar la ingesta: la extracción de `tms` continúa desde el watermark de cada tabla (§4.1) y los archivos ERP y CRM se deciden por su hash (§4.2).
3. Reconstruir los modelos afectados: `dbt build --select <modelo>+`.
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

1. Localizar las alertas de la última ejecución:

   ```bash
   $PSQL -c "select run_id, rule_id, dataset_name, observed_value, threshold, severity, action, notified_at from meta.dq_alerts where run_id = (select run_id from meta.dq_alerts order by created_at desc limit 1) order by severity, rule_id"
   ```

2. Si el DAG falló, buscar `DQ_ALERT_CALLBACK` en el log de la tarea `evaluate_quality` (interfaz de Airflow o salida de `airflow dags test`) y confirmar que las alertas de ese `run_id` tienen `notified_at`.
3. Comparar el valor observado con el de ejecuciones anteriores en `meta.dq_results` (`rule_id`, `value`, `rows_evaluated`, `measured_on`) para distinguir un fallo puntual de una tendencia.
4. Aplicar la acción declarada en la alerta: «Cuarentena» y «Deduplicar» se revisan en la cuarentena y el staging de la fuente (§3); «Inferido + alerta», en los miembros inferidos de la dimensión; «Alerta», con el diagnóstico de §3; «Bloqueo + alerta» detiene la publicación hasta corregir la causa.
5. Corregir en la fuente o en el modelo, reconstruir con `dbt build --select <modelo>+` (§4) y volver a ejecutar `$AIRFLOW dags test dag_governance_quality <fecha ISO>`. La regla debe dejar de generar alerta.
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

| Qué | Frecuencia | Retención |
|---|---|---|
| `pg_dump` del warehouse | Semanal | 30 días |
| Metadatos de Superset | Semanal | 30 días |
| Definiciones de dashboards | En cada cambio | Indefinida (git) |

## 7. Seguridad operativa

- SSH con llave; contraseña deshabilitada.
- Cortafuegos cerrado salvo SSH desde IP conocida.
- Sin puertos públicos: el acceso a BI va por túnel con autenticación.
- Rotación de secretos documentada y ejecutada al menos cada trimestre.
- El token Bearer de la API, su rotación y el usuario de aplicación de MongoDB están en [`05_governance_policy.md`](05_governance_policy.md) §10.
- `.env` con permisos restringidos y fuera de git.

### 7.1 Rotación de contraseñas locales de los roles

Las contraseñas de `airflow`, `superset`, `etl_writer`, `bi_reader`, `dq_runner` y `tms_writer` salen de `<ROL>_PASSWORD` en `.env` y se aplican solo al crear el volumen de PostgreSQL. Cambiar `.env` con el volumen ya creado no cambia la contraseña en la base. El valor va dentro de URLs de conexión: sin `@`, `:` ni `/`.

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
| `airflow`, `etl_writer` | `make up` |
| `superset` | `make up-bi` |
| `bi_reader` | `make import-superset`, que fija la contraseña de la conexión de Superset desde `.env` |
| `tms_writer` | Nada más: el publicador lee `TMS_WRITER_PASSWORD` del entorno o de `.env` en cada ejecución |
| `dq_runner` | Nada más: ningún servicio del stack se conecta hoy con este rol |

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
