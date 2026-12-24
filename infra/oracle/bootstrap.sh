#!/usr/bin/env bash
# Endurece la VM de producción (Ubuntu 24.04 en Oracle Cloud) y prepara el
# acceso privado por Tailscale. Es idempotente: se puede repetir sin efectos
# nuevos.
#
# Uso, en la VM, desde la raíz del repo y con una segunda sesión SSH abierta:
#   sudo bash infra/oracle/bootstrap.sh            # aplica
#   sudo bash infra/oracle/bootstrap.sh --check    # solo lee
#
# Exige root y toma el usuario operador de SUDO_USER (rechaza root y un
# SUDO_USER vacío).
#
# Modo de aplicación, en este orden:
#   1. Paquetes: docker.io, docker-compose-v2, docker-buildx, ufw, fail2ban,
#      unattended-upgrades y python3-venv desde el archivo de Ubuntu; tailscale
#      desde su repositorio apt oficial (llavero en /usr/share/keyrings/). apt
#      corre con --no-remove: si para instalar algo hubiera que desinstalar otro
#      paquete, se detiene sin tocar nada más.
#   2. Actualizaciones automáticas diarias, sin reinicio automático, con el
#      origen de Tailscale añadido.
#   3. SSH solo con llave y sin root (sshd -t antes de recargar).
#   4. fail2ban con la jaula sshd (backend systemd).
#   5. ufw: 22/tcp, la interfaz tailscale0, entrada denegada, salida permitida
#      y activación, en ese orden para no quedarse fuera.
#   6. Docker activo y el operador en el grupo docker (equivale a root; el
#      operador cierra y abre la sesión SSH después).
#   7. Cron del muestreo de uso (infra/oracle/usage_sampler.sh sample), cada
#      minuto, como el operador.
#   8. Tailscale: si el nodo no ha iniciado sesión, `tailscale up` imprime un
#      enlace que se abre en el navegador. El alta es solo interactiva: el
#      script no lee ni escribe ninguna llave de autenticación. Después,
#      `tailscale serve` publica por HTTPS en la tailnet Superset (443) y
#      Airflow (8443), ambos hacia 127.0.0.1. Sin Funnel.
#
# --check imprime cada comprobación con OK o FALLO, un inventario sin juzgar
# (iptables -S INPUT, ip6tables -S INPUT y paquetes de reglas persistentes) y
# termina con "RESULTADO: OK" (salida 0) o "RESULTADO: <n> FALLOS" (salida 1).

set -euo pipefail

SUPERSET_TARGET=http://127.0.0.1:8088
AIRFLOW_TARGET=http://127.0.0.1:8080
AIRFLOW_HTTPS_PORT=8443
BASE_PACKAGES=(docker.io docker-compose-v2 docker-buildx ufw fail2ban unattended-upgrades python3-venv)
SERVICES=(docker ufw fail2ban unattended-upgrades tailscaled cron)

SSHD_CONF=/etc/ssh/sshd_config.d/01-nexora-hardening.conf
FAIL2BAN_CONF=/etc/fail2ban/jail.d/nexora-sshd.local
AUTO_UPGRADES_CONF=/etc/apt/apt.conf.d/20auto-upgrades
ORIGINS_CONF=/etc/apt/apt.conf.d/52nexora-unattended-origins
TAILSCALE_LIST=/etc/apt/sources.list.d/tailscale.list
TAILSCALE_KEYRING=/usr/share/keyrings/tailscale-archive-keyring.gpg
CRON_FILE=/etc/cron.d/nexora-usage

die() {
    printf 'bootstrap: %s\n' "$1" >&2
    exit 1
}

usage() {
    printf 'Uso: sudo bash infra/oracle/bootstrap.sh [--check]\n' >&2
}

mode=apply
for arg in "$@"; do
    case $arg in
        --check) mode=check ;;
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

# --- Usuario y rutas -------------------------------------------------------

[[ $(id -u) -eq 0 ]] || die "requiere root: lánzalo con sudo bash infra/oracle/bootstrap.sh [--check]"

operator=${SUDO_USER:-}
[[ -n $operator ]] || die "SUDO_USER vacío: lánzalo con sudo desde la cuenta del operador, no como root directo"
[[ $operator != root ]] || die "SUDO_USER es root: lánzalo con sudo desde la cuenta del operador"
operator_uid=$(id -u "$operator" 2>/dev/null) || die "el usuario $operator no existe"
[[ $operator_uid -ne 0 ]] || die "el operador $operator tiene uid 0"
passwd_line=$(getent passwd "$operator") || die "getent no encuentra a $operator"
IFS=: read -r _ _ _ _ _ operator_home _ <<<"$passwd_line"
[[ -n $operator_home && -d $operator_home ]] || die "el operador $operator no tiene carpeta personal"

