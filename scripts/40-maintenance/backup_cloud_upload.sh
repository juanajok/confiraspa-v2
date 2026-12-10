#!/usr/bin/env bash
# scripts/40-maintenance/backup_cloud_upload.sh
# Sube CIFRADAS a la nube las copias de la base de datos de ZascArr (local → nube).
#
# Es la dirección contraria a backup_cloud.sh (nube → local) y va aparte a
# propósito: aquel script protege documentos de la familia y no se toca.
# Diseño y decisiones: DESIGN_BACKUP_NUBE.md.
#
# FLUJO (por job de cloud_uploads.json):
#   1. Valida el job, que el remote de destino sea de tipo `crypt` y que la
#      configuración de rclone sea privada (root, modo 0600).
#   2. Si la copia diaria de ZascArr sigue en curso, espera (el timer puede
#      empezar hasta 15 min tarde y a las 04:45 aún puede estar escribiendo).
#   3. Selecciona y VALIDA cada pareja (backup_<TS>.sql.gz + MANIFIESTO-…json):
#      forma del manifiesto, tamaño, sha256, `gzip -t` y fecha. Solo las parejas
#      válidas entran en la lista. Un volcado huérfano o corrupto NO se sube.
#   4. Guardia de frescura: tiene que haber una pareja válida reciente.
#   5. `rclone copy --files-from-raw LISTA` (nunca sync, nunca patrones amplios).
#   6. `rclone cryptcheck --one-way --files-from-raw LISTA` con LA MISMA lista.
#   7. Solo si 5 y 6 terminaron bien: retención en la nube, por parejas
#      completas, con tope de ficheros, conservando siempre la última pareja.
#
# La subida es INMUTABLE (--immutable): si un fichero ya existe en la nube con
# otro contenido, falla en lugar de sobrescribirlo. Las copias no se reescriben.
#
# SECURITY: rclone corre como root con una configuración EXCLUSIVA de la
# subida (por defecto /etc/confiraspa/rclone-upload.conf, root:root 0600). No se
# usa el rclone.conf de 'pi': si root refrescase allí el token de OAuth, el
# fichero pasaría a ser de root y se romperían las bajadas de backup_cloud.sh.
# Las contraseñas del remote `crypt` viven solo en ese fichero: nunca en la
# línea de comandos, nunca en el log.

set -euo pipefail
IFS=$'\n\t'

# Cron ejecuta con PATH mínimo. Se AÑADEN (al final) las rutas estándar.
export PATH="${PATH}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# ===========================================================================
# CABECERA UNIVERSAL
# ===========================================================================
SCRIPT_NAME="$(basename "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_NAME SCRIPT_DIR

if [[ -z "${REPO_ROOT:-}" ]]; then
    REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
    export REPO_ROOT
fi

source "${REPO_ROOT}/lib/utils.sh"
source "${REPO_ROOT}/lib/validators.sh"

if [[ -f "${REPO_ROOT}/.env" ]]; then
    source "${REPO_ROOT}/.env"
fi

# LOG_FILE para ejecución desde cron
if [[ -z "${LOG_FILE:-}" ]]; then
    LOG_FILE="/var/log/rclone_upload.log"
fi

# ===========================================================================
# CONSTANTES
# ===========================================================================
readonly CONFIG_JSON="${REPO_ROOT}/configs/static/cloud_uploads.json"
readonly LOCK_FILE="${CONFIRASPA_UPLOAD_LOCK_FILE:-/run/lock/confiraspa_rclone_upload.lock}"

readonly RCLONE_UPLOAD_CONFIG="${RCLONE_UPLOAD_CONFIG:-/etc/confiraspa/rclone-upload.conf}"
readonly RCLONE_DETAIL_LOG="${RCLONE_UPLOAD_DETAIL_LOG:-/var/log/rclone_upload_detail.log}"

# ZascArr: si no está instalado no hay nada que subir.
readonly ZASCARR_ROOT="${ZASCARR_ROOT:-/opt/zascarr}"
readonly ZASCARR_BACKUP_SERVICE="zascarr-backup.service"
# El timer de ZascArr tiene RandomizedDelaySec=15min y su servicio admite hasta
# 30 min (TimeoutStartSec). Se espera como máximo este tiempo a que termine.
readonly BACKUP_WAIT_SECONDS="${ZASCARR_BACKUP_WAIT_SECONDS:-900}"
readonly BACKUP_POLL_SECONDS=15

