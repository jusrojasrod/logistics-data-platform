#!/usr/bin/env bash
# Importa en Superset los dashboards versionados en YAML.
#
# Empaqueta dashboards/superset/{databases,datasets,charts,dashboards} en un
# bundle de exportación v1 (metadata.yaml en la raíz), lo copia al contenedor,
# lo importa con `superset import-dashboards` y fija la URI de la base `nexora`,
# porque el YAML versionado lleva la contraseña enmascarada.
#
# `superset import-dashboards` no sobrescribe los objetos que ya existen: su
# importador llama a `import_chart` con `overwrite=False`. Por eso, con el
# mismo bundle, se vuelven a importar datasets, charts y dashboards con los
# comandos de importación v1 de cada tipo y `overwrite=True` (con
# `metadata.yaml` reescrito en memoria al tipo correspondiente), para que el
# valor de los YAML llegue a los objetos existentes. Después se aplican roles, usuarios, matriz y RLS con
# `superset_access.py`.
#
# Al terminar, comprueba en Superset por uuid que existen la base, los cuatro
# datasets, los 20 charts y los cuatro dashboards de los YAML, imprime su
# tipo y nombre, y cuenta datasets, charts, dashboards publicados, roles,
# asociaciones dashboard-rol y RLS. Un uuid ausente o un recuento distinto
# del esperado sale con código 1.
#
# Uso:
#   bash scripts/import_superset.sh                    # empaqueta, importa y aplica accesos
#   bash scripts/import_superset.sh --access-check     # solo verifica accesos y UUID, sin escribir
#   bash scripts/import_superset.sh --bundle-only dashboards/superset/otif.zip
#                                                      # solo genera el zip
#
# `--bundle-only` solo admite rutas relativas bajo dashboards/superset/ con
# extensión .zip: ahí el zip está en .gitignore y no se puede versionar, y el
# bundle lleva la contraseña de la conexión.
#
# Variables opcionales: SUPERSET_CONTAINER, SUPERSET_ADMIN_USER,
# BI_READER_PASSWORD y SUPERSET_BI_TEST_PASSWORD (si faltan, se leen de .env)
# y PYTHON.
set -euo pipefail

cd "$(dirname "$0")/.."

# Sin BI_READER_PASSWORD en el entorno, se toma de .env (sin ejecutarlo); si
# tampoco está ahí, se usa el valor por defecto de desarrollo.
if [[ -z "${BI_READER_PASSWORD:-}" && -f .env ]]; then
    BI_READER_PASSWORD="$(sed -n 's/^BI_READER_PASSWORD=//p' .env | tail -n 1)"
fi
if [[ -z "${SUPERSET_BI_TEST_PASSWORD:-}" && -f .env ]]; then
    SUPERSET_BI_TEST_PASSWORD="$(sed -n 's/^SUPERSET_BI_TEST_PASSWORD=//p' .env | tail -n 1)"
fi

SRC_DIR="dashboards/superset"
CONTAINER="${SUPERSET_CONTAINER:-nexora-superset}"
REMOTE_ZIP="/tmp/nexora_dashboards_import.zip"
SUPERSET_ACCESS_DIR="/tmp/nexora_superset_access"
PYTHON="${PYTHON:-python3}"
SUPERSET_USER="${SUPERSET_ADMIN_USER:-admin}"
DATABASE_NAME="nexora"

BUNDLE_ONLY=""
BUNDLE_ONLY_ARG=""
ACCESS_CHECK=""
if [[ "${1:-}" == "--access-check" ]]; then
    ACCESS_CHECK="1"
