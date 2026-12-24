#!/usr/bin/env bash
# Genera el .env de producción a partir de .env.example, sin mostrar ningún
# valor secreto.
#
# Uso, desde la raíz del repo y sin sudo:
#   bash infra/oracle/init_env.sh [--force]
#
# - Destino: ${ENV_FILE:-.env}. Si ya existe, falla salvo con --force.
# - Contraseñas de rol y de servicio, AIRFLOW_JWT_SECRET y NEXORA_API_TOKEN:
#   `openssl rand -hex 24` (hexadecimal: sin "@", ":" ni "/", válido dentro de
#   una URL de conexión).
# - SUPERSET_SECRET_KEY: `openssl rand -base64 42`.
# - AIRFLOW_FERNET_KEY: base64 url-safe de 32 bytes.
# - NEXORA_MONGO_APP_DSN: lleva la misma contraseña que MONGO_APP_PASSWORD.
# - AIRFLOW_UID: salida de `id -u`. NEXORA_SCALE: demo.
# - Pide por la entrada estándar, sin eco, las contraseñas de administrador de
#   Airflow y de Superset, y las escribe entre comillas simples para que
#   Compose no interprete "$" ni "#".
# - SMTP_PASSWORD queda vacía (las alertas por correo son opcionales).
#
# La sustitución se hace solo con builtins de bash: ningún valor secreto pasa
# como argumento a un proceso externo ni se escribe en la salida. El archivo
# se crea con umask 077 y termina en modo 600.

set -euo pipefail
umask 077

die() {
    printf 'init_env: %s\n' "$1" >&2
    exit 1
}

usage() {
    printf 'Uso: bash infra/oracle/init_env.sh [--force]\n' >&2
}

force=0
for arg in "$@"; do
    case $arg in
        --force) force=1 ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            usage
            die "argumento no reconocido: $arg"
            ;;
    esac
done

script_dir=${BASH_SOURCE[0]%/*}
[[ $script_dir == "${BASH_SOURCE[0]}" ]] && script_dir=.
example="$script_dir/../../.env.example"
dest=${ENV_FILE:-.env}

[[ -f $example && -r $example ]] || die "no encuentro .env.example en $example"
if [[ -e $dest && $force -eq 0 ]]; then
    die "$dest ya existe; usa --force para reemplazarlo"
fi
command -v openssl >/dev/null || die "falta openssl"
command -v tr >/dev/null || die "falta tr"

# Valores generados, por clave. Se generan una sola vez para que la contraseña
# de MONGO_APP_PASSWORD y la del DSN coincidan.
declare -A generated=()

gen_secret() {
    # $1: clave; $2: hex | b64 | fernet. Deja el valor en REPLY.
    local value
    if [[ -z ${generated[$1]+set} ]]; then
        case $2 in
            hex) value=$(openssl rand -hex 24) ;;
            b64) value=$(openssl rand -base64 42) ;;
            fernet) value=$(openssl rand -base64 32 | tr '+/' '-_') ;;
            *) die "tipo de secreto desconocido para $1" ;;
        esac
        [[ -n $value ]] || die "no se pudo generar $1"
        generated[$1]=$value
    fi
    REPLY=${generated[$1]}
}

read_admin_password() {
    # $1: clave. Lee una línea sin eco y la deja en REPLY.
    local value=
    [[ -t 0 ]] && printf 'Contraseña para %s: ' "$1" >&2
    IFS= read -rs value || die "falta la contraseña de $1 en la entrada estándar"
    [[ -t 0 ]] && printf '\n' >&2
    [[ -n $value ]] || die "la contraseña de $1 no puede estar vacía"
    [[ $value != *"'"* ]] || die "la contraseña de $1 no puede llevar comilla simple"
    REPLY=$value
}

read_admin_password AIRFLOW_ADMIN_PASSWORD
airflow_admin=$REPLY
read_admin_password SUPERSET_ADMIN_PASSWORD
superset_admin=$REPLY

uid=$(id -u)
[[ $uid =~ ^[0-9]+$ ]] || die "id -u no devolvió un número"

# Se compone todo en memoria y se escribe al final: si algo falla antes, no
# queda un archivo a medias.
content=
while IFS= read -r line || [[ -n $line ]]; do
    if [[ $line == \#* || $line != *=* ]]; then
        content+=$line$'\n'
        continue
    fi
    key=${line%%=*}
    value=${line#*=}
    case $key in
        AIRFLOW_ADMIN_PASSWORD) line="$key='$airflow_admin'" ;;
        SUPERSET_ADMIN_PASSWORD) line="$key='$superset_admin'" ;;
        AIRFLOW_UID) line="$key=$uid" ;;
        NEXORA_SCALE) line="$key=demo" ;;
        SUPERSET_SECRET_KEY)
            gen_secret "$key" b64
            line="$key=$REPLY"
            ;;
        AIRFLOW_FERNET_KEY)
            gen_secret "$key" fernet
            line="$key=$REPLY"
            ;;
        AIRFLOW_JWT_SECRET | NEXORA_API_TOKEN)
            gen_secret "$key" hex
            line="$key=$REPLY"
            ;;
        NEXORA_MONGO_APP_DSN)
            gen_secret MONGO_APP_PASSWORD hex
            line=${line/change-me/$REPLY}
            ;;
        *_PASSWORD)
            # Con valor de ejemplo se genera; vacía (SMTP_PASSWORD) se queda vacía.
            if [[ -n $value ]]; then
                gen_secret "$key" hex
                line="$key=$REPLY"
            fi
            ;;
    esac
    content+=$line$'\n'
done <"$example"

if [[ -e $dest ]]; then
    # --force: el archivo existente no hereda la umask; se cierra antes de escribir.
    chmod 600 "$dest"
fi
exec 3>"$dest"
printf '%s' "$content" >&3
exec 3>&-
chmod 600 "$dest"

printf 'init_env: %s escrito con modo 600; los valores no se muestran.\n' "$dest"
