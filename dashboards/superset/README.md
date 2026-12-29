# Dashboards de Superset

Los YAML de esta carpeta son la fuente de verdad versionada de los dashboards, los roles y la seguridad a nivel de fila (RLS). La instancia de Superset se reconstruye importándolos; los cambios hechos en la interfaz solo cuentan cuando se exportan y vuelven a esta carpeta como YAML.

## Estructura

| Ruta | Contenido |
|---|---|
| `databases/` | Conexión de solo lectura a la base `nexora` con el rol `bi_reader`; la contraseña va enmascarada |
| `datasets/` | Cinco datasets con sus columnas y métricas |
| `charts/` | Veintiún gráficos, agrupados por dashboard |
| `dashboards/` | Cuatro dashboards publicados, con su layout y filtros |
| `roles.yaml` | Roles gestionados, usuarios de prueba y matriz dashboard-rol |
| `rls/` | Regla RLS del rol `Carrier_Externo` y mapeo estático usuario-`carrier_key` |

## Fuentes cerradas

Cada dataset lee una sola tabla ya publicada; ninguno lee `raw`, `stg` ni `quarantine`.

| Dataset | Tabla | Uso |
|---|---|---|
| `mart_operations` | `marts.mart_operations` | OTD, In Full y OTIF del dashboard «Operación» |
| `mart_commercial` | `marts.mart_commercial` | Ingreso facturado, costos, margen y precisión de factura de «Comercial y rentabilidad», con serie por `currency_code` en las métricas monetarias |
| `mart_governance` | `marts.mart_governance` | Frescura y cobertura del catálogo, SLO, ejecuciones y drift de «Calidad y gobierno» |
| `mart_data_quality` | `marts.mart_data_quality` | DQ Score de la última medición, con su día y sus filas evaluadas, y reglas que no cumplen o no tienen dato, en «Calidad y gobierno» |
| `fact_shipments` | `core.fact_shipments` | Detalle por envío de «Mi operación»: códigos, claves, fechas y banderas, sin datos personales |

Dentro de `core`, `bi_reader` solo tiene `SELECT` sobre `core.fact_shipments`, sin escritura; dbt concede ese permiso al construir el modelo.

## Roles y matriz de acceso

Los cinco roles gestionados copian los permisos de origen de `Gamma` y solo ven los dashboards asignados en `roles.yaml` (`DASHBOARD_RBAC` activo). `Admin` conserva el acceso completo.

| Dashboard (slug) | Operaciones | Comercial | Finanzas | Gobierno | Carrier_Externo |
|---|---|---|---|---|---|
| `operations-overview` | sí | sí | sí | sí | no |
| `commercial-profitability` | no | sí | sí | sí | no |
| `data-quality` | sí | sí | sí | sí | no |
| `my-operations` | no | no | no | no | sí |

Son 12 asociaciones dashboard-rol. La matriz solo se cambia editando `roles.yaml` y volviendo a importar.

## RLS

`rls/carrier_external.yaml` define una única regla `Regular` sobre el dataset `fact_shipments`, asociada al rol `Carrier_Externo` y con `group_key: carrier_key`. La cláusula es una plantilla Jinja que resuelve el usuario en sesión con `current_username()` contra el mapeo estático versionado del mismo archivo; un usuario sin mapeo obtiene una cadena vacía y, por tanto, cero filas.

Superset solo procesa esa plantilla con la flag `ENABLE_TEMPLATE_PROCESSING` activa en `FEATURE_FLAGS` de `infra/superset/superset_config.py`. La imagen copia ese archivo al construirse, así que tras cambiarlo hay que reconstruirla antes de levantar el perfil BI:

```bash
docker compose -f docker-compose.yml -f docker-compose.bi.yml build superset
make up-bi
```

Sin la flag, la cláusula no se renderiza y cada carrier vería cero filas propias.

El dataset `fact_shipments` fija `cache_timeout: -1` (`CACHE_DISABLED_TIMEOUT` en Superset 6.0.0) para desactivar la caché de datos. La clave de caché de Superset no distingue la RLS renderizada por usuario: usa la plantilla sin resolver, así que una caché activa devolvería a un carrier las filas cacheadas por otro. Con `-1` cada petición va al warehouse y no se escribe caché.

