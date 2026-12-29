# ¿En qué fallan los envíos de Nexora y dónde conviene mirar primero?

**Nexora Data Platform**: plataforma de datos para una operación logística, desde las fuentes hasta la respuesta a preguntas de negocio.

**Español** · [English](docs/README.en.md)

[![ci](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/ci.yml)
[![structure-guard](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/structure-guard.yml/badge.svg)](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/structure-guard.yml)
[![Licencia MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Aviso:** Nexora Logística es una empresa ficticia y todos los datos son sintéticos. Los patrones los pone el programa que genera los datos: el análisis los encuentra, pero no describe un negocio real.

**En resumen.** Nexora incumple **tres de cada diez envíos, sobre todo por retraso**. El servicio baja en **los mismos cuatro meses cada año**, y **las tarifas más altas no traen mejor servicio**. El costo por envío parece saltar en enero, pero es un efecto de **la fecha en que se registra**, no de la operación.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="docs/assets/story/es/cards-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="docs/assets/story/es/cards-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/story/es/cards-wide-dark.svg">
  <img src="docs/assets/story/es/cards-wide-light.svg" width="100%" alt="Cuatro cifras: 71,0 % de los envíos llega completo y a tiempo; 55,8 % de los fallos es por retraso; 5,4 puntos menos de cumplimiento en abril, mayo, octubre y noviembre; un 39 % más de costo por km en la tarifa alta que en la baja.">
</picture>

<sub>**Cumplir** es entregar completo y dentro de la fecha prometida; en logística se llama OTIF (*on time, in full*). Cifras del ensayo del 2026-12-29, con envíos recogidos del 2024-12-01 al 2026-11-09.</sub>

## Lo que dicen los datos

### 1. Tres de cada diez envíos no cumplen lo prometido, y el motivo principal es el retraso

*Pregunta de Operaciones: ¿en qué fallan los envíos que no cumplen?*

El 71,0 % de los envíos llega completo y a tiempo. Del resto, más de la mitad sí se entrega, pero tarde: el retraso mediano es de 12,0 horas.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="docs/assets/story/es/reasons-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="docs/assets/story/es/reasons-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/story/es/reasons-wide-dark.svg">
  <img src="docs/assets/story/es/reasons-wide-light.svg" width="100%" alt="Barras con el motivo de los envíos que no cumplieron: entregado tarde, 55,8 %; no entregado, 25,0 %; a tiempo pero incompleto, 18,1 %; sin fecha prometida, 1,1 %. Una línea marca la mitad.">
</picture>

<sub>Base: 49 432 envíos cerrados, de los que 14 328 no cumplieron.</sub>

- **Ejemplo de recomendación.** Atender primero la puntualidad: los tardíos son el 55,8 % de los incumplimientos; los que llegan a tiempo pero incompletos, el 18,1 %.
- **Límite.** Muestra en qué fallan los envíos, no por qué se retrasan.

Si el fallo principal es el retraso, lo siguiente es saber si ocurre todo el año o en momentos concretos.

### 2. El servicio cae en los mismos cuatro meses cada año

*Pregunta de Operaciones: ¿cuándo baja el servicio?*

En abril, mayo, octubre y noviembre cumple el 67,3 % de los envíos, frente al 72,7 % del resto: 5,4 puntos menos. Diciembre, el mes con más envíos, no muestra esa caída.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="docs/assets/story/es/service-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="docs/assets/story/es/service-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/story/es/service-wide-dark.svg">
  <img src="docs/assets/story/es/service-wide-light.svg" width="100%" alt="Línea mensual de cumplimiento, de dic 2024 a oct 2026. Abril, mayo, octubre y noviembre quedan sombreados: 67,3 %, frente a 72,7 % del resto. El eje empieza en 60 %.">
</picture>

<sub>Base: 48 929 envíos cerrados, recogidos de diciembre de 2024 a octubre de 2026. Se excluye noviembre de 2026, incompleto.</sub>

- **Ejemplo de recomendación.** Preparar esos cuatro meses con antelación: más holgura en las fechas prometidas y seguimiento diario.
- **Límite.** Son casi dos años, y noviembre solo se ve completo una vez. Coincide con esos meses, pero no demuestra la causa.

Una salida posible sería contratar transportistas más caros. Antes hay que ver si cumplen mejor.

### 3. Pagar más al transportista no viene con mejor servicio

*Pregunta de Finanzas: ¿las tarifas más altas vienen con mejor servicio?*

Los 9 transportistas más caros cuestan un 39 % más por kilómetro que los 9 más baratos, y cumplen prácticamente igual.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="docs/assets/story/es/tariffs-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="docs/assets/story/es/tariffs-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/story/es/tariffs-wide-dark.svg">
  <img src="docs/assets/story/es/tariffs-wide-light.svg" width="100%" alt="Dos grupos de barras por tarifa, de la baja a la alta. Costo por km de ruta en COP: 9 más baratos, 3 035; 12 intermedios, 3 625; 9 más caros, 4 213. Envíos completos y a tiempo: 9 más baratos, 71,2 %; 12 intermedios, 70,9 %; 9 más caros, 70,7 %.">
</picture>

<sub>Base: 30 transportistas externos, 24 588 envíos cerrados para el cumplimiento y 22 311 con liquidación para el costo. El costo por km usa los kilómetros de la ruta; no es un indicador del catálogo.</sub>

- **Ejemplo de recomendación.** Revisar las tarifas altas al renovar contratos y ligar una parte del pago a la puntualidad.
- **Límite.** Compara grupos de rutas de longitud parecida, no los mismos envíos. La diferencia de cumplimiento, 0,6 puntos, cabe en el azar.

La tarifa no es lo único que puede confundir al mirar el costo: también importa en qué mes se anota.

### 4. El salto del costo en enero es del calendario, no de la operación

*Pregunta de Finanzas: ¿subió de verdad el costo por envío en enero?*

En enero se liquidan muchos envíos de diciembre, el mes de más volumen, y se recogen menos. Si cada costo se asigna al mes de su envío, el salto desaparece.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="docs/assets/story/es/costs-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="docs/assets/story/es/costs-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/story/es/costs-wide-dark.svg">
  <img src="docs/assets/story/es/costs-wide-light.svg" width="100%" alt="Dos líneas del costo por envío, de ene 2025 a sep 2026. Con la fecha de cada costo, enero de 2025 está un 22,2 % sobre la mediana y enero de 2026, un 25,1 %. Por mes de recogida, +0,4 % y −2,1 %.">
</picture>

<sub>Base: 42 214 envíos, de enero de 2025 a septiembre de 2026. Costo medio: 2,11 millones de COP por envío. No cuentan 1 606 envíos sin ningún movimiento económico.</sub>

- **Ejemplo de recomendación.** No recortar gastos por el dato de enero. Mirar el costo por mes de recogida para decidir.
- **Límite.** Pesos colombianos sintéticos. El costo no incluye el recargo de combustible de los transportistas ni el mantenimiento o la depreciación de la flota.

## Qué falta para decidir

Los hallazgos dicen dónde mirar. Antes de actuar, cada decisión necesita un dato más:

| Decisión | Qué falta |
|---|---|
| Qué retrasos atacar primero | La causa de cada retraso: cruzar los envíos tardíos con las incidencias y los eventos |
| Cómo preparar los cuatro meses bajos | Otro año completo y la capacidad disponible en cada mes |
| Qué tarifas renegociar | Comparar transportistas en la misma ruta y con el mismo tipo de carga |
| Si el costo está subiendo | Sumar el recargo de combustible, el mantenimiento y la depreciación |

## De la pregunta a la respuesta

1. **Pregunta.** Lo que Operaciones y Finanzas necesitan saber: [contexto de negocio](docs/01_business_context.md#4-preguntas-que-debe-responder-la-plataforma).
2. **Fuentes.** Un sistema de transporte (TMS), un ERP, un CRM y APIs, todos [simulados con una semilla fija](src/nexora/generators) y con errores puestos a propósito.
3. **Ingesta.** Solo carga lo nuevo; repetirla no duplica filas: [conectores](src/nexora/ingestion).
4. **Modelo.** Una fila por envío y una definición por indicador: [`fact_shipments`](dbt/models/core/facts/fact_shipments.sql) y [catálogo de KPIs](docs/02_kpi_catalog.md).
5. **Calidad.** Las filas inválidas se apartan con su motivo y 17 reglas miden el resto. En el ensayo del 2026-12-28, 4 no llegaron a su umbral y otra no tuvo dato: [reglas](docs/06_quality_rules.md) y [medidas](benchmarks/results/actions_rehearsal.md).
6. **Análisis.** Las consultas son de solo lectura, y 16 condiciones protegen los titulares: [`story.py`](scripts/rehearsal/story.py). Por ejemplo, el mejor de los cuatro meses bajos tiene que quedar por debajo del peor de los demás. Si una condición falla, el ensayo falla y la página no se actualiza.
7. **Recomendación.** Un ejemplo por hallazgo, con su límite y lo que falta para decidir.

**De dónde salen las cifras.** Del [ensayo del 2026-12-29](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52577739408), que levanta la plataforma desde cero en una máquina temporal. No es un servicio en marcha. Las cifras de esta página son fijas y llevan esa fecha: [detalle y consultas](benchmarks/results/data_story.md). Las tablas de cada gráfico y la prueba técnica están en la **[página de resultados](https://jusrojasrod.github.io/logistics-data-platform/)**.

## La plataforma

### Qué problema resuelve

La operación combina flota propia y transportistas externos, y la información vive dispersa en un TMS, un ERP, un CRM, archivos y APIs. Los reportes se arman a mano, cada área define sus indicadores a su manera y nadie puede decir qué tan confiable es un dato ni de dónde viene. La plataforma busca un solo número por indicador, poder seguir cada fila desde su origen y medir la calidad en lugar de suponerla.

### Arquitectura

```mermaid
flowchart LR
    subgraph Fuentes
        TMS["TMS (PostgreSQL, esquema tms)"]
        ERP["ERP (CSV)"]
        CRM["CRM (CSV)"]
        API["API TMS y APIs externas (simuladas)"]
    end
    subgraph Ingesta
        BATCH["Batch: watermark y registro por hash"]
        CLIENT["Cliente API"]
        MONGO[("MongoDB: payloads crudos")]
    end
    subgraph Warehouse["PostgreSQL"]
        RAW[("raw")]
        STG["stg"]
        QUA["quarantine"]
        CORE["core"]
        MARTS["marts: operación, comercial, gobierno y calidad"]
        META["meta"]
    end
    TMS & ERP & CRM --> BATCH
    API --> CLIENT --> MONGO --> RAW
    BATCH --> RAW & META
    AIRFLOW{{"Airflow"}} --> BATCH & CLIENT & DBT
    RAW --> STG --> CORE --> MARTS --> SUPERSET["Superset: roles y RLS"]
    META --> MARTS
    STG --> QUA
    DBT{{"dbt"}} --> STG & CORE & MARTS
    GPS["Telemetría GPS"] -.-> RP["Streaming con Redpanda"] -.-> RAW
    MARTS -.-> PBI["Power BI"]
```

Las líneas continuas funcionan hoy; las punteadas son extensiones que todavía no están en `main`. De Power BI solo hay un [anexo documental](docs/08_powerbi_mapping.md). Capas y contratos: [arquitectura](docs/04_architecture.md).

**Herramientas:** PostgreSQL 16 · MongoDB 7 · dbt-core · Apache Airflow 3.4 · Apache Superset 6 · Docker Compose · Python 3.12 · GitHub Actions.

### Qué incluye

- **Ingesta que se puede repetir.** Carga incremental, archivos registrados por su contenido y un cliente de API con reintentos y detección de cambios de esquema.
- **Modelo dimensional con historia.** Dimensiones que guardan sus versiones, hechos con grano declarado y 346 pruebas de dbt (conteo del 2026-12-29).
- **Calidad visible.** Cuarentena con regla y motivo, DQ Score y alertas, en lugar de ocultar los errores.
- **Gobierno y acceso.** Catálogo, linaje, datos personales enmascarados y cada transportista viendo solo sus envíos.
- **Operación automatizada.** Siete DAGs, respaldos con restauración de prueba e integración continua.
- **Resultados comprobables.** Cualquiera puede ver la ejecución que calculó las cifras, con su commit y sus consultas.

El detalle de cada pieza, con enlaces al código, y las mediciones están en [capacidades y mediciones](docs/10_platform_overview.md).

### Dashboards

![Dashboard «Operación» en Superset: tres líneas mensuales de OTIF, OTD e In Full, y barras de OTIF por cliente y por ruta con los 20 valores más altos](docs/assets/screenshots/operations_overview.png)

*«Operación», en Superset. Los gráficos de barras solo muestran los 20 valores más altos. [Ensayo del 2026-12-28](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52405035072), datos sintéticos.*

![Dashboard «Comercial y rentabilidad» en Superset: una nota sobre cómo leer los importes y ocho gráficos de líneas mensuales de ingreso, costos, margen, costo por envío y exactitud de factura](docs/assets/screenshots/commercial_profitability.png)

*«Comercial y rentabilidad», en Superset. Importes en pesos colombianos (COP). [Ensayo del 2026-12-29](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52435909834), datos sintéticos.*

### Indicadores

| Indicador | Estado |
|---|---|
| **OTIF**: envíos completos y a tiempo | 71,01 % el 2026-12-29 ([detalle](benchmarks/results/data_story.md)) |
| **Costo por envío**: costo registrado entre envíos recogidos | 2 114 614,04 COP el 2026-12-29 ([detalle](benchmarks/results/data_story.md)) |
| **DQ Score**: calidad del dato, de 0 a 100 | 80 el 2026-12-28 ([medidas](benchmarks/results/actions_rehearsal.md)) |
| **OTD** e **In Full**: puntualidad y entrega completa, por separado | por medir |
| **Margen bruto**: ingreso menos costo logístico | por medir |
| **Kilómetros en vacío**: distancia recorrida sin carga | por medir |

**Por medir** significa que todavía no hay una medición publicada que respalde la cifra. Fórmulas y grano: [catálogo de KPIs](docs/02_kpi_catalog.md).

## Inicio rápido

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
cp .env.example .env        # completar secretos locales y poner en AIRFLOW_UID la salida de `id -u`
mkdir -p data/archive data/backups
make up                     # postgres, mongo, airflow y API simulada
make up-bi                  # añade superset y redis
make ps
NEXORA_PG_DSN=postgresql://etl_writer@127.0.0.1:5432/nexora bash scripts/seed_db.sh demo
docker exec nexora-airflow-scheduler airflow dags test dag_ingest_batch "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_ingest_apis "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_build_marts "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_governance_quality "$(date +%F)"
make import-superset        # importa los cuatro dashboards
```

- **Secretos.** `AIRFLOW_FERNET_KEY` y `SUPERSET_SECRET_KEY` vienen vacías. Genera la primera con `openssl rand -base64 32 | tr '+/' '-_'` y la segunda con `openssl rand -base64 42`. La contraseña dentro de `NEXORA_MONGO_APP_DSN` tiene que ser la de `MONGO_APP_PASSWORD`.
- **Datos.** `scripts/seed_db.sh demo` genera los datos sintéticos, los publica en `tms` y carga en `raw` los archivos ERP y CRM. Los DAGs cargan el resto y construyen los marts; sin ellos, los dashboards salen vacíos. `make data SCALE=local` solo genera archivos.
- **DAGs.** Nacen pausados; `dags test` los ejecuta una vez sin activarlos. El [ensayo en GitHub Actions](docs/07_runbook.md#22-ensayo-en-github-actions) sigue este mismo orden, pero los activa y los lanza con `trigger`. Esta secuencia exacta no se ha probado entera en una instalación limpia.
- **Acceso.** Airflow queda en `http://localhost:8080` y Superset en `http://localhost:8088`. Ningún servicio se expone fuera de la máquina local.

La operación diaria, el reproceso y los respaldos están en el [runbook](docs/07_runbook.md).

## Decisiones técnicas

PostgreSQL como motor ([ADR-001](docs/adr/ADR-001-postgresql.md)), arquitectura por capas ([ADR-002](docs/adr/ADR-002-medallion.md)), dbt para transformar ([ADR-003](docs/adr/ADR-003-dbt.md)), Airflow 3 para orquestar ([ADR-004](docs/adr/ADR-004-airflow-3.md)) y Superset para mostrar ([ADR-005](docs/adr/ADR-005-superset.md)). Las decisiones de modelo están en [capacidades y mediciones](docs/10_platform_overview.md#decisiones-de-diseño).

## Pendiente

- Scorecard de carriers.
- Benchmark de consultas medido: el [protocolo](docs/09_performance.md) existe, sin tiempos publicados.
- Mediciones publicadas de los demás costos, margen, frescura y tasa de rechazo.
- Borrado por retención en PostgreSQL: hoy `raw` se archiva sin borrar filas.
- Despliegue en Oracle Cloud y CD. El acceso será privado.
- Extensión: streaming de telemetría GPS con Redpanda y modelo de predicción de ETA.

## Documentación

[Contexto de negocio](docs/01_business_context.md) · [Catálogo de KPIs](docs/02_kpi_catalog.md) · [Diccionario de datos](docs/03_data_dictionary.md) · [Arquitectura](docs/04_architecture.md) · [Gobierno de datos](docs/05_governance_policy.md) · [Reglas de calidad](docs/06_quality_rules.md) · [Runbook](docs/07_runbook.md) · [Mapeo a Power BI](docs/08_powerbi_mapping.md) · [Rendimiento y benchmark](docs/09_performance.md) · [Capacidades y mediciones](docs/10_platform_overview.md)

## Licencia

MIT. Ver [`LICENSE`](LICENSE).