# Los volcados son de MB: una hora sobra. Subir si algún día pesan GB.
readonly JOB_TIMEOUT="${RCLONE_UPLOAD_JOB_TIMEOUT:-1h}"

# Mismo throttling que backup_cloud.sh (a las 04:45 cae en la franja sin límite).
readonly BW_NIGHT_START="${RCLONE_BW_NIGHT_START:-1}"
readonly BW_NIGHT_END="${RCLONE_BW_NIGHT_END:-7}"
readonly BW_DAY_LIMIT="${RCLONE_BW_DAY_LIMIT:-20M}"

# Nombres que produce ZascArr (backup.sh:151 y _comun.sh::escribir_manifiesto).
readonly DUMP_RE='^(backup_[0-9]{8}_[0-9]{6})\.sql\.gz$'
readonly MANIFEST_RE='^MANIFIESTO-(backup_[0-9]{8}_[0-9]{6})\.json$'
readonly STEM_RE='^backup_([0-9]{4})([0-9]{2})([0-9]{2})_([0-9]{2})([0-9]{2})([0-9]{2})$'

# Segundos de margen para relojes ligeramente desfasados.
readonly CLOCK_SKEW_SECONDS=300

# Estado compartido entre funciones (rellenado por select_valid_pairs, etc.).
VALID_STEMS=()
SKIPPED_PAIRS=()
FRESH_FOUND=0
PAIR_REASON=""
PAIR_EPOCH=0
JOB_REMOTE=""
JOB_ORIGEN_REAL=""
RETENTION_PAIRS=()
RETENTION_ORPHANS=()
RETENTION_PENDING=0
WORKDIR=""

# ===========================================================================
# FUNCIONES LOCALES (TRAPS Y ARGS)
# ===========================================================================
on_error() {
    local exit_code="${1:-1}"
    local line_no="${BASH_LINENO[0]:-unknown}"
    local source_file="${BASH_SOURCE[1]:-${SCRIPT_NAME}}"
    log_error "Error en '$(basename "${source_file}")' (línea ${line_no}, exit code ${exit_code})."
}

cleanup() {
    if [[ -n "${WORKDIR:-}" && -d "${WORKDIR}" ]]; then
        rm -rf "${WORKDIR}"
    fi
}

parse_args() {
    DRY_RUN="${DRY_RUN:-false}"
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --dry-run) DRY_RUN="true" ;;
            *) log_warning "Argumento desconocido: $1" ;;
        esac
        shift
    done
    export DRY_RUN
}

# ===========================================================================
# VALIDACIONES
# ===========================================================================
zascarr_installed() {
    [[ -f "${ZASCARR_ROOT}/.env" ]]
}

validate_env_vars() {
    validate_var "PATH_BACKUP"
    if [[ ! "${BACKUP_WAIT_SECONDS}" =~ ^[0-9]+$ ]]; then
        log_error "ZASCARR_BACKUP_WAIT_SECONDS tiene que ser un número de segundos."
        exit 1
    fi
}

# La configuración de rclone de la subida tiene que ser un fichero normal (no un
# enlace), de ${2:-0} (root) y con modo 600 o 400.
config_is_private() {
    local file="$1" want_uid="${2:-0}" meta
    [[ -f "${file}" && ! -L "${file}" ]] || return 1
    meta="$(stat -c '%u:%a' "${file}")" || return 1
    [[ "${meta}" == "${want_uid}:600" || "${meta}" == "${want_uid}:400" ]]
}

explain_missing_config() {
    log_error "Falta la configuración de rclone de la subida: ${RCLONE_UPLOAD_CONFIG}"
    log_error "Créala UNA vez, como root (es interactivo: OAuth de Drive y contraseñas):"
    log_error "  sudo install -d -m 700 $(dirname "${RCLONE_UPLOAD_CONFIG}")"
    log_error "  sudo rclone config --config ${RCLONE_UPLOAD_CONFIG}   # remote Drive + remote 'crypt' encima"
    log_error "  sudo chmod 600 ${RCLONE_UPLOAD_CONFIG}"
    log_error "Guarda FUERA de la Pi la contraseña, la sal y los ajustes del remote 'crypt' (ver DESIGN_BACKUP_NUBE.md)."
}

# Tipo del remote según la configuración de la subida (read-only; el volcado de
# la configuración solo se canaliza a jq, nunca se registra).
remote_type() {
    local remote="$1" dump
    dump="$(rclone config dump "--config=${RCLONE_UPLOAD_CONFIG}" 2>>"${LOG_FILE:-/dev/null}")" || return 1
    printf '%s' "${dump}" | jq -r --arg r "${remote}" '.[$r].type // empty'
}

