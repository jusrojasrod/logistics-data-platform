# ADR-008 — Oracle Cloud Always Free para producción

**Estado:** aceptada · **Fecha:** 2026-12-22

## Contexto

La plataforma corre en local con Docker Compose. Para operarla de forma continua, con el pipeline programado a diario, los respaldos semanales y la medición de la tasa de éxito de las ejecuciones programadas, hace falta una máquina siempre encendida. Los requisitos son: sin costo recurrente, memoria para el stack completo (PostgreSQL, MongoDB, los cuatro componentes de Airflow y Superset), disco para datos y respaldos, y acceso solo privado.

## Decisión

Usar una VM Ampere A1 (arm64) del nivel Always Free de Oracle Cloud: 2 OCPU, 12 GB de memoria, 200 GB de volumen y Ubuntu 24.04.

- El stack se levanta con los mismos archivos de Compose más un override de producción (`infra/oracle/docker-compose.prod.yml`), con límites de memoria por servicio, `restart: unless-stopped` y puertos publicados solo en `127.0.0.1`.
- Las imágenes se construyen en la VM para arm64.
- El endurecimiento lo aplica `infra/oracle/bootstrap.sh`, idempotente y con un modo `--check` de solo lectura: `ufw` con la entrada denegada, `fail2ban` para `sshd`, SSH solo con llave y sin `root`, y actualizaciones de seguridad automáticas.
- En la red de Oracle, la Security List solo admite 22/tcp desde la IP del operador. Las interfaces web no tienen puertos públicos (ADR-017).

## Alternativas consideradas

| Alternativa | Motivo de descarte |
|---|---|
| Seguir solo en local | Sin operación continua ni ejecuciones programadas que medir |
| VM x86 del nivel gratuito de Oracle | Memoria muy por debajo de la que necesita el stack |
| VM de pago en otro proveedor | Costo recurrente |
| Servicios gestionados (base de datos, orquestador, BI) | Costo recurrente y un stack distinto del que se prueba en local |

## Consecuencias

- Costo cero mientras el uso quede dentro de los límites del nivel gratuito.
- Arquitectura arm64: las imágenes se construyen en la VM y se comprueba que `pg_dump` 18 funciona en arm64.
- Oracle puede reclamar las instancias gratuitas con poco uso. El uso de CPU, memoria y red se muestrea durante una ventana de 7 días (`infra/oracle/usage_sampler.sh`) y, con esos datos, se decide si hace falta carga adicional.
- La capacidad A1 no siempre está disponible en una región: se reintenta o se cambia de región.
- La memoria es justa: cada servicio tiene su límite, y si el consumo medido no cabe se revisa el dimensionado antes de recortar servicios.
- Un solo nodo, sin alta disponibilidad. Los respaldos quedan en la misma VM, con carpetas 0700 y archivos 0600; la copia fuera de la VM queda fuera de esta decisión.
- El rescate, si SSH falla, se hace desde la consola de Oracle Cloud.
