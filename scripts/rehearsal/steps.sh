#!/usr/bin/env bash
# Fases del ensayo de la plataforma en GitHub Actions.
#
# Uso: bash scripts/rehearsal/steps.sh <fase>
#
# Usa los mismos nombres de proyecto y de contenedor que el entorno local y borra la
# caché de construcción de Docker, así que solo se ejecuta en GitHub Actions.
set -euo pipefail

if [[ "${GITHUB_ACTIONS:-}" != "true" ]]; then
    echo "steps.sh: solo se ejecuta en GitHub Actions" >&2
    exit 2
fi

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

compose() {
    docker compose -f docker-compose.yml -f docker-compose.bi.yml \
        -f docker-compose.rehearsal.yml "$@"
}

run_dag() {
    python -m scripts.rehearsal.checks run-dag "$1"
}

phase_images() {
    # La sesión de Docker Hub se cierra también si la fase falla o se interrumpe.
    trap 'docker logout || true' EXIT
    trap 'exit 143' TERM INT
    printf '%s' "${DOCKERHUB_TOKEN:?falta DOCKERHUB_TOKEN}" |
        docker login --username "${DOCKERHUB_USERNAME:?falta DOCKERHUB_USERNAME}" --password-stdin
    compose pull --quiet postgres mongo redis
    compose build airflow-init mock-api superset
    docker builder prune -af
    docker system df
}

phase_up() {
    # Si no existen, Docker las crearía con dueño root y Airflow no podría escribir.
    mkdir -p data/archive data/backups
    compose up -d --wait --no-build
}

phase_seed() {
    # El .env apunta al nombre interno `postgres`; aquí se carga desde el anfitrión.
    export NEXORA_PG_DSN="postgresql://etl_writer@127.0.0.1:5432/nexora"
    bash scripts/seed_db.sh demo
}

phase_ingest_batch() {
    run_dag dag_ingest_batch
}

phase_ingest_apis() {
    run_dag dag_ingest_apis
}

phase_build_marts() {
    run_dag dag_build_marts
}

phase_governance() {
    run_dag dag_governance_quality
}

phase_superset() {
    bash scripts/import_superset.sh
}

phase_checks() {
    python -m scripts.rehearsal.checks verify
}

phase_capture() {
    python -m scripts.rehearsal.capture
}

phase_page() {
    python -m scripts.rehearsal.page
    python -m scripts.rehearsal.preview
}

phase="${1:-}"
case "${phase}" in
    images | up | seed | ingest_batch | ingest_apis | build_marts | governance | superset) ;;
    checks | capture | page) ;;
    *)
        echo "steps.sh: fase no válida: '${phase}'" >&2
        exit 2
        ;;
esac

# Sin `if`, `&&` ni `||`: anularían `set -e` dentro de la función.
"phase_${phase}"
