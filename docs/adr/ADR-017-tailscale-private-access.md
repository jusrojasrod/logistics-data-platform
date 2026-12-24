# ADR-017 — Acceso privado por Tailscale

**Estado:** aceptada · **Fecha:** 2026-12-22

## Contexto

Superset y Airflow corren en la VM de producción (ADR-008) y deben abrirse por HTTPS y tras autenticación, sin puertos públicos. No hay dominio propio y las herramientas deben ser gratuitas. El acceso es solo privado: no hay acceso público a las interfaces.

## Decisión

Usar Tailscale, en su plan gratuito, como única vía de acceso a las interfaces web.

- La VM entra en la tailnet con un inicio de sesión interactivo. No se usan auth keys: no se versionan, no se escriben en disco y no pasan por la línea de comandos.
- `tailscale serve` publica por HTTPS, con el certificado de la tailnet (MagicDNS y HTTPS activados en la consola), Superset en el puerto 443 y Airflow en el 8443, ambos hacia `127.0.0.1`.
- `ufw` deniega toda la entrada salvo 22/tcp y la interfaz `tailscale0`; los contenedores publican sus puertos solo en `127.0.0.1`.
- Superset y Airflow mantienen su propia autenticación: estar en la tailnet no basta para entrar.

## Alternativas consideradas

| Alternativa | Motivo de descarte |
|---|---|
| Cloudflare Tunnel + Access | Requiere un dominio propio gestionado en Cloudflare |
| Tailscale Funnel | Expone el servicio a internet; el acceso debe ser solo privado |
| Proxy inverso con certificado público y puertos abiertos | Requiere dominio y abre puertos a internet |
| Reenvío de puertos por SSH | Sin HTTPS en el navegador ni control por dispositivo; cada sesión depende de una conexión SSH abierta |

## Consecuencias

- Solo los dispositivos autorizados de la tailnet llegan a las interfaces. El único puerto público es 22/tcp, limitado por la Security List.
- Dependencia del servicio de coordinación de Tailscale: si falla, la operación sigue por SSH.
- Los certificados HTTPS quedan en los registros públicos de Certificate Transparency con el nombre de la máquina. Por eso el nombre es genérico, y ni el nombre en la tailnet ni sus direcciones se versionan.
- La llave del nodo caduca y hay que renovarla con un nuevo inicio de sesión interactivo, según el runbook.
- La política de acceso de la tailnet se gestiona en la consola de Tailscale, fuera del repositorio.
