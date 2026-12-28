-- Permisos de lectura de etl_writer sobre las capas publicadas (core y marts)
-- y sobre las tablas de gobierno de meta, traspaso a etl_writer de los objetos
-- que construye dbt, rol de respaldo backup_reader y base
-- de prueba de restauración. Idempotente: se ejecuta al inicializar un volumen
-- nuevo y con `make db-grants` sobre la base existente.

GRANT USAGE ON SCHEMA core, marts, meta TO etl_writer;

GRANT SELECT ON ALL TABLES IN SCHEMA core, marts TO etl_writer;

-- meta.kpi_targets ya existe; meta.dq_rules y meta.access_matrix se crean
-- después (semillas de dbt), de ahí la comprobación con to_regclass.
DO $$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['meta.kpi_targets', 'meta.dq_rules', 'meta.access_matrix']
    LOOP
        IF to_regclass(target) IS NOT NULL THEN
            EXECUTE format('GRANT SELECT ON %s TO etl_writer', target);
        END IF;
    END LOOP;
END
$$;

-- Privilegios por defecto de nexora: si construye algo con ese rol, las tablas
-- futuras de core, marts y meta nacen legibles por etl_writer.
ALTER DEFAULT PRIVILEGES FOR ROLE nexora IN SCHEMA core  GRANT SELECT ON TABLES TO etl_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE nexora IN SCHEMA marts GRANT SELECT ON TABLES TO etl_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE nexora IN SCHEMA meta  GRANT SELECT ON TABLES TO etl_writer;

-- bi_reader no lee por defecto las tablas que etl_writer cree en core: solo
-- core.fact_shipments, que dbt le otorga de forma explícita.
ALTER DEFAULT PRIVILEGES FOR ROLE etl_writer IN SCHEMA core REVOKE SELECT ON TABLES FROM bi_reader;

-- dbt construye como etl_writer y solo el dueño puede reemplazar una tabla o
-- vista. Pasa a etl_writer las relaciones de las capas de dbt y sus tres
-- semillas que sean de otro rol. No toca raw, tms ni el resto de meta.
DO $$
DECLARE
    target record;
    transferred integer := 0;
BEGIN
    FOR target IN
        SELECT c.oid::regclass AS relation
        FROM pg_class AS c
        INNER JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'v')
            AND pg_get_userbyid(c.relowner) <> 'etl_writer'
            AND (
                n.nspname IN ('stg', 'quarantine', 'core', 'marts')
                OR (n.nspname = 'meta' AND c.relname IN ('kpi_targets', 'dq_rules', 'access_matrix'))
            )
    LOOP
        EXECUTE format('ALTER TABLE %s OWNER TO etl_writer', target.relation);
        transferred := transferred + 1;
    END LOOP;
    IF transferred > 0 THEN
        RAISE NOTICE 'traspasadas a etl_writer: % relaciones', transferred;
    END IF;
END
$$;

-- Esquema de prueba para restaurar particiones del archivo de raw. Su dueño es
-- etl_writer, que puede crear tablas solo aquí: no recibe CREATE en la base ni
-- en el resto de esquemas. ALTER corrige el dueño si el esquema ya existía.
CREATE SCHEMA IF NOT EXISTS archive_restore AUTHORIZATION etl_writer;
ALTER SCHEMA archive_restore OWNER TO etl_writer;

-- Rol de solo lectura para los respaldos con pg_dump: lee todas las tablas,
-- vistas y secuencias de todas las bases (pg_read_all_data), sin escritura,
-- sin CREATEDB y sin superusuario. La contraseña se lee de
-- BACKUP_READER_PASSWORD; si falta o está vacía, el script falla.
\getenv backup_reader_password BACKUP_READER_PASSWORD
\if :{?backup_reader_password}
\else
    \set backup_reader_password ''
\endif
SELECT :'backup_reader_password' = '' AS backup_reader_password_missing \gset
\if :backup_reader_password_missing
    DO $$ BEGIN RAISE EXCEPTION 'Falta la variable de entorno BACKUP_READER_PASSWORD'; END $$;
\endif

SELECT format('CREATE ROLE backup_reader LOGIN PASSWORD %L', :'backup_reader_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'backup_reader') \gexec

\unset backup_reader_password

GRANT pg_read_all_data TO backup_reader;

-- Base de prueba para restaurar los respaldos del warehouse. Su dueño es
-- etl_writer, que restaura con --no-owner; solo etl_writer puede conectarse.
SELECT 'CREATE DATABASE nexora_restore_check OWNER etl_writer'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'nexora_restore_check') \gexec

REVOKE CONNECT ON DATABASE nexora_restore_check FROM PUBLIC;
GRANT CONNECT ON DATABASE nexora_restore_check TO etl_writer;
