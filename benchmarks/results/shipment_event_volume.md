# Volumen de eventos de envío y umbral de particionado — 2026-12-04

## Medición

El recuento se ejecutó desde `repo/`, con `nexora-postgres` en estado `running healthy`:

```bash
PSQL="docker exec -i nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At"
$PSQL -c "select count(*) from core.fact_shipment_events"
```

- Fecha de medición: 2026-12-04T18:02:54-05:00 (ISO 8601, hora local, `date -Iseconds`).
- Salida literal: `502535` (código de salida 0).
- Consulta versionada ejecutada por `stdin`: `$PSQL < benchmarks/queries/shipment_event_volume.sql` → `10000000|502535|f` (umbral, filas, «supera el umbral» = falso).
- Grano del recuento: un evento de un envío, con clave `event_id` y fecha de negocio `event_ts`. El umbral canónico es de 10 M filas (10 000 000); solo por encima se evalúa la partición por mes, y siempre con ADR previo.

## Resultados

| Métrica | Valor | Fecha | Artefacto |
|---|---|---|---|
| Filas de `core.fact_shipment_events` | 502 535 | 2026-12-04 | `benchmarks/results/shipment_event_volume.md` (recuento del comando anterior) |
| Umbral de particionado (parámetro) | 10 000 000 | — | `benchmarks/queries/shipment_event_volume.sql` |
| ¿Supera el umbral? | no | 2026-12-04 | `benchmarks/queries/shipment_event_volume.sql` (`10000000|502535|f`) |

## Decisión

Con 502 535 filas frente al umbral de 10 M filas, la tabla no lo supera: la decisión es **no particionar** `core.fact_shipment_events`. La partición por mes queda diferida a un recuento futuro que supere 10 000 000 filas y exigiría un ADR previo; por eso se documenta **sin ADR** nuevo, sin cambiar el grano ni los contratos de la tabla. Ningún tiempo de consulta ni mejora de rendimiento se publica como medido.
