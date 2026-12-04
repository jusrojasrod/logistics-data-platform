# Comprobación del perfil local — 2026-12-04

Comando ejecutado desde `repo/`:

```bash
PSQL="docker exec -i nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At"; PATH="$PWD/.venv/bin:$PATH" python benchmarks/runner.py --profile local --check --psql "$PSQL"
```

- Perfil: `local`; sus volúmenes se usan como entradas del protocolo, no como resultados.
- Fecha: 2026-12-04.
- Modo: `--check`, con `EXPLAIN (BUFFERS)` sin `ANALYZE`.
- Extensión `pg_stat_statements`: habilitada; salida literal del runner: `pg_stat_statements disponible: 111 filas`.
- Planes generados: `benchmarks/plans/2026-12-04_local_cost_by_customer_route.txt`, `benchmarks/plans/2026-12-04_local_otif_monthly.txt`, `benchmarks/plans/2026-12-04_local_pipeline_governance.txt` y `benchmarks/plans/2026-12-04_local_shipment_event_volume.txt`.
- Cierre del runner: `EXPLAIN (BUFFERS) sin ANALYZE: sin tiempos publicados`; `consultas procesadas: 4`; código de salida 0.

Nota: la primera ejecución terminó con un error de alias en `cost_by_customer_route.sql`; corregida la expresión, la ejecución literal terminó con código 0.

## Resultados

| Métrica | Valor | Fecha | Artefacto |
|---|---|---|---|
| Duración de consulta | por medir | — | — |
| Mediana de las corridas | por medir | — | — |
| p95 de las corridas | por medir | — | — |
| Perfil `benchmark` (no ejecutado) | por medir | — | — |

El modo completo con `EXPLAIN (ANALYZE, BUFFERS)`, calentamiento, mediana y p95 queda parametrizado para el perfil `benchmark` y no se ejecutó en esta comprobación. Ningún tiempo ni volumen se publica como resultado medido.