script_dir=${BASH_SOURCE[0]%/*}
[[ $script_dir == "${BASH_SOURCE[0]}" ]] && script_dir=.
repo_dir=$(cd -- "$script_dir/../.." && pwd -P)
[[ -f $repo_dir/infra/oracle/bootstrap.sh ]] || die "no encuentro el repo en $repo_dir"
# La ruta va entre comillas simples en el cron, donde además "%" es especial.
[[ $repo_dir != *[\'%$'\n']* ]] || die "la ruta del repo no puede contener comilla simple, % ni saltos de línea"
sampler=$repo_dir/infra/oracle/usage_sampler.sh

codename=
if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    codename=$(. /etc/os-release && [[ ${ID:-} == ubuntu ]] && printf '%s' "${VERSION_CODENAME:-}") || codename=
fi

# --- Contenido de los archivos del sistema ---------------------------------

sshd_conf() {
    cat <<'EOF'
# Gestionado por infra/oracle/bootstrap.sh. El prefijo 01- hace que sshd lo lea
# antes que 50-cloud-init.conf: sshd se queda con el primer valor que lee.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
EOF
}

fail2ban_conf() {
    cat <<'EOF'
# Gestionado por infra/oracle/bootstrap.sh.
[sshd]
enabled = true
backend = systemd
EOF
}

auto_upgrades_conf() {
    cat <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
}

origins_conf() {
    cat <<'EOF'
// Gestionado por infra/oracle/bootstrap.sh: actualizaciones de Tailscale desde
// su repositorio oficial y sin reinicio automático (no corta ejecuciones).
Unattended-Upgrade::Origins-Pattern {
        "site=pkgs.tailscale.com";
};
Unattended-Upgrade::Automatic-Reboot "false";
EOF
}

tailscale_list() {
    printf 'deb [signed-by=%s] https://pkgs.tailscale.com/stable/ubuntu %s main\n' \
        "$TAILSCALE_KEYRING" "$codename"
}

cron_conf() {
    printf '# Gestionado por infra/oracle/bootstrap.sh: muestreo de uso de la VM cada minuto.\n'
    printf 'SHELL=/bin/sh\n'
    printf 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n'
    printf "* * * * * %s /bin/bash '%s' sample >/dev/null\n" "$operator" "$sampler"
}

# --- Utilidades de lectura -------------------------------------------------

pkg_installed() {
    [[ $(dpkg-query -W -f='${Status}' "$1" 2>/dev/null) == "install ok installed" ]]
}

file_matches() {
    # $1: ruta; $2: modo octal; $3: contenido sin el salto de línea final (lo
    # quita la sustitución de comandos y se añade aquí). Dueño root, modo y
    # contenido exactos.
    [[ -f $1 ]] || return 1
    [[ $(stat -c '%a %U' "$1") == "$2 root" ]] || return 1
    cmp -s "$1" <(printf '%s\n' "$3")
}

in_docker_group() {
    [[ " $(id -nG "$operator") " == *" docker "* ]]
}

backend_state() {
    # Estado de tailscaled (Running, NeedsLogin, Stopped...) o vacío.
    command -v tailscale >/dev/null || return 0
    tailscale status --json 2>/dev/null | python3 -I -c '
import json, sys
try:
    print(json.load(sys.stdin).get("BackendState", ""))
except ValueError:
    print("")
' || true
}

serve_summary() {
    # Resumen de la configuración de `tailscale serve`, una línea por destino:
    # "<puerto> <ruta> <destino>"; "tcp <puerto>" si no es HTTPS; "funnel" si
    # algún destino es público. Sin el nombre de la máquina.
    command -v tailscale >/dev/null || return 1
    tailscale serve status --json 2>/dev/null | python3 -I -c '
import json, sys
raw = sys.stdin.read().strip()
d = json.loads(raw) if raw else {}
out = []
for hostport, web in (d.get("Web") or {}).items():
    port = hostport.rsplit(":", 1)[-1]
    for path, handler in ((web or {}).get("Handlers") or {}).items():
        target = (handler or {}).get("Proxy") or "otro"
        out.append(f"{port} {path} {target}")
for port, tcp in (d.get("TCP") or {}).items():
    if not (tcp or {}).get("HTTPS"):
        out.append(f"tcp {port}")
if any((d.get("AllowFunnel") or {}).values()):
    out.append("funnel")
print("\n".join(sorted(out)))
'
}

serve_expected() {
    printf '443 / %s\n%s / %s\n' "$SUPERSET_TARGET" "$AIRFLOW_HTTPS_PORT" "$AIRFLOW_TARGET"
}

ufw_rules_ok() {
    # $1: salida de `ufw status verbose`. Solo 22/tcp y tailscale0 pueden
    # permitir entrada, y los dos tienen que estar.
    local line in_rules=0 ssh=0 ts=0 bad=0
    while IFS= read -r line; do
        line=${line%"${line##*[![:space:]]}"}
        if [[ $line == --* ]]; then
            in_rules=1
            continue
        fi
        [[ $in_rules -eq 1 && -n $line ]] || continue
        if [[ $line =~ ^22/tcp(\ \(v6\))?[[:space:]]+ALLOW\ IN[[:space:]]+Anywhere(\ \(v6\))?$ ]]; then
            ssh=1
        elif [[ $line =~ ^Anywhere(\ \(v6\))?\ on\ tailscale0[[:space:]]+ALLOW\ IN[[:space:]]+Anywhere(\ \(v6\))?$ ]]; then
            ts=1
        elif [[ $line == *ALLOW* || $line == *LIMIT* ]]; then
            printf '      regla no prevista: %s\n' "$line"
            bad=1
        fi
    done <<<"$1"
    [[ $ssh -eq 1 && $ts -eq 1 && $bad -eq 0 ]]
}

# --- Modo --check (solo lectura) -------------------------------------------

fails=0

pass() { printf 'OK    %s\n' "$1"; }
fail() {
    printf 'FALLO %s\n' "$1"
    fails=$((fails + 1))
}
check() {
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

indent() { sed 's/^/      /'; }

run_check() {
    printf '== bootstrap --check (operador: %s)\n' "$operator"

    printf -- '-- Paquetes\n'
    local p
    for p in "${BASE_PACKAGES[@]}" tailscale cron; do
        check "paquete $p instalado" pkg_installed "$p"
    done
    check "llavero de Tailscale en $TAILSCALE_KEYRING" test -s "$TAILSCALE_KEYRING"
    check "origen apt de Tailscale ($TAILSCALE_LIST)" file_matches "$TAILSCALE_LIST" 644 "$(tailscale_list)"

    printf -- '-- Servicios\n'
    local s
    for s in "${SERVICES[@]}"; do
        check "$s activo" systemctl is-active --quiet "$s"
        check "$s habilitado" systemctl is-enabled --quiet "$s"
    done

    printf -- '-- Actualizaciones automáticas\n'
    check "$AUTO_UPGRADES_CONF" file_matches "$AUTO_UPGRADES_CONF" 644 "$(auto_upgrades_conf)"
    check "$ORIGINS_CONF" file_matches "$ORIGINS_CONF" 644 "$(origins_conf)"
    local apt_dump
    apt_dump=$(apt-config dump 2>/dev/null) || apt_dump=
    check 'apt-config: listas diarias' grep -qxF 'APT::Periodic::Update-Package-Lists "1";' <<<"$apt_dump"
    check 'apt-config: actualización diaria' grep -qxF 'APT::Periodic::Unattended-Upgrade "1";' <<<"$apt_dump"

    printf -- '-- SSH\n'
    check "llave SSH del operador ($operator_home/.ssh/authorized_keys)" test -s "$operator_home/.ssh/authorized_keys"
    check "$SSHD_CONF" file_matches "$SSHD_CONF" 644 "$(sshd_conf)"
    local sshd_out key
    if sshd_out=$(sshd -T 2>&1); then
        grep -E '^(passwordauthentication|kbdinteractiveauthentication|permitrootlogin|pubkeyauthentication) ' <<<"$sshd_out" | indent || true
        for key in 'passwordauthentication no' 'kbdinteractiveauthentication no' 'permitrootlogin no' 'pubkeyauthentication yes'; do
            check "sshd -T: $key" grep -qxF "$key" <<<"$sshd_out"
        done
    else
        printf '%s\n' "$sshd_out" | indent
        fail 'sshd -T'
    fi

    printf -- '-- Cortafuegos\n'
    local ufw_out
    if command -v ufw >/dev/null && ufw_out=$(ufw status verbose 2>&1); then
        printf '%s\n' "$ufw_out" | indent
        check 'ufw: Status: active' grep -qxF 'Status: active' <<<"$ufw_out"
        check 'ufw: Default: deny (incoming)' grep -qE '^Default: deny \(incoming\)' <<<"$ufw_out"
        check 'ufw: allow (outgoing)' grep -qE '^Default: .*allow \(outgoing\)' <<<"$ufw_out"
        check 'ufw: solo 22/tcp y tailscale0 con ALLOW IN' ufw_rules_ok "$ufw_out"
    else
        fail 'ufw status verbose'
    fi

    printf -- '-- fail2ban\n'
    check "$FAIL2BAN_CONF" file_matches "$FAIL2BAN_CONF" 644 "$(fail2ban_conf)"
    local f2b_out
    if command -v fail2ban-client >/dev/null && f2b_out=$(fail2ban-client status sshd 2>&1); then
        printf '%s\n' "$f2b_out" | indent
        pass 'fail2ban-client status sshd'
    else
        printf '%s\n' "${f2b_out:-fail2ban-client no disponible}" | indent
        fail 'fail2ban-client status sshd'
    fi

    printf -- '-- Docker\n'
    printf '      id -nG %s: %s\n' "$operator" "$(id -nG "$operator")"
    check "$operator en el grupo docker" in_docker_group

    printf -- '-- Muestreo de uso\n'
    check "muestreador en $sampler" test -f "$sampler"
    check "$CRON_FILE" file_matches "$CRON_FILE" 644 "$(cron_conf)"

    printf -- '-- Tailscale\n'
    local state summary
    state=$(backend_state)
    printf '      BackendState: %s\n' "${state:-desconocido}"
    check 'tailscale con sesión iniciada (Running)' test "$state" = Running
    if command -v tailscale >/dev/null; then
        tailscale serve status 2>&1 | indent || true
    fi
    if summary=$(serve_summary); then
        printf '%s\n' "${summary:-(tailscale serve sin destinos)}" | indent
        check "tailscale serve: solo 443 -> $SUPERSET_TARGET y $AIRFLOW_HTTPS_PORT -> $AIRFLOW_TARGET" \
            test "$summary" = "$(serve_expected)"
    else
        fail 'tailscale serve status'
    fi

    printf -- '-- Inventario (sin juzgar)\n'
    local cmd
    for cmd in iptables ip6tables; do
        printf '      %s -S INPUT:\n' "$cmd"
        if command -v "$cmd" >/dev/null; then
            "$cmd" -S INPUT 2>&1 | indent || true
        else
            printf '      (%s no disponible)\n' "$cmd"
        fi
    done
    for p in iptables-persistent netfilter-persistent; do
        if pkg_installed "$p"; then
            printf '      paquete %s: instalado\n' "$p"
        else
            printf '      paquete %s: no instalado\n' "$p"
        fi
    done

    if [[ $fails -eq 0 ]]; then
        printf 'RESULTADO: OK\n'
        exit 0
    fi
    printf 'RESULTADO: %s FALLOS\n' "$fails"
    exit 1
}

if [[ $mode == check ]]; then
    run_check
fi

# --- Modo de aplicación ----------------------------------------------------

step() { printf '== %s\n' "$1"; }

install_file() {
    # $1: ruta; $2: modo; $3: contenido. Escribe solo si cambia; devuelve 0 si
    # ha escrito y 1 si ya estaba igual.
    if file_matches "$1" "$2" "$3"; then
        return 1
    fi
    local tmp
    tmp=$(mktemp)
    printf '%s\n' "$3" >"$tmp"
    install -o root -g root -m "$2" "$tmp" "$1"
    rm -f "$tmp"
    printf '   escrito %s\n' "$1"
    return 0
}

apt_install() {
    if ! DEBIAN_FRONTEND=noninteractive apt-get install -y --no-remove \
        -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "$@"; then
        die "apt no pudo instalar $* sin desinstalar otros paquetes; no se ha cambiado nada más. Revisa el inventario de --check antes de seguir"
    fi
}

[[ -n $codename ]] || die "solo para Ubuntu: no encuentro VERSION_CODENAME con ID=ubuntu en /etc/os-release"
[[ -s $operator_home/.ssh/authorized_keys ]] \
    || die "$operator no tiene llaves en $operator_home/.ssh/authorized_keys: SSH solo con llave te dejaría fuera"
[[ -f $sampler ]] || die "falta $sampler"
command -v curl >/dev/null || die "falta curl"
pkg_installed cron || die "falta el paquete cron"

step 'Paquetes del archivo de Ubuntu'
DEBIAN_FRONTEND=noninteractive apt-get update
apt_install "${BASE_PACKAGES[@]}"

step 'Repositorio apt de Tailscale'
key_tmp=$(mktemp)
trap 'rm -f "$key_tmp"' EXIT
curl -fsSL --proto '=https' --tlsv1.2 \
    "https://pkgs.tailscale.com/stable/ubuntu/$codename.noarmor.gpg" -o "$key_tmp"
[[ -s $key_tmp ]] || die "el llavero de Tailscale ha llegado vacío"
repo_changed=0
if ! cmp -s "$key_tmp" "$TAILSCALE_KEYRING"; then
    install -o root -g root -m 644 "$key_tmp" "$TAILSCALE_KEYRING"
    printf '   escrito %s\n' "$TAILSCALE_KEYRING"
    repo_changed=1
fi
if install_file "$TAILSCALE_LIST" 644 "$(tailscale_list)"; then
    repo_changed=1
fi
if [[ $repo_changed -eq 1 ]] || ! pkg_installed tailscale; then
    DEBIAN_FRONTEND=noninteractive apt-get update
fi
apt_install tailscale

step 'Actualizaciones automáticas'
install_file "$AUTO_UPGRADES_CONF" 644 "$(auto_upgrades_conf)" || true
install_file "$ORIGINS_CONF" 644 "$(origins_conf)" || true
systemctl enable --now unattended-upgrades

step 'SSH solo con llave y sin root'
if install_file "$SSHD_CONF" 644 "$(sshd_conf)"; then
    [[ -d /run/sshd ]] || install -d -m 755 /run/sshd
    if ! sshd -t; then
        rm -f "$SSHD_CONF"
        die "sshd -t ha fallado; borrado $SSHD_CONF y SSH sigue como estaba"
    fi
    if systemctl is-active --quiet ssh; then
        systemctl reload ssh
    fi
fi

step 'fail2ban'
if install_file "$FAIL2BAN_CONF" 644 "$(fail2ban_conf)" || ! systemctl is-active --quiet fail2ban; then
    systemctl enable fail2ban
    systemctl restart fail2ban
fi
f2b_ready=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
    if fail2ban-client status sshd >/dev/null 2>&1; then
        f2b_ready=1
        break
    fi
    sleep 1
done
[[ $f2b_ready -eq 1 ]] || die "la jaula sshd de fail2ban no responde (fail2ban-client status sshd)"

step 'Cortafuegos (ufw)'
# Orden obligatorio: primero se permite SSH y la tailnet, luego se deniega la
# entrada y al final se activa.
ufw allow 22/tcp
ufw allow in on tailscale0
ufw default deny incoming
ufw default allow outgoing
if [[ $(ufw status) != "Status: active"* ]]; then
    ufw --force enable
fi
systemctl enable --now ufw

step 'Docker y grupo docker'
systemctl enable --now docker
if ! in_docker_group; then
    usermod -aG docker "$operator"
    printf '   %s añadido al grupo docker (vale tras cerrar y abrir la sesión)\n' "$operator"
fi

step 'Cron del muestreo de uso'
systemctl enable --now cron
install_file "$CRON_FILE" 644 "$(cron_conf)" || true

step 'Tailscale'
systemctl enable --now tailscaled
if [[ $(backend_state) != Running ]]; then
    printf '   Abre en el navegador el enlace que aparece a continuación para dar de alta la VM.\n'
    tailscale up
fi
[[ $(backend_state) == Running ]] || die "tailscale no ha quedado con sesión iniciada"
summary=$(serve_summary) || summary=
if [[ $summary != "$(serve_expected)" ]]; then
    tailscale serve reset
    tailscale serve --bg --https=443 "$SUPERSET_TARGET"
    tailscale serve --bg --https="$AIRFLOW_HTTPS_PORT" "$AIRFLOW_TARGET"
fi
summary=$(serve_summary) || summary=
[[ $summary == "$(serve_expected)" ]] || die "tailscale serve no ha quedado con los dos destinos previstos"

printf 'Bootstrap completo. Cierra y abre la sesión SSH y lanza: sudo bash infra/oracle/bootstrap.sh --check\n'
