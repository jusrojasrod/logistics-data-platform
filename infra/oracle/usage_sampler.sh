#!/usr/bin/env bash
# Muestreo del uso de la VM (CPU, memoria y red) y su resumen por percentiles.
#
# Uso:
#   bash infra/oracle/usage_sampler.sh sample
#   bash infra/oracle/usage_sampler.sh report <desde> <hasta> [--nic-gbps N]
#
# Archivo de muestras: ${USAGE_FILE:-$HOME/nexora-usage/usage.csv}. Fuera del
# repo; la carpeta se crea con modo 700 y el archivo con 600 si no existen.
#
# sample añade una línea, sin cabecera, con estas 15 columnas:
#   ts_utc, epoch_s,
#   cpu_user, cpu_nice, cpu_system, cpu_idle, cpu_iowait, cpu_irq,
#   cpu_softirq, cpu_steal                   (contadores de /proc/stat, línea cpu)
#   mem_total_kb, mem_available_kb           (/proc/meminfo)
#   iface, rx_bytes, tx_bytes                (/proc/net/dev, interfaz de la ruta
#                                             por defecto; "-" y vacíos si no hay)
# El cron que instala bootstrap.sh lo lanza cada minuto como el operador.
#
# report lee solo ese archivo. Toma las muestras con desde <= epoch_s < hasta
# (fechas ISO 8601; sin zona se interpretan en UTC) y,
# para cada par de muestras consecutivas, calcula:
#   - CPU %: (total - idle - iowait) / total, con los incrementos de los
#     contadores (total = suma de las 8 columnas de CPU).
#   - Memoria %: (MemTotal - MemAvailable) / MemTotal de la segunda muestra.
#   - Red: bytes/s de recepción y de envío; la red del intervalo es la mayor
#     de las dos direcciones (el enlace es full dúplex).
# Un intervalo con contadores que bajan (reinicio de la VM), con otra interfaz
# o sin avance de la hora no aporta CPU ni red. Imprime el p95 (rango más
# cercano) de cada métrica y el mayor hueco entre muestras consecutivas del
# rango (hueco_max_s). El % de red solo se calcula con --nic-gbps N, el ancho
# de banda de la forma en Gbit/s; sin él queda «por medir».

set -euo pipefail

USAGE_FILE=${USAGE_FILE:-${HOME:?}/nexora-usage/usage.csv}

die() {
    printf 'usage_sampler: %s\n' "$1" >&2
    exit "${2:-1}"
}

usage() {
    printf 'Uso: bash infra/oracle/usage_sampler.sh sample\n' >&2
    printf '     bash infra/oracle/usage_sampler.sh report <desde> <hasta> [--nic-gbps N]\n' >&2
    exit 2
}

default_iface() {
    # /proc/net/route: Iface Destination Gateway Flags ... Mask (hex). La ruta
    # por defecto tiene destino y máscara 00000000.
    local iface dest _ mask
    while read -r iface dest _ _ _ _ _ mask _; do
        if [[ $dest == 00000000 && $mask == 00000000 ]]; then
            printf '%s' "$iface"
            return 0
        fi
    done </proc/net/route
    return 1
}