El dataset `mart_data_quality` también fija `cache_timeout: -1`, por otro motivo: la medición llega después de construir los marts, y una caché de una hora mostraría la anterior.

## Usuarios de prueba

`roles.yaml` declara seis usuarios locales para comprobar la matriz y la RLS:

| Usuario | Rol |
|---|---|
| `bi_operations` | Operaciones |
| `bi_commercial` | Comercial |
| `bi_finance` | Finanzas |
| `bi_governance` | Gobierno |
| `bi_carrier_alpha` | Carrier_Externo |
| `bi_carrier_beta` | Carrier_Externo |

Comparten la contraseña de la variable `SUPERSET_BI_TEST_PASSWORD`, que se define en `.env` (`.env.example` solo trae un marcador). El valor nunca se escribe en los YAML; si la variable falta, la importación sale con error y no crea usuarios.

## Flujo: importar → revisar → exportar

1. Importar los YAML en la instancia local con el perfil BI levantado:

   ```bash
   make up-bi
   make import-superset
   ```

   `scripts/import_superset.sh` empaqueta `databases/`, `datasets/`, `charts/` y `dashboards/` en un bundle temporal y lo importa en dos pasadas. La primera, con `superset import-dashboards`, crea los objetos que faltan; como ese comando no sobrescribe los existentes, la segunda vuelve a importar datasets, charts y dashboards por `uuid` con sobrescritura, para que el contenido de los YAML llegue a los objetos ya creados. Después fija la URI de la base `nexora`, aplica roles, usuarios, matriz y RLS con `scripts/superset_access.py` y verifica por `uuid` y por recuentos.
2. Revisar o editar el dashboard en la interfaz: datasets sobre `marts` o `core.fact_shipments`, métricas con el mismo nombre que el catálogo de KPIs.
3. Exportar con `make export-superset`. Deja el bundle en `dashboards/superset/dashboards.zip`.
4. Descomprimir el bundle y copiar sus YAML a la carpeta que corresponda (`databases/`, `datasets/`, `charts/`, `dashboards/`), con la contraseña enmascarada.
5. Revisar el diff de los YAML antes de versionar: nombres, descripciones, consultas y ausencia de credenciales.

La importación es idempotente: ejecutar `make import-superset` dos veces seguidas deja los mismos recuentos (5 datasets, 21 charts, 4 dashboards publicados, 12 asociaciones dashboard-rol y 1 regla RLS) y el árbol de git sin cambios.

Para comprobar accesos sin reimportar:

```bash
bash scripts/import_superset.sh --access-check
```

Revisa roles, usuarios, matriz y RLS, evalúa la cláusula ya renderizada para cada usuario carrier (filas propias mayores que cero y ninguna fila de otro carrier), consulta la API HTTP de Superset (`/api/v1/security/login` y `/api/v1/chart/data`) en los dos órdenes de usuarios para comprobar que cada carrier recibe solo su `carrier_key`, comprueba que `bi_carrier_alpha` recibe un 403 al pedir `mart_data_quality` y `bi_governance` no, y confirma que las columnas de los datasets existen.

## Exposición local

Superset solo escucha en `127.0.0.1:8088` (puerto `SUPERSET_PORT`). Este corte no publica la instancia: no hay túnel, hostname público ni control de acceso externo.

## Bundle y credenciales

- El zip exportado (`dashboards/superset/*.zip`) es un artefacto local: lo ignora git y no se versiona.
- La contraseña de `bi_reader` no se guarda en los YAML. Se fija al importar con la variable de entorno `BI_READER_PASSWORD`; si no está definida, se usa la contraseña de desarrollo del rol, la misma de `infra/postgres/init/02_roles.sql`.

  ```bash
  BI_READER_PASSWORD=<contraseña> make import-superset
  ```

- `SUPERSET_BI_TEST_PASSWORD` y `BI_READER_PASSWORD` se leen del entorno o de `.env`; ninguna se imprime en la salida.

## Reglas

- Un dataset solo lee `marts` o `core.fact_shipments`; nunca `raw`, `stg` ni `quarantine`.
- Ninguna métrica se define dos veces.
- Los filtros de fila por rol se declaran en `rls/`; ningún dashboard los configura desde la interfaz.
- Los colores y el formato se ajustan una vez, en el tema, no por gráfico.