# Valida los campos de un job y deja JOB_REMOTE y JOB_ORIGEN_REAL.
validate_job() {
    local name="$1" origen="$2" destino="$3" ret="$4" maxdel="$5" fresh="$6"
    local base real path

    JOB_REMOTE=""
    JOB_ORIGEN_REAL=""

    if [[ -z "${name}" ]]; then
        log_error "Job sin nombre en ${CONFIG_JSON}."
        return 1
    fi

    local field value min max
    for field in "retencion_dias:${ret}:7:3650" "max_borrados:${maxdel}:0:100" "frescura_horas:${fresh}:1:168"; do
        IFS=':' read -r field value min max <<< "${field}"
        if [[ ! "${value}" =~ ^[0-9]+$ ]] || (( 10#${value} < min || 10#${value} > max )); then
            log_error "Job '${name}': ${field} tiene que ser un entero entre ${min} y ${max} (es '${value}')."
            return 1
        fi
    done

    # SECURITY: solo se lee de dentro del disco de copias (PATH_BACKUP, ya
    # comprobado como montaje). realpath resuelve enlaces simbólicos.
    if [[ "${origen}" != /* ]] || ! real="$(realpath -e -- "${origen}" 2>/dev/null)" || [[ ! -d "${real}" ]]; then
        log_error "Job '${name}': origen '${origen}' no existe o no es una ruta absoluta."
        return 1
    fi
    base="$(realpath -e -- "${PATH_BACKUP}")" || return 1
    if [[ "${real}" != "${base}"/* ]]; then
        log_error "Job '${name}': origen '${origen}' no está dentro de ${PATH_BACKUP}."
        return 1
    fi

    # Destino remote:ruta con ruta NO vacía: la retención nunca opera sobre la
    # raíz del remote. Sin '..' ni '.' como segmento.
    if [[ ! "${destino}" =~ ^([A-Za-z0-9_][A-Za-z0-9_.-]*):([A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*)$ ]]; then
        log_error "Job '${name}': destino '${destino}' no es remote:ruta (la ruta no puede ser vacía ni la raíz)."
        return 1
    fi
    JOB_REMOTE="${BASH_REMATCH[1]}"
    path="${BASH_REMATCH[2]}"
    if [[ "/${path}/" == *"/../"* || "/${path}/" == *"/./"* ]]; then
        log_error "Job '${name}': destino '${destino}' contiene '.' o '..' como carpeta."
        return 1
    fi

    JOB_ORIGEN_REAL="${real}"
    return 0
}

# ===========================================================================
# ESPERA A LA COPIA DE ZASCARR
# ===========================================================================
# Un servicio oneshot en marcha está en 'activating'; `systemctl is-active`
# saldría distinto de 0 en ese estado, por eso se lee ActiveState.
# Trade-off: si systemctl no puede responder, se asume que no está en curso;
# la validación de cada pareja (manifiesto + sha256 + gzip -t) sigue protegiendo.
zascarr_backup_running() {
    local state
    state="$(systemctl show --property=ActiveState --value "${ZASCARR_BACKUP_SERVICE}" 2>/dev/null)" || return 1
    case "${state}" in
        activating|active|reloading) return 0 ;;
        *) return 1 ;;
    esac
}

wait_for_zascarr_backup() {
    local waited=0
    while zascarr_backup_running; do
        if (( waited >= BACKUP_WAIT_SECONDS )); then
            log_error "La copia diaria de ZascArr sigue en curso tras ${BACKUP_WAIT_SECONDS}s. No subo nada hoy."
            return 1
        fi
        log_info "La copia diaria de ZascArr sigue en curso; espero (${waited}/${BACKUP_WAIT_SECONDS}s)..."
        sleep "${BACKUP_POLL_SECONDS}"
        waited=$((waited + BACKUP_POLL_SECONDS))
    done
    return 0
}

# ===========================================================================
# SELECCIÓN Y VALIDACIÓN DE PAREJAS
# ===========================================================================

# Valida una pareja (volcado + manifiesto) de ${1}. Devuelve 0 si es válida y deja
# PAIR_EPOCH (creación según el manifiesto). Si no, devuelve 1 y deja en
# PAIR_REASON el motivo (nunca contenido de los ficheros).
#
# Criterio uniforme, vale para el directorio local de ZascArr y para su copia
# offsite (cuyo manifiesto no lleva `verificacion`):
#   · manifiesto con forma esperada y que nombra a ESTE volcado;
#   · si trae `verificacion`, tiene que estar todo en "ok";
#   · si trae `sha256_origen`, tiene que coincidir con `sha256`;
#   · tamaño y sha256 REALES coinciden con los del manifiesto;
#   · `gzip -t` (el volcado no está truncado ni corrupto).
validate_pair() {
    local dir="$1" stem="$2"
    local dump="${dir}/${stem}.sql.gz" manifest="${dir}/MANIFIESTO-${stem}.json"
    local want_sha want_bytes got_sha got_bytes created

    PAIR_REASON=""
    PAIR_EPOCH=0

    if [[ ! -f "${dump}" || -L "${dump}" ]]; then
        PAIR_REASON="el volcado no es un fichero normal"; return 1
    fi
    if [[ ! -f "${manifest}" || -L "${manifest}" ]]; then
        PAIR_REASON="sin manifiesto (volcado huérfano o aún sin terminar)"; return 1
    fi

    if ! jq -e --arg backup "${stem}.sql.gz" '
            .schema == 1 and .backup == $backup
            and (.sha256 | type == "string" and test("^[0-9a-f]{64}$"))
            and (.bytes | type == "number" and . == floor and . > 0)
            and (.created_at | type == "string")
            and ((.verificacion // null) as $v
                 | $v == null or ($v.gzip == "ok" and $v.cabecera == "ok" and $v.sha256 == "ok"))
            and ((.sha256_origen // .sha256) == .sha256)' \
            "${manifest}" >/dev/null 2>&1; then
        PAIR_REASON="manifiesto inválido o con verificación no superada"; return 1
    fi

    want_sha="$(jq -r '.sha256' "${manifest}")"
    want_bytes="$(jq -r '.bytes' "${manifest}")"

    got_bytes="$(stat -c %s "${dump}")"
    if [[ "${got_bytes}" != "${want_bytes}" ]]; then
        PAIR_REASON="el tamaño del volcado no coincide con el manifiesto"; return 1
    fi
    got_sha="$(sha256sum "${dump}" | awk '{print $1}')"
    if [[ "${got_sha}" != "${want_sha}" ]]; then
        PAIR_REASON="el sha256 del volcado no coincide con el manifiesto"; return 1
    fi
    if ! gzip -t "${dump}" 2>/dev/null; then
        PAIR_REASON="el volcado no es un gzip íntegro"; return 1
    fi

    created="$(jq -r '.created_at' "${manifest}")"
    if ! PAIR_EPOCH="$(date -d "${created}" +%s 2>/dev/null)"; then
        PAIR_EPOCH=0
        PAIR_REASON="fecha del manifiesto ilegible"; return 1
    fi
    return 0
}

# Recorre ${1} y rellena VALID_STEMS (de más antigua a más reciente),
# SKIPPED_PAIRS (con motivo) y FRESH_FOUND (1 si alguna válida tiene ≤ ${3} s).
# Solo entran las parejas dentro de la retención (${2} s): subir una que la
# retención borraría al día siguiente sería ruido.
select_valid_pairs() {
    local dir="$1" ret_s="$2" fresh_s="$3" now="$4"
    local file name stem man age
    local -a dumps=() mans=()

    VALID_STEMS=()
    SKIPPED_PAIRS=()
    FRESH_FOUND=0

    shopt -s nullglob
    dumps=("${dir}"/backup_*.sql.gz)
    mans=("${dir}"/MANIFIESTO-backup_*.json)
    shopt -u nullglob

    if (( ${#dumps[@]} > 0 )); then
        for file in "${dumps[@]}"; do
            name="${file##*/}"
            if [[ ! "${name}" =~ ${DUMP_RE} ]]; then
                SKIPPED_PAIRS+=("${name}: nombre inesperado")
                continue
            fi
            stem="${BASH_REMATCH[1]}"

            if ! validate_pair "${dir}" "${stem}"; then
                SKIPPED_PAIRS+=("${stem}: ${PAIR_REASON}")
                continue
            fi

            age=$(( now - PAIR_EPOCH ))
            if (( age < -CLOCK_SKEW_SECONDS )); then
                SKIPPED_PAIRS+=("${stem}: fecha de creación en el futuro")
                continue
            fi
            if (( age > ret_s )); then
                log_info "Pareja ${stem}: fuera de la retención de la nube; no se sube."
                continue
            fi

            VALID_STEMS+=("${stem}")
            if (( age <= fresh_s )); then
                FRESH_FOUND=1
            fi
        done
    fi

    # Manifiestos sin volcado: informativo.
    if (( ${#mans[@]} > 0 )); then
        for file in "${mans[@]}"; do
            name="${file##*/}"
            if [[ "${name}" =~ ${MANIFEST_RE} ]]; then
                man="${BASH_REMATCH[1]}"
                if [[ ! -f "${dir}/${man}.sql.gz" ]]; then
                    SKIPPED_PAIRS+=("${man}: manifiesto sin volcado")
                fi
            fi
        done
    fi
    return 0
}

# Lista EXACTA de ficheros de las parejas elegidas (una ruta relativa por línea).
# La misma lista alimenta `copy` y `cryptcheck`.
write_file_list() {
    local list="$1"
    shift
    local stem
    : > "${list}"
    for stem in "$@"; do
        printf '%s.sql.gz\nMANIFIESTO-%s.json\n' "${stem}" "${stem}" >> "${list}"
    done
}

# ===========================================================================
# RCLONE
# ===========================================================================
get_dynamic_bwlimit() {
    local hour
    hour=$(date +%-H)
    if [[ "${hour}" -ge "${BW_NIGHT_START}" && "${hour}" -lt "${BW_NIGHT_END}" ]]; then
        echo "0"
    else
        echo "${BW_DAY_LIMIT}"
    fi
}

# Monta la línea de comando para execute_cmd con cada argumento entrecomillado
# (printf %q): ningún valor se interpreta como código.
build_rclone_cmd() {
    local cmd="timeout --kill-after=30s ${JOB_TIMEOUT} rclone" arg
    for arg in "$@"; do
        cmd+=" $(printf '%q' "${arg}")"
    done
    printf '%s' "${cmd}"
}

# Flags comunes. Se rellena el array COMMON_FLAGS (global).
COMMON_FLAGS=()
set_common_flags() {
    COMMON_FLAGS=(
        "--config=${RCLONE_UPLOAD_CONFIG}"
        "--bwlimit=$(get_dynamic_bwlimit)"
        "--retries=3"
        "--low-level-retries=10"
        "--contimeout=20s"
        "--timeout=5m"
        "--log-file=${RCLONE_DETAIL_LOG}"
        "--log-level=INFO"
        "--user-agent=ConfiraspaUpload/1.0"
    )
}

# `rclone copy` con la lista exacta. Nunca sync.
run_copy() {
    local list="$1" origen="$2" destino="$3" cmd
    cmd="$(build_rclone_cmd copy "${COMMON_FLAGS[@]}" --immutable "--files-from-raw=${list}" "${origen}" "${destino}")"
    execute_cmd "${cmd}" "Subiendo a ${destino}"
}

# Verificación de integridad contra el remote cifrado, con LA MISMA lista.
# --one-way: todo lo de la lista tiene que existir y coincidir en la nube.
# (cryptcheck necesita que el remote de debajo —Drive— ofrezca hash: ofrece md5.)
run_cryptcheck() {
    local list="$1" origen="$2" destino="$3" cmd
    cmd="$(build_rclone_cmd cryptcheck "${COMMON_FLAGS[@]}" --one-way "--files-from-raw=${list}" "${origen}" "${destino}")"
    execute_cmd "${cmd}" "Verificando con cryptcheck: ${destino}"
}

# ===========================================================================
# RETENCIÓN EN LA NUBE
# ===========================================================================

# Epoch local de un stem backup_YYYYMMDD_HHMMSS (la hora del TS es la local de
# ZascArr, la misma zona que este cron). Falla si no es una fecha válida.
stem_epoch() {
    local stem="$1"
    [[ "${stem}" =~ ${STEM_RE} ]] || return 1
    date -d "${BASH_REMATCH[1]}-${BASH_REMATCH[2]}-${BASH_REMATCH[3]} ${BASH_REMATCH[4]}:${BASH_REMATCH[5]}:${BASH_REMATCH[6]}" +%s 2>/dev/null
}

# Elige qué parejas COMPLETAS de la nube se pueden borrar.
#   $1 ahora (epoch)  $2 retención (s)  $3 tope de FICHEROS  $4 stems protegidos (separados por espacio)
#   $5… nombres que hay en la nube
# Rellena RETENTION_PAIRS (stems, de más antigua a más reciente; como mucho
# tope/2), RETENTION_PENDING (parejas que cumplen pero no caben en el tope) y
# RETENTION_ORPHANS (ficheros sin su pareja, más antiguos que la retención: NO se borran).
# Nunca elige: una pareja protegida, la pareja completa más reciente de la nube,
# una pareja con fichero suelto, ni una más joven que la retención.
select_retention_pairs() {
    local now="$1" ret_s="$2" max_files="$3" protected=" ${4} "
    shift 4
    local -A has_dump=() has_man=()
    local -a complete=()
    local n stem newest="" epoch cutoff

    RETENTION_PAIRS=()
    RETENTION_ORPHANS=()
    RETENTION_PENDING=0
    cutoff=$(( now - ret_s ))

    for n in "$@"; do
        if [[ "${n}" =~ ${DUMP_RE} ]]; then
            has_dump["${BASH_REMATCH[1]}"]=1
        elif [[ "${n}" =~ ${MANIFEST_RE} ]]; then
            has_man["${BASH_REMATCH[1]}"]=1
        fi
    done

    while IFS= read -r stem; do
        [[ -n "${stem}" ]] || continue
        if [[ -n "${has_dump[${stem}]:-}" && -n "${has_man[${stem}]:-}" ]]; then
            complete+=("${stem}")
        elif epoch="$(stem_epoch "${stem}")" && (( epoch < cutoff )); then
            RETENTION_ORPHANS+=("${stem}")
        fi
    done < <(printf '%s\n' "${!has_dump[@]}" "${!has_man[@]}" | sort -u)

    (( ${#complete[@]} > 0 )) || return 0
    newest="${complete[${#complete[@]}-1]}"

    for stem in "${complete[@]}"; do
        [[ "${stem}" == "${newest}" ]] && continue
        [[ "${protected}" == *" ${stem} "* ]] && continue
        epoch="$(stem_epoch "${stem}")" || continue
        (( epoch < cutoff )) || continue
        if (( (${#RETENTION_PAIRS[@]} + 1) * 2 > max_files )); then
            RETENTION_PENDING=$(( RETENTION_PENDING + 1 ))
            continue
        fi
        RETENTION_PAIRS+=("${stem}")
    done
    return 0
}

# RISK: borra datos en la nube. Mitigaciones: solo parejas completas y más
# antiguas que la retención; nunca la última pareja; tope de ficheros por
# ejecución; solo se llega aquí si copy Y cryptcheck terminaron bien; y la lista
# de borrado es EXPLÍCITA (--files-from-raw), con --max-delete como red de
# seguridad si rclone ignorase la lista. Ojo: --max-delete NO es atómico (rclone
# borra hasta el tope y falla), por eso la lista ya viene recortada.
# Orden: primero los manifiestos y después los volcados. Si algo falla a medias
# queda un volcado sin manifiesto (los datos siguen ahí), nunca al revés.
apply_retention() {
    local destino="$1" ret_s="$2" max_files="$3" now="$4"
    shift 4
    # Con IFS=$'\n\t', "$*" uniría con saltos de línea: se une con espacios a mano.
    local protected=""
    printf -v protected '%s ' "$@"
    local out="" rc=0 stem n
    local -a cloud_names=()

    if (( max_files < 2 )); then
        log_info "Retención en la nube desactivada (max_borrados < 2)."
        return 0
    fi

    # Listado de solo lectura: va directo (no muta nada).
    out="$(rclone lsf "--config=${RCLONE_UPLOAD_CONFIG}" --files-only "${destino}" 2>>"${LOG_FILE:-/dev/null}")" || rc=$?
    if (( rc == 3 )) && [[ "${DRY_RUN:-false}" == "true" ]]; then
        # En dry-run no se ha subido nada: la carpeta puede no existir aún.
        log_info "[DRY-RUN] ${destino} aún no existe: nada que borrar."
        return 0
    elif (( rc != 0 )); then
        log_error "No pude listar ${destino} (rclone lsf, código ${rc}). Retención omitida: no se borra nada."
        return 1
    fi
    mapfile -t cloud_names <<< "${out}"

    select_retention_pairs "${now}" "${ret_s}" "${max_files}" "${protected}" "${cloud_names[@]}"

    if (( ${#RETENTION_ORPHANS[@]} > 0 )); then
        for stem in "${RETENTION_ORPHANS[@]}"; do
            log_warning "En la nube hay un fichero suelto (sin su pareja) de ${stem}. No se borra solo; revísalo."
        done
    fi
    if (( RETENTION_PENDING > 0 )); then
        log_info "Retención: ${RETENTION_PENDING} pareja(s) más caducadas quedan para próximas ejecuciones (tope ${max_files} ficheros)."
    fi
    if (( ${#RETENTION_PAIRS[@]} == 0 )); then
        log_info "Retención: no hay parejas caducadas que borrar."
        return 0
    fi

    local list_man="${WORKDIR}/borrar-manifiestos.lst" list_dump="${WORKDIR}/borrar-volcados.lst" cmd
    : > "${list_man}"
    : > "${list_dump}"
    for stem in "${RETENTION_PAIRS[@]}"; do
        log_warning "Retención: borraré de la nube la pareja ${stem} (más antigua que $((ret_s / 86400)) días)."
        printf 'MANIFIESTO-%s.json\n' "${stem}" >> "${list_man}"
        printf '%s.sql.gz\n' "${stem}" >> "${list_dump}"
    done
    n="${#RETENTION_PAIRS[@]}"

    cmd="$(build_rclone_cmd delete "--config=${RCLONE_UPLOAD_CONFIG}" "--log-file=${RCLONE_DETAIL_LOG}" --log-level=INFO \
        "--max-delete=${n}" "--files-from-raw=${list_man}" "${destino}")"
    execute_cmd "${cmd}" "Retención: borrando ${n} manifiesto(s) caducado(s)" || {
        log_error "Falló el borrado de manifiestos. No se borran los volcados."
        return 1
    }
    cmd="$(build_rclone_cmd delete "--config=${RCLONE_UPLOAD_CONFIG}" "--log-file=${RCLONE_DETAIL_LOG}" --log-level=INFO \
        "--max-delete=${n}" "--files-from-raw=${list_dump}" "${destino}")"
    execute_cmd "${cmd}" "Retención: borrando ${n} volcado(s) caducado(s)" || {
        log_error "Falló el borrado de volcados: pueden quedar volcados sueltos en la nube."
        return 1
    }
    return 0
}

# ===========================================================================
# JOB
# ===========================================================================
run_upload_job() {
    local name="$1" origen="$2" destino="$3" ret_days="$4" max_files="$5" fresh_h="$6"
    local ret_s fresh_s now rtype list stem

    log_subsection "Job: ${name}"
    log_info "Origen:  ${origen}"
    log_info "Destino: ${destino} (cifrado)"

    validate_job "${name}" "${origen}" "${destino}" "${ret_days}" "${max_files}" "${fresh_h}" || return 1
    ret_s=$(( 10#${ret_days} * 86400 ))
    fresh_s=$(( 10#${fresh_h} * 3600 ))
    max_files=$(( 10#${max_files} ))

    # SECURITY: solo se sube a un remote cifrado. Si la configuración apuntase a
    # un Drive en claro, el volcado (hashes de contraseñas, claves de las
    # integraciones) quedaría legible en la nube.
    if ! rtype="$(remote_type "${JOB_REMOTE}")"; then
        log_error "Job '${name}': no pude leer la configuración de rclone (${RCLONE_UPLOAD_CONFIG})."
        return 1
    fi
    if [[ "${rtype}" != "crypt" ]]; then
        log_error "Job '${name}': el remote '${JOB_REMOTE}' no es de tipo crypt (es '${rtype:-inexistente}'). No se sube nada sin cifrar."
        return 1
    fi

    wait_for_zascarr_backup || return 1

    now="$(date +%s)"
    select_valid_pairs "${JOB_ORIGEN_REAL}" "${ret_s}" "${fresh_s}" "${now}"

    if (( ${#SKIPPED_PAIRS[@]} > 0 )); then
        for stem in "${SKIPPED_PAIRS[@]}"; do
            log_warning "Pareja no válida, NO se sube: ${stem}"
        done
    fi

    # Guardia: sin una pareja válida y reciente no se sube ni se borra nada.
    if (( FRESH_FOUND == 0 )); then
        log_error "Job '${name}': no hay ninguna pareja válida de las últimas ${fresh_h} h. No se sube ni se borra nada."
        return 1
    fi

    for stem in "${VALID_STEMS[@]}"; do
        log_info "Pareja verificada: ${stem}"
    done

    list="${WORKDIR}/subida.lst"
    write_file_list "${list}" "${VALID_STEMS[@]}"
    set_common_flags

    run_copy "${list}" "${JOB_ORIGEN_REAL}" "${destino}" || {
        log_error "Job '${name}': la subida falló. No se verifica ni se borra nada."
        return 1
    }
    run_cryptcheck "${list}" "${JOB_ORIGEN_REAL}" "${destino}" || {
        log_error "Job '${name}': cryptcheck NO confirma la subida. No se borra nada en la nube."
        return 1
    }
    log_success "Job '${name}': ${#VALID_STEMS[@]} pareja(s) subida(s) y verificada(s)."

    apply_retention "${destino}" "${ret_s}" "${max_files}" "${now}" "${VALID_STEMS[@]}" || return 1
    return 0
}

# ===========================================================================
# MAIN
# ===========================================================================
main() {
    trap 'on_error "$?"' ERR
    trap cleanup EXIT

    parse_args "$@"
    log_section "Subida cifrada a la nube (copias de ZascArr)"

    validate_root

    if ! zascarr_installed; then
        log_info "ZascArr no está instalado (no existe ${ZASCARR_ROOT}/.env): no hay nada que subir."
        return 0
    fi

    require_system_commands rclone jq sha256sum gzip stat date flock timeout mountpoint systemctl realpath
    validate_env_vars

    if [[ ! -f "${CONFIG_JSON}" ]]; then
        log_error "Configuración no encontrada: ${CONFIG_JSON}"
        exit 1
    fi
    if [[ ! -e "${RCLONE_UPLOAD_CONFIG}" ]]; then
        explain_missing_config
        exit 1
    fi
    if ! config_is_private "${RCLONE_UPLOAD_CONFIG}"; then
        log_error "${RCLONE_UPLOAD_CONFIG} tiene que ser un fichero normal de root con modo 600."
        exit 1
    fi

    exec 200>"${LOCK_FILE}"
    if ! flock -n 200; then
        log_error "Otra subida a la nube ya está en ejecución (lock: ${LOCK_FILE})."
        exit 1
    fi

    # El disco de copias tiene que estar montado: solo se LEE de él, pero un
    # montaje caído dejaría un directorio vacío o desfasado.
    if ! mountpoint -q "${PATH_BACKUP}"; then
        log_error "CRÍTICO: ${PATH_BACKUP} no está montado. No se sube nada."
        exit 1
    fi

    # Validación de la forma del JSON antes de leer campos (un tipo inesperado
    # rompería el conteo de campos).
    if ! jq -e '
            (.jobs | type == "array")
            and all(.jobs[];
                (.name | type == "string") and (.origen | type == "string") and (.destino | type == "string")
                and ((.retencion_dias // 90) | type == "number")
                and ((.max_borrados // 10) | type == "number")
                and ((.frescura_horas // 48) | type == "number")
                and ([.name, .origen, .destino] | all(test("[\\n\\r]") | not)))' \
            "${CONFIG_JSON}" >/dev/null 2>&1; then
        log_error "${CONFIG_JSON} no tiene la forma esperada (jobs con name/origen/destino de texto y números)."
        exit 1
    fi

    local -a fields=()
    mapfile -t fields < <(jq -r '.jobs[] | .name, .origen, .destino,
        ((.retencion_dias // 90) | tostring), ((.max_borrados // 10) | tostring), ((.frescura_horas // 48) | tostring)' \
        "${CONFIG_JSON}")

    if (( ${#fields[@]} == 0 )); then
        log_warning "No hay trabajos de subida definidos en el JSON."
        return 0
    fi

    WORKDIR="$(mktemp -d)"

    local i ok=0 fail=0
    for (( i = 0; i < ${#fields[@]}; i += 6 )); do
        if run_upload_job "${fields[i]}" "${fields[i+1]}" "${fields[i+2]}" "${fields[i+3]}" "${fields[i+4]}" "${fields[i+5]}"; then
            ok=$(( ok + 1 ))
        else
            fail=$(( fail + 1 ))
        fi
    done

    log_section "Resumen"
    log_info "  Jobs completados: ${ok}"
    if (( fail > 0 )); then
        log_warning "  Jobs con fallos: ${fail}"
        log_info "  Detalle técnico de rclone: ${RCLONE_DETAIL_LOG}"
        exit 1
    fi

    if [[ "${DRY_RUN:-false}" == "true" ]]; then
        log_success "[DRY-RUN] Simulación de la subida completada."
    else
        log_success "Subida cifrada finalizada con éxito."
    fi
}

# Permite cargar las funciones desde las pruebas sin ejecutar main.
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
