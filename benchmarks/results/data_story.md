# OTIF y costo por envío — 2026-12-29

Dos indicadores del [catálogo](../../docs/02_kpi_catalog.md) que calcula y publica el ensayo de la plataforma: `OP-01` y `FI-07`. El workflow [`platform-rehearsal.yml`](../../.github/workflows/platform-rehearsal.yml) arranca la plataforma desde cero en una máquina temporal, carga los datos, construye los marts y consulta el resultado.

**Nexora es una empresa ficticia y todos los datos son sintéticos.** Son los valores de un ensayo puntual. No describen un negocio real y no muestran ninguna mejora: no hay un valor anterior con el que compararlos.

| | |
|---|---|
| Fecha de las comprobaciones | 2026-12-29 16:41:14 UTC |
| Ejecución | [52562644799](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52562644799) |
| Commit | [`7f18e198ee0e668f9c70e56dd6bf692017c02de0`](https://github.com/jusrojasrod/logistics-data-platform/commit/7f18e198ee0e668f9c70e56dd6bf692017c02de0) |
| Datos | perfil `demo`, con semilla y fecha de corte fijas |

## Valores

| ID | Indicador | Valor | Periodo | Filas |
|---|---|---|---|---|
| `OP-01` | OTIF % | 71.01 % | recogidas del 2024-12-01 al 2026-11-09 | 49 432 envíos cerrados, de 49 600; cumplen 35 104 |
| `FI-07` | Costo por envío | 2 114 614.04 COP | enero de 2025 a septiembre de 2026 | 42 214 envíos |

Así los escribió la fase `checks` en el registro de la ejecución:

```text
story: OP-01 OTIF 71.01 % (35104 de 49432 envíos cerrados)
story: FI-07 costo por envío 2114614.04 COP (42214 envíos, 2025-01 a 2026-09)
checks: 0 problemas
```

Los dos se calculan con fracciones exactas y se redondean una sola vez, a dos decimales.

## Cómo leerlos

- **`OP-01`** cuenta los envíos entregados completos y dentro de la fecha prometida. Los que siguen abiertos no entran.
- **`FI-07`** divide el costo registrado en esos meses entre los envíos recogidos en ellos, así que **no son exactamente los mismos envíos**. El costo de los transportistas externos lleva la fecha de liquidación: enero de 2025 incluye liquidaciones de envíos recogidos antes, y falta lo de septiembre de 2026 que se liquidó después.
- **El periodo de `FI-07` es más corto** porque en los meses de los extremos el costo está incompleto.
- **No cuentan 1 606 envíos** recogidos en ese periodo y sin ningún movimiento económico.
- El costo no incluye el recargo de combustible de los transportistas ni el mantenimiento o la depreciación de la flota.
- Los demás indicadores de operación y finanzas siguen **por medir**.

## Cifras de los hallazgos

Las cifras de los cuatro hallazgos que cuenta el [README](../../README.md). Son de otro ensayo del mismo día, el que generó la página publicada.

| | |
|---|---|
| Fecha de las comprobaciones | 2026-12-29 18:05:35 UTC |
| Ejecución | [52577739408](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52577739408) |
| Commit | [`6062a7cdac9bde34ea8103e9af7ad57e9c6a2bb3`](https://github.com/jusrojasrod/logistics-data-platform/commit/6062a7cdac9bde34ea8103e9af7ad57e9c6a2bb3) |

| Hallazgo | Cifras |
|---|---|
| Motivos | 14 328 incumplimientos (28.99 %): tarde 7 994 (55.8 %), no entregados 3 587 (25.0 %), a tiempo pero incompletos 2 593 (18.1 %), sin fecha prometida 154 (1.1 %). Retraso mediano, 12.0 horas |
| Meses | Abril, mayo, octubre y noviembre 67.3 %; resto 72.7 %; 5.4 puntos menos. 48 929 envíos cerrados |
| Tarifas | COP por km: 3 035, 3 625 y 4 213 (39 % más). Cumplen 71.2, 70.9 y 70.7 % (0.6 puntos menos). 24 588 envíos cerrados y 22 311 con liquidación |
| Enero | Cada serie frente a su propia mediana. Con la fecha de cada costo, mediana de 2 102 760 COP: 22.2 % en 2025 y 25.1 % en 2026. Por mes de recogida, mediana de 2 108 767 COP: 0.4 % y −2.1 % |

Las diferencias se calculan antes de redondear. Las consultas están en [`story.py`](../../scripts/rehearsal/story.py).

La [página publicada](https://jusrojasrod.github.io/logistics-data-platform/) muestra estas cifras, salvo cinco que se calculan con sus tablas: 28.99 %, 22.2 %, 25.1 %, 0.4 % y −2.1 %. Las dos medianas también salen de esas tablas. `OP-01` y `FI-07` dieron lo mismo en las dos ejecuciones.

## Consultas

Las ejecuta [`story.py`](../../scripts/rehearsal/story.py) sobre la base `nexora`, con el rol `dq_runner` y en solo lectura.

`OP-01`: `otif` entre `closed`.

```sql
select
    min(pickup_date) as first_day,
    max(pickup_date) as last_day,
    count(*) as shipments,
    count(*) filter (where closed_flag) as closed,
    count(*) filter (where otif_flag) as otif
from core.fact_shipments
```

`FI-07`: suma de `amount` entre suma de `shipments`, de los 21 meses. Es la parte de la consulta `cost_months` que da el valor.

```sql
select month, sum(shipment_count)::bigint as shipments,
    sum(carrier_cost_amount + own_fleet_cost_amount) as amount
from marts.mart_commercial
where currency_code = 'COP'
    and month between '2025-01-01' and '2026-09-01'
group by 1
```

La misma fase comprueba, mes a mes, que el servicio de `core` coincide con `marts.mart_operations` y que el costo de `core` coincide con `marts.mart_commercial`. Si no coinciden, el ensayo falla.

Cómo se lanza y se lee un ensayo: [runbook, §2.2](../../docs/07_runbook.md#22-ensayo-en-github-actions).
