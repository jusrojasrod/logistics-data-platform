# Rendimiento y benchmark

Este documento describe el protocolo reproducible de medición; no publica tiempos, mejoras ni factores de aceleración. Todo resultado permanece «por medir» hasta que exista un artefacto con valor, fecha ISO 8601 y origen. Los volúmenes de los perfiles son entradas parametrizadas, nunca resultados medidos.

## 1. Consultas y artefactos

| Consulta | Origen | Qué exercita |
|---|---|---|
| `benchmarks/queries/otif_monthly.sql` | `marts.mart_operations` | Agregado mensual de envíos cerrados y OTIF |
| `benchmarks/queries/cost_by_customer_route.sql` | `marts.mart_commercial` | Costos y margen por mes, cliente, ruta y moneda |
| `benchmarks/queries/pipeline_governance.sql` | `marts.mart_governance` | Cobertura del catálogo, frescura y ejecuciones |
| `benchmarks/queries/shipment_event_volume.sql` | `core.fact_shipment_events` | Recuento frente al umbral de particionado |

Las cuatro consultas llevan un comentario de fórmula canónica. El runner las ejecuta desde `repo/` y guarda los planes en `benchmarks/plans/` con el patrón `<fecha>_<perfil>_<consulta>.txt`; en el modo completo añade el sufijo `_runNN.txt` por corrida. Los resultados se escriben en `benchmarks/results/`.

## 2. Perfiles como parámetros

| Perfil | Envíos | Eventos | Uso en este corte |
|---|---|---|---|
| `local` | 200 000 | 2 000 000 | Comprobación ejecutada en modo `--check` |
| `benchmark` | 2 M | 20 M | Parametrizado, sin ejecutar |

Los volúmenes se seleccionan con `--profile` y se pueden sobrescribir con `--shipments` y `--events` en `benchmarks/runner.py`. Son entradas del generador, no cifras medidas ni objetivos de rendimiento.

## 3. Protocolo de medición

Comprobación ejecutada sobre el perfil `local`:

```bash
PSQL="docker exec -i nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At"
PATH="$PWD/.venv/bin:$PATH" python benchmarks/runner.py --profile local --check --psql "$PSQL"
```

El modo `--check` usa `EXPLAIN (BUFFERS)` sin `ANALYZE`, por lo que no produce tiempos; comprueba que `pg_stat_statements` está habilitado y guarda un plan por consulta. Su salida real quedó registrada en `benchmarks/results/local_check.md`.

Modo completo, parametrizado y no ejecutado en este corte:

```bash
PATH="$PWD/.venv/bin:$PATH" python benchmarks/runner.py --profile benchmark --warmup 1 --runs 5 --psql "$PSQL"
```

La secuencia de medición es:

1. Calentamiento previo de cada consulta con `EXPLAIN (ANALYZE, BUFFERS)`, sin contar su salida en las estadísticas.
2. 5 corridas por consulta, cada una con su plan guardado y su `Execution Time` leído del plan.
3. La mediana y el p95, calculados sobre esas corridas, toman el p95 por el rango más cercano.
4. `EXPLAIN (ANALYZE, BUFFERS)` aporta el plan con lecturas de buffers junto a la ejecución; `pg_stat_statements` se consulta antes y después de las corridas mediante `queryid`, `calls` y `mean_exec_time`.
5. Solo se publica una cifra cuando el runner genera el archivo de resultados con fecha y ruta; hasta entonces la tabla de la sección 6 permanece sin valores.

## 4. Reglas de publicación

- Ningún tiempo de consulta, mejora o factor de aceleración se afirma sin artefacto con valor, fecha y origen.
- Los recuentos de filas sí se publican cuando llevan comando literal, fecha y artefacto; no se presentan como medidas de rendimiento.
- Los resultados siguen el formato canónico de cuatro columnas: métrica, valor, fecha y artefacto.
- La comprobación `local` no genera tiempos y el perfil `benchmark` no se ha ejecutado: no hay cifras de duración que migrar a esta tabla.

## 5. Umbral de particionado

El umbral canónico de `core.fact_shipment_events` es de 10 M filas (10 000 000). El recuento real del 2026-12-04 devolvió 502 535 filas, con comando, fecha ISO 8601 y artefacto en `benchmarks/results/shipment_event_volume.md`. Al no superar el umbral, la decisión es **no particionar** la tabla ni crear un ADR. Una partición por mes exigiría superar el umbral y aprobar un ADR previo; este recuento no implica tiempo de consulta ni mejora alguna.

## 6. Resultados

| Métrica | Valor | Fecha | Artefacto |
|---|---|---|---|
| Duración de `otif_monthly.sql` | por medir | — | — |
| Mediana de las 5 corridas | por medir | — | — |
| p95 de las 5 corridas | por medir | — | — |
| Perfil `benchmark` (no ejecutado) | por medir | — | — |

La comprobación `local` terminó sin tiempos publicados y el modo completo queda parametrizado para el perfil `benchmark`. El recuento y la decisión del umbral están documentados en `benchmarks/results/shipment_event_volume.md`.
