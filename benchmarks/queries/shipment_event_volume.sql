-- Volumen de core.fact_shipment_events para evaluar el umbral de particionado.
-- Fórmula canónica del recuento: una fila es un evento de un envío (clave event_id),
-- con fecha de negocio event_ts. El umbral canónico de §3.2 es 10 000 000 filas:
-- solo por encima se evalúa la partición por mes, y siempre con ADR previo.
-- Este recuento no publica ningún valor medido; el resultado real con fecha ISO
-- 8601 y artefacto se registra en benchmarks/results/shipment_event_volume.md.

select
    10000000 as partition_threshold_rows,
    count(*) as event_rows,
    count(*) > 10000000 as exceeds_partition_threshold
from core.fact_shipment_events;