cmd_sample() {
    local epoch ts label user nice system idle iowait irq softirq steal _
    local key value unit mem_total='' mem_available='' iface rx='' tx='' line name
    local -a fields

    epoch=$(date -u +%s)
    ts=$(date -u -d "@$epoch" +%Y-%m-%dT%H:%M:%SZ)

    read -r label user nice system idle iowait irq softirq steal _ </proc/stat
    [[ $label == cpu ]] || die "formato inesperado en /proc/stat"
    steal=${steal:-0}

    while read -r key value unit; do
        case $key in
            MemTotal:) mem_total=$value ;;
            MemAvailable:) mem_available=$value ;;
        esac
    done </proc/meminfo
    [[ -n $mem_total && -n $mem_available ]] || die "faltan MemTotal o MemAvailable en /proc/meminfo"

    if iface=$(default_iface); then
        while IFS= read -r line; do
            [[ $line == *:* ]] || continue
            name=${line%%:*}
            name=${name//[[:space:]]/}
            [[ $name == "$iface" ]] || continue
            read -r -a fields <<<"${line#*:}"
            rx=${fields[0]}
            tx=${fields[8]}
            break
        done </proc/net/dev
    else
        iface=-
    fi

    umask 077
    if [[ $USAGE_FILE == */* ]]; then
        mkdir -p -- "${USAGE_FILE%/*}"
    fi
    printf '%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n' \
        "$ts" "$epoch" "$user" "$nice" "$system" "$idle" "$iowait" "$irq" \
        "$softirq" "$steal" "$mem_total" "$mem_available" "$iface" "$rx" "$tx" \
        >>"$USAGE_FILE"
}

to_epoch() {
    # Solo ISO 8601: AAAA-MM-DD, con hora opcional y zona Z u ±HH:MM opcional.
    local out
    local re='^[0-9]{4}-[0-9]{2}-[0-9]{2}([T ][0-9]{2}:[0-9]{2}(:[0-9]{2})?(Z|[+-][0-9]{2}:?[0-9]{2})?)?$'
    [[ $1 =~ $re ]] || die "fecha no válida (ISO 8601): $1" 2
    out=$(TZ=UTC date -d "$1" +%s 2>/dev/null) || die "fecha no válida: $1" 2
    printf '%s' "$out"
}

cmd_report() {
    local from to nic_gbps='' from_s to_s
    [[ $# -ge 2 ]] || usage
    from=$1
    to=$2
    shift 2
    while [[ $# -gt 0 ]]; do
        case $1 in
            --nic-gbps)
                [[ $# -ge 2 ]] || usage
                nic_gbps=$2
                shift 2
                ;;
            *) usage ;;
        esac
    done
    if [[ -n $nic_gbps ]]; then
        [[ $nic_gbps =~ ^[0-9]+([.][0-9]+)?$ && ! $nic_gbps =~ ^0+([.]0+)?$ ]] ||
            die "--nic-gbps debe ser un número positivo: $nic_gbps" 2
    fi
    from_s=$(to_epoch "$from")
    to_s=$(to_epoch "$to")
    [[ $from_s -lt $to_s ]] || die "<desde> debe ser anterior a <hasta>" 2
    [[ -r $USAGE_FILE ]] || die "no puedo leer $USAGE_FILE"

    printf 'archivo=%s\n' "$USAGE_FILE"
    printf 'desde=%s\n' "$(date -u -d "@$from_s" +%Y-%m-%dT%H:%M:%SZ)"
    printf 'hasta=%s\n' "$(date -u -d "@$to_s" +%Y-%m-%dT%H:%M:%SZ)"

    LC_ALL=C sort -t, -k2,2n -- "$USAGE_FILE" | LC_ALL=C awk -F, \
        -v from="$from_s" -v to="$to_s" -v nic="$nic_gbps" '
        function p95(arr, n,    i, j, tmp, k) {
            # Orden por inserción (n pequeño: una muestra por minuto en 7 días
            # son unas 10 080) y rango más cercano: ceil(0,95 * n).
            for (i = 2; i <= n; i++) {
                tmp = arr[i]
                for (j = i - 1; j >= 1 && arr[j] > tmp; j--) arr[j + 1] = arr[j]
                arr[j + 1] = tmp
            }
            k = int(0.95 * n)
            if (k < 0.95 * n) k++
            if (k < 1) k = 1
            return arr[k]
        }
        NF != 15 || $2 !~ /^[0-9]+$/ { bad++; next }
        $2 < from || $2 >= to { next }
        {
            samples++
            total = $3 + $4 + $5 + $6 + $7 + $8 + $9 + $10
            busy = total - $6 - $7
            if (have) {
                dt = $2 - p_t
                if (dt > gap) gap = dt
                if ($11 > 0) { nm++; mem[nm] = 100 * ($11 - $12) / $11 }
                if (dt > 0) {
                    dtot = total - p_total
                    dbusy = busy - p_busy
                    if (dtot > 0 && dbusy >= 0) { nc++; cpu[nc] = 100 * dbusy / dtot }
                    if ($13 != "-" && $13 == p_if && $14 != "" && p_rx != "" \
                        && $14 >= p_rx && $15 >= p_tx) {
                        nn++
                        rx[nn] = ($14 - p_rx) / dt
                        tx[nn] = ($15 - p_tx) / dt
                        net[nn] = (rx[nn] > tx[nn]) ? rx[nn] : tx[nn]
                    }
                }
            }
            have = 1
            p_t = $2; p_total = total; p_busy = busy
            p_if = $13; p_rx = $14; p_tx = $15
        }
        END {
            printf "muestras=%d\n", samples
            printf "intervalos_cpu=%d\n", nc
            printf "intervalos_red=%d\n", nn
            if (bad > 0) printf "lineas_descartadas=%d\n", bad
            if (nc > 0) printf "cpu_p95_pct=%.1f\n", p95(cpu, nc)
            else print "cpu_p95_pct=sin datos"
            if (nm > 0) printf "memoria_p95_pct=%.1f\n", p95(mem, nm)
            else print "memoria_p95_pct=sin datos"
            if (nn > 0) {
                printf "red_rx_p95_bytes_s=%.0f\n", p95(rx, nn)
                printf "red_tx_p95_bytes_s=%.0f\n", p95(tx, nn)
                red = p95(net, nn)
                printf "red_p95_bytes_s=%.0f\n", red
                if (nic != "") printf "red_p95_pct=%.4f\n", 100 * red * 8 / (nic * 1e9)
                else print "red_p95_pct=por medir (falta --nic-gbps)"
            } else {
                print "red_p95_bytes_s=sin datos"
            }
            if (samples >= 2) printf "hueco_max_s=%d\n", gap
            else print "hueco_max_s=sin datos"
        }'
}

[[ $# -ge 1 ]] || usage
case $1 in
    sample)
        [[ $# -eq 1 ]] || usage
        cmd_sample
        ;;
    report)
        shift
        cmd_report "$@"
        ;;
    *) usage ;;
esac