elif [[ "${1:-}" == "--bundle-only" ]]; then
    BUNDLE_ONLY_ARG="${2:?Falta la ruta del zip: --bundle-only dashboards/superset/<archivo>.zip}"
    # El zip lleva la contraseña en claro y solo git lo ignora dentro de
    # dashboards/superset/: un destino fuera de ahí podría versionarse.
    if [[ "${BUNDLE_ONLY_ARG}" == /* ]]; then
        echo "Error: --bundle-only exige una ruta relativa bajo ${SRC_DIR}/ (recibido: ${BUNDLE_ONLY_ARG})" >&2
        exit 2
    fi
    if [[ "${BUNDLE_ONLY_ARG}" != *.zip ]]; then
        echo "Error: --bundle-only exige un archivo .zip (recibido: ${BUNDLE_ONLY_ARG})" >&2
        exit 2
    fi
    if [[ -d "${BUNDLE_ONLY_ARG}" ]]; then
        echo "Error: --bundle-only espera un archivo, no un directorio (recibido: ${BUNDLE_ONLY_ARG})" >&2
        exit 2
    fi
    # realpath -m normaliza `..` y resuelve symlinks existentes: el destino
    # final debe quedar dentro de la carpeta y no puede escapar por un enlace.
    BUNDLE_ONLY="$(realpath -m -- "${BUNDLE_ONLY_ARG}")"
    SRC_DIR_REAL="$(realpath -m -- "${SRC_DIR}")"
    case "${BUNDLE_ONLY}" in
        "${SRC_DIR_REAL}/"*) ;;
        *)
            echo "Error: --bundle-only solo admite destinos bajo ${SRC_DIR}/ (recibido: ${BUNDLE_ONLY_ARG})" >&2
            exit 2
            ;;
    esac
fi

WORK_DIR="$(mktemp -d)"
REMOTE_COPIED=""
ACCESS_COPIED=""
# El zip lleva la contraseña: se borra en local y en el contenedor aunque falle
# cualquier paso posterior.
cleanup() {
    rm -rf "${WORK_DIR}"
    if [[ -n "${REMOTE_COPIED}" ]]; then
        # Con -u 0: `docker cp` conserva el uid del anfitrión y, por el sticky bit
        # de /tmp, el usuario `superset` no puede borrar un archivo de otro uid.
        docker exec -u 0 "${CONTAINER}" rm -f "${REMOTE_ZIP}" > /dev/null 2>&1 || true
    fi
    if [[ -n "${ACCESS_COPIED}" ]]; then
        docker exec "${CONTAINER}" rm -rf "${SUPERSET_ACCESS_DIR}" > /dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

yaml_uuid() {
    local value
    value="$(sed -n 's/^uuid: *//p' "$1")"
    if [[ -z "${value}" ]]; then
        echo "Error: sin uuid en $1" >&2
        exit 1
    fi
    echo "${value}"
}

collect_uuids() {
    local -n target="$1"
    shift
    local file
    for file in "$@"; do
        target+=("$(yaml_uuid "${file}")")
    done
}

copy_access_files() {
    ACCESS_COPIED="1"
    docker exec "${CONTAINER}" rm -rf "${SUPERSET_ACCESS_DIR}"
    docker exec "${CONTAINER}" mkdir -p "${SUPERSET_ACCESS_DIR}/rls"
    docker cp "${SRC_DIR}/roles.yaml" \
        "${CONTAINER}:${SUPERSET_ACCESS_DIR}/roles.yaml"
    docker cp "${SRC_DIR}/rls/." \
        "${CONTAINER}:${SUPERSET_ACCESS_DIR}/rls/"
    docker cp "scripts/superset_access.py" \
        "${CONTAINER}:${SUPERSET_ACCESS_DIR}/superset_access.py"
}

run_access() {
    local mode="$1"
    local env_args=()
    if [[ "${mode}" == "apply" ]]; then
        if [[ -z "${SUPERSET_BI_TEST_PASSWORD:-}" ]]; then
            echo "Error: define SUPERSET_BI_TEST_PASSWORD para aplicar accesos" >&2
            exit 1
        fi
        # Solo el nombre: el valor viaja por el entorno y no queda en argv.
        export SUPERSET_BI_TEST_PASSWORD
        env_args=(-e SUPERSET_BI_TEST_PASSWORD)
    fi
    docker exec -i "${env_args[@]}" "${CONTAINER}" \
        /app/.venv/bin/python "${SUPERSET_ACCESS_DIR}/superset_access.py" \
        "--${mode}" \
        --roles "${SUPERSET_ACCESS_DIR}/roles.yaml" \
        --rls "${SUPERSET_ACCESS_DIR}/rls"
}

verify_uuids() {
    local database_uuid
    database_uuid="$(yaml_uuid "${SRC_DIR}/databases/nexora_postgres.yaml")"
    local dataset_uuids=()
    local chart_uuids=()
    local dashboard_uuids=()
    collect_uuids dataset_uuids "${SRC_DIR}"/datasets/*.yaml
    collect_uuids chart_uuids "${SRC_DIR}"/charts/*.yaml
    collect_uuids dashboard_uuids "${SRC_DIR}"/dashboards/*.yaml
    if [[ ${#dataset_uuids[@]} -ne 4 ||
        ${#chart_uuids[@]} -ne 20 ||
        ${#dashboard_uuids[@]} -ne 4 ]]; then
        echo "Error: se esperaban 4 datasets, 20 charts y 4 dashboards" >&2
        exit 1
    fi
    local args=(--database "${database_uuid}")
    local value
    for value in "${dataset_uuids[@]}"; do
        args+=(--dataset "${value}")
    done
    for value in "${chart_uuids[@]}"; do
        args+=(--chart "${value}")
    done
    for value in "${dashboard_uuids[@]}"; do
        args+=(--dashboard "${value}")
    done
    docker exec -i "${CONTAINER}" /app/.venv/bin/python - "${args[@]}" <<'PY'
import argparse
import sys
import uuid

from superset.app import create_app

parser = argparse.ArgumentParser()
parser.add_argument("--database", required=True)
parser.add_argument("--dataset", action="append", default=[])
parser.add_argument("--chart", action="append", default=[])
parser.add_argument("--dashboard", action="append", default=[])
args = parser.parse_args()

app = create_app()
with app.app_context():
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    groups = [
        ("base", Database, [args.database]),
        ("dataset", SqlaTable, args.dataset),
        ("chart", Slice, args.chart),
        ("dashboard", Dashboard, args.dashboard),
    ]
    names = {
        "base": lambda obj: obj.database_name,
        "dataset": lambda obj: f"{obj.schema}.{obj.table_name}",
        "chart": lambda obj: obj.slice_name,
        "dashboard": lambda obj: obj.dashboard_title,
    }
    missing = 0
    for kind, model, values in groups:
        for value in values:
            obj = (
                db.session.query(model)
                .filter_by(uuid=uuid.UUID(value))
                .one_or_none()
            )
            if obj is None:
                print(f"Error: no existe {kind} con uuid {value}", file=sys.stderr)
                missing += 1
            else:
                print(f"Verificado {kind}: {names[kind](obj)}")

    # Recuentos globales: una segunda importación debe dejar los mismos.
    from sqlalchemy import text

    expected_counts = [
        ("datasets en marts/core", "select count(*) from tables where schema in ('marts', 'core')", 4),
        ("charts", "select count(*) from slices", 20),
        ("dashboards publicados", "select count(*) from dashboards where published", 4),
        (
            "roles gestionados",
            "select count(*) from ab_role where name in "
            "('Operaciones', 'Comercial', 'Finanzas', 'Gobierno', 'Carrier_Externo')",
            5,
        ),
        ("asociaciones dashboard-rol", "select count(*) from dashboard_roles", 12),
        ("reglas RLS", "select count(*) from row_level_security_filters", 1),
        ("asociaciones RLS-rol", "select count(*) from rls_filter_roles", 1),
    ]
    summary = []
    for label, sql, expected in expected_counts:
        actual = db.session.execute(text(sql)).scalar()
        summary.append(f"{label}={actual}")
        if actual != expected:
            print(f"Error: {label} = {actual}, se esperaba {expected}", file=sys.stderr)
            missing += 1
    print("Resumen: " + ", ".join(summary))
    sys.exit(1 if missing else 0)
PY
}

if [[ -n "${ACCESS_CHECK}" ]]; then
    copy_access_files
    run_access check
    verify_uuids
    echo "Accesos y UUID verificados sin reimportar"
    exit 0
fi

# Directorio raíz del bundle: Superset descarta el primer nivel de cada ruta.
BUNDLE_ROOT="${WORK_DIR}/nexora_dashboards"
mkdir -p "${BUNDLE_ROOT}"

for folder in databases datasets charts dashboards; do
    if ! compgen -G "${SRC_DIR}/${folder}/*.yaml" > /dev/null; then
        echo "Error: no hay YAML en ${SRC_DIR}/${folder}" >&2
        exit 1
    fi
    mkdir -p "${BUNDLE_ROOT}/${folder}"
    cp "${SRC_DIR}/${folder}"/*.yaml "${BUNDLE_ROOT}/${folder}/"
done

# Con la URI enmascarada, Superset exige `password` al crear la base; se añade
# solo a la copia temporal del bundle, nunca al YAML versionado.
BI_READER_PASSWORD="${BI_READER_PASSWORD:-bi_reader_dev}" "${PYTHON}" -c \
    'import json, os, sys; open(sys.argv[1], "a").write("password: " + json.dumps(os.environ["BI_READER_PASSWORD"]) + "\n")' \
    "${BUNDLE_ROOT}/databases/nexora_postgres.yaml"

cat > "${BUNDLE_ROOT}/metadata.yaml" <<EOF
version: 1.0.0
type: Dashboard
timestamp: '$(date -u +%Y-%m-%dT%H:%M:%S+00:00)'
EOF

BUNDLE_ZIP="${WORK_DIR}/nexora_dashboards.zip"
"${PYTHON}" -m zipfile -c "${BUNDLE_ZIP}" "${BUNDLE_ROOT}"

if [[ -n "${BUNDLE_ONLY}" ]]; then
    cp "${BUNDLE_ZIP}" "${BUNDLE_ONLY}"
    echo "Bundle generado en ${BUNDLE_ONLY_ARG}"
    echo "Aviso: ${BUNDLE_ONLY_ARG} contiene la contraseña de la conexión ${DATABASE_NAME}; bórralo tras usarlo y no lo versiones." >&2
    exit 0
fi

REMOTE_COPIED="1"
docker cp "${BUNDLE_ZIP}" "${CONTAINER}:${REMOTE_ZIP}"
docker exec "${CONTAINER}" superset import-dashboards \
    --path "${REMOTE_ZIP}" --username "${SUPERSET_USER}"

# Sobrescribe, por uuid y en este orden, los datasets, charts y dashboards
# existentes con los YAML del bundle; sale con 1 si falla cualquier paso.
docker exec -i "${CONTAINER}" /app/.venv/bin/python - \
    "${REMOTE_ZIP}" "${SUPERSET_USER}" <<'PY'
import sys
from zipfile import ZipFile

import yaml
from flask import g

from superset.app import create_app

app = create_app()
with app.app_context():
    import superset.commands.chart.importers.v1 as charts_v1
    import superset.commands.dashboard.importers.v1 as dashboards_v1
    import superset.commands.dataset.importers.v1 as datasets_v1
    from superset.commands.importers.v1.utils import get_contents_from_bundle
    from superset.extensions import security_manager

    path, username = sys.argv[1:3]
    g.user = security_manager.find_user(username=username)
    if g.user is None:
        print(f"Error: no existe el usuario {username}", file=sys.stderr)
        sys.exit(1)

    with ZipFile(path) as bundle:
        bundle_contents = get_contents_from_bundle(bundle)

    # Cada comando valida que `metadata.yaml` declare su propio tipo.
    steps = [
        (
            "datasets",
            "SqlaTable",
            lambda contents: datasets_v1.ImportDatasetsCommand(contents, overwrite=True),
        ),
        (
            "charts",
            "Slice",
            lambda contents: charts_v1.ImportChartsCommand(contents, overwrite=True),
        ),
        (
            "dashboards",
            "Dashboard",
            lambda contents: dashboards_v1.ImportDashboardsCommand(contents, overwrite=True),
        ),
    ]
    for folder, metadata_type, command in steps:
        contents = dict(bundle_contents)
        metadata = yaml.safe_load(contents["metadata.yaml"])
        metadata["type"] = metadata_type
        contents["metadata.yaml"] = yaml.safe_dump(metadata)
        try:
            command(contents).run()
        except Exception as exc:  # noqa: BLE001
            details = getattr(exc, "normalized_messages", lambda: "")()
            print(f"Error al sobrescribir los {folder}: {exc} {details}", file=sys.stderr)
            sys.exit(1)
        names = sorted(name for name in contents if name.startswith(f"{folder}/"))
        print(f"Sobrescritos {len(names)} {folder}: {', '.join(names)}")
PY

# Con -u 0 por el mismo motivo que en cleanup.
docker exec -u 0 "${CONTAINER}" rm -f "${REMOTE_ZIP}"
REMOTE_COPIED=""

# La URI viaja por variable de entorno para no aparecer en la salida.
BI_READER_URI="postgresql+psycopg2://bi_reader:${BI_READER_PASSWORD:-bi_reader_dev}@postgres:5432/nexora"
export BI_READER_URI
docker exec -e BI_READER_URI "${CONTAINER}" sh -c \
    'superset set-database-uri --database_name "$0" --uri "$BI_READER_URI" --skip_create' \
    "${DATABASE_NAME}"

echo "Importado desde ${SRC_DIR}; URI de la base ${DATABASE_NAME} fijada"

copy_access_files
run_access apply
verify_uuids

echo "Accesos aplicados y objetos verificados por uuid"
