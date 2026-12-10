#!/usr/bin/env bash
# tests/test_backup_cloud_upload.sh — scripts/40-maintenance/backup_cloud_upload.sh
#
#   A. Funciones puras: stem_epoch, config_is_private, validate_pair,
#      select_retention_pairs.
#   B. Flujo completo (main) con un rclone SIMULADO que registra cada llamada y
#      la lista exacta que recibe (--files-from-raw). Cubre, entre otros:
#        · una pareja válida junto a otra corrupta, un huérfano y una vieja:
#          solo la válida entra en la lista de copy y en la de cryptcheck, y
#          las dos listas son idénticas;
#        · un fallo de cryptcheck (o de copy) impide TODO borrado;
#        · retención por parejas completas, con tope y conservando la última.
#   C. El mismo flujo con rclone REAL sobre un remote crypt local (se omite si
#      rclone no está instalado): incluye un fichero alterado en la nube que
#      `copy` da por bueno (mismo tamaño y fecha) y solo `cryptcheck` detecta.
#
# No toca el sistema: todo vive en un directorio temporal; systemctl y
# mountpoint son stubs en PATH; validate_root y la comprobación de propietario
# de la configuración se sustituyen tras cargar el script.
#
# Uso: bash tests/test_backup_cloud_upload.sh
#
# SC2016: las aserciones se pasan entre comillas simples a propósito, para
#         evaluarlas (eval) después de cada ejecución.
# SC2329: los helpers se invocan vía eval.
# shellcheck disable=SC2016,SC2329

set -euo pipefail

REAL_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="${REAL_REPO}/scripts/40-maintenance/backup_cloud_upload.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
fail=0

ok()    { echo "OK   $1"; }
ko()    { echo "FAIL $1"; fail=1; }
SHOW_ON_FAIL=""
check() {
    if eval "$2"; then ok "$1"; else ko "$1"; [[ -z "${SHOW_ON_FAIL}" ]] || { echo "     --- ${SHOW_ON_FAIL}:"; sed 's/^/       /' "${SHOW_ON_FAIL}" | tail -25; }; fi
}

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
# stem para "hace N horas"
stem_ago()  { printf 'backup_%s' "$(date -d "$1 hours ago" +%Y%m%d_%H%M%S)"; }
epoch_ago() { date -d "$1 hours ago" +%s; }

# mkpair DIR HORAS [local|offsite] → crea volcado + manifiesto válidos y escribe el stem
mkpair() {
    local dir="$1" hours="$2" style="${3:-local}" stem sha bytes iso extra
    stem="$(stem_ago "${hours}")"
    iso="$(date -Iseconds -d "${hours} hours ago")"
    printf 'volcado de %s\n' "${stem}" | gzip -c > "${dir}/${stem}.sql.gz"
    sha="$(sha256sum "${dir}/${stem}.sql.gz" | awk '{print $1}')"
    bytes="$(stat -c %s "${dir}/${stem}.sql.gz")"
    if [[ "${style}" == "local" ]]; then
        extra='{"verificacion":{"gzip":"ok","cabecera":"ok","tablas":["series"],"sha256":"ok"}}'
    else
        extra="$(jq -n --arg s "${sha}" '{origen_copia:"BACKUP_DIR", sha256_origen:$s}')"
    fi
    jq -n --arg b "${stem}.sql.gz" --arg sha "${sha}" --argjson n "${bytes}" --arg c "${iso}" --argjson x "${extra}" \
        '{schema:1, backup:$b, sha256:$sha, bytes:$n, created_at:$c, origin:"test", id:"t"} + $x' \
        > "${dir}/MANIFIESTO-${stem}.json"
    printf '%s' "${stem}"
}

# Recalcula sha256 y bytes del manifiesto a partir del volcado actual.
refresh_manifest() {
    local dir="$1" stem="$2" tmp
    tmp="$(mktemp)"
    jq --arg sha "$(sha256sum "${dir}/${stem}.sql.gz" | awk '{print $1}')" --argjson n "$(stat -c %s "${dir}/${stem}.sql.gz")" \
        '.sha256 = $sha | .bytes = $n' "${dir}/MANIFIESTO-${stem}.json" > "${tmp}"
    mv "${tmp}" "${dir}/MANIFIESTO-${stem}.json"
}

# ---------------------------------------------------------------------------
# Stubs (rclone simulado, systemctl, mountpoint)
# ---------------------------------------------------------------------------
BIN="${TMP}/bin"; mkdir -p "${BIN}"
cat > "${BIN}/rclone" <<'EOF'
#!/usr/bin/env bash
# rclone SIMULADO: registra la llamada y la lista exacta (--files-from-raw).
echo "rclone $*" >> "${CALLS}"
sub=""
for a in "$@"; do case "$a" in -*) ;; *) sub="$a"; break ;; esac; done
for a in "$@"; do
    case "$a" in --files-from-raw=*) echo "LIST[${sub}] $(tr '\n' ' ' < "${a#*=}")" >> "${CALLS}" ;; esac
done
case "${sub}" in
    config)     cat "${FAKE_CONFIG_DUMP}" ;;
    lsf)        rc="${FAKE_LSF_RC:-0}"; [[ "${rc}" -eq 0 ]] || exit "${rc}"; cat "${FAKE_LSF_OUT}" ;;
    copy)       exit "${FAKE_COPY_RC:-0}" ;;
    cryptcheck) exit "${FAKE_CRYPTCHECK_RC:-0}" ;;
    delete)     n=$(( $(cat "${FAKE_DELETE_COUNT}" 2>/dev/null || echo 0) + 1 )); echo "${n}" > "${FAKE_DELETE_COUNT}"
                [[ "${n}" -ne "${FAKE_DELETE_FAIL_ON:-0}" ]] || exit 7; exit 0 ;;
esac
exit 0
EOF
cat > "${BIN}/systemctl" <<'EOF'
#!/usr/bin/env bash
# `systemctl show --property=ActiveState --value UNIT`: estados consumidos de FAKE_BACKUP_STATES.
if [[ "$1" == "show" ]]; then
    if [[ -s "${FAKE_BACKUP_STATES:-/nonexistent}" ]]; then
        head -1 "${FAKE_BACKUP_STATES}"; sed -i 1d "${FAKE_BACKUP_STATES}"
    else
        echo inactive
    fi
fi
exit 0
EOF
cat > "${BIN}/mountpoint" <<'EOF'
#!/usr/bin/env bash
exit "${FAKE_MOUNTPOINT_RC:-0}"
EOF
chmod +x "${BIN}"/*

# ---------------------------------------------------------------------------
# Ejecución aislada
# ---------------------------------------------------------------------------
CASE_N=0
new_case() {
    CASE_N=$((CASE_N + 1))
    C="${TMP}/case${CASE_N}"
    CALLS="${C}/calls.log"
    mkdir -p "${C}/disk/zascarr/postgres" "${C}/zroot" "${C}/confi/configs/static" "${C}/other"
    ln -s "${REAL_REPO}/lib" "${C}/confi/lib"
    touch "${C}/zroot/.env"
    PG="${C}/disk/zascarr/postgres"
    printf 'PATH_BACKUP="%s"\n' "${C}/disk" > "${C}/confi/.env"
    cat > "${C}/confi/configs/static/cloud_uploads.json" <<EOF
{"jobs":[{"name":"ZascArr BD","origen":"${PG}","destino":"NubeCifrada:zascarr/postgres","retencion_dias":90,"max_borrados":10,"frescura_horas":48}]}
EOF
    : > "${C}/rc.conf"; chmod 600 "${C}/rc.conf"
    echo '{"NubeCifrada":{"type":"crypt"}}' > "${C}/config_dump.json"
    : > "${C}/lsf.out"
    : > "${CALLS}"
    rm -f "${C}/delete.count"
    FAKES=(FAKE_CONFIG_DUMP="${C}/config_dump.json" FAKE_LSF_OUT="${C}/lsf.out" FAKE_DELETE_COUNT="${C}/delete.count"
           FAKE_LSF_RC=0 FAKE_COPY_RC=0 FAKE_CRYPTCHECK_RC=0 FAKE_DELETE_FAIL_ON=0 FAKE_MOUNTPOINT_RC=0
           FAKE_BACKUP_STATES="${C}/states" ZASCARR_BACKUP_WAIT_SECONDS=0)
    : > "${C}/states"
}

# run_main [args…] — ejecuta main en un subshell. RC y ${C}/{calls,out}.log quedan para las aserciones.
# Antes de llamar, `FAKES+=(VAR=valor)` sobrescribe un doble (gana el último).
run_main() {
    : > "${CALLS}"
    RC=0
    (
        export PATH="${BIN}:${PATH}" CALLS
        export "${FAKES[@]}"
        export REPO_ROOT="${C}/confi" LOG_FILE="${C}/run.log" ZASCARR_ROOT="${C}/zroot"
        export RCLONE_UPLOAD_CONFIG="${C}/rc.conf" RCLONE_UPLOAD_DETAIL_LOG="${C}/detail.log"
        export CONFIRASPA_UPLOAD_LOCK_FILE="${C}/lock"
        # shellcheck source=/dev/null
        source "${SCRIPT}"
        validate_root() { :; }
        eval "$(declare -f config_is_private | sed '1s/^config_is_private/orig_config_is_private/')"
        config_is_private() { orig_config_is_private "$1" "$(id -u)"; }   # el test no corre como root necesariamente
        sleep() { echo "sleep $1" >> "${CALLS}"; }
        main "$@"
    ) > "${C}/out.log" 2>&1 || RC=$?
    SHOW_ON_FAIL="${C}/calls.log"
}

# run_fn CÓDIGO — ejecuta código con el script cargado (funciones puras).
run_fn() {
    (
        export PATH="${BIN}:${PATH}"
        export REPO_ROOT="${TMP}/fnrepo" LOG_FILE=/dev/null PATH_BACKUP="${TMP}"
        mkdir -p "${TMP}/fnrepo"; ln -sfn "${REAL_REPO}/lib" "${TMP}/fnrepo/lib"
        # shellcheck source=/dev/null
        source "${SCRIPT}"
        eval "$1"
    )
}

called()      { grep -qF -- "$1" "${CALLS}"; }
not_called()  { ! grep -qF -- "$1" "${CALLS}"; }
list_of()     { grep -F "LIST[$1]" "${CALLS}" | head -1 | sed 's/^LIST\[[a-z]*\] //; s/ $//'; }
out_has()     { grep -qE -- "$1" "${C}/out.log"; }
line_no()     { grep -nF -- "$1" "${CALLS}" | head -1 | cut -d: -f1; }

# =============================================================================
# A. FUNCIONES PURAS
# =============================================================================
echo "== A. funciones puras =="

check "stem_epoch: fecha válida"           '[[ "$(run_fn "stem_epoch backup_20261201_040000")" == "$(date -d "2026-12-01 04:00:00" +%s)" ]]'
check "stem_epoch: mes 13 -> falla"        '! run_fn "stem_epoch backup_20261301_040000" >/dev/null 2>&1'
check "stem_epoch: formato malo -> falla"  '! run_fn "stem_epoch backup_2026-12-01" >/dev/null 2>&1'

CF="${TMP}/cfg"; : > "${CF}"; chmod 600 "${CF}"
check "config_is_private: 600 y propietario esperado"  'run_fn "config_is_private ${CF} $(id -u)"'
check "config_is_private: propietario distinto -> no"  '! run_fn "config_is_private ${CF} 4242"'
chmod 400 "${CF}"
check "config_is_private: 400 vale"                    'run_fn "config_is_private ${CF} $(id -u)"'
chmod 644 "${CF}"
check "config_is_private: 644 -> no"                   '! run_fn "config_is_private ${CF} $(id -u)"'
chmod 600 "${CF}"; ln -sf "${CF}" "${TMP}/cfg.link"
check "config_is_private: enlace simbólico -> no"      '! run_fn "config_is_private ${TMP}/cfg.link $(id -u)"'
check "config_is_private: inexistente -> no"           '! run_fn "config_is_private ${TMP}/nada $(id -u)"'

# --- validate_pair ---
V="${TMP}/val"; mkdir -p "${V}"
vp() { run_fn "validate_pair ${V} $1 && echo VALID || echo \"INVALID: \${PAIR_REASON}\"" 2>&1 | tail -1; }

s="$(mkpair "${V}" 5 local)";   check "validate_pair: pareja local válida"                   '[[ "$(vp "${s}")" == "VALID" ]]'
s="$(mkpair "${V}" 6 offsite)"; check "validate_pair: pareja offsite válida (sin verificacion)" '[[ "$(vp "${s}")" == "VALID" ]]'
s="$(mkpair "${V}" 7)"; printf 'X' >> "${V}/${s}.sql.gz"
check "validate_pair: volcado alterado tras el manifiesto -> inválida" '[[ "$(vp "${s}")" == INVALID:* ]]'
s="$(mkpair "${V}" 8)"; head -c 20 "${V}/${s}.sql.gz" > "${V}/trunc" && mv "${V}/trunc" "${V}/${s}.sql.gz"; refresh_manifest "${V}" "${s}"
check "validate_pair: gzip truncado con manifiesto coherente -> inválida (gzip -t)" '[[ "$(vp "${s}")" == *gzip* ]]'
s="$(mkpair "${V}" 9)"; rm "${V}/MANIFIESTO-${s}.json"
check "validate_pair: sin manifiesto -> inválida"       '[[ "$(vp "${s}")" == *manifiesto* ]]'
s="$(mkpair "${V}" 10)"; jq '.backup = "otro.sql.gz"' "${V}/MANIFIESTO-${s}.json" > "${V}/m" && mv "${V}/m" "${V}/MANIFIESTO-${s}.json"
check "validate_pair: manifiesto de otro volcado -> inválida" '[[ "$(vp "${s}")" == INVALID:* ]]'
s="$(mkpair "${V}" 11)"; jq '.verificacion.sha256 = "fallo"' "${V}/MANIFIESTO-${s}.json" > "${V}/m" && mv "${V}/m" "${V}/MANIFIESTO-${s}.json"
check "validate_pair: verificacion no superada -> inválida"   '[[ "$(vp "${s}")" == INVALID:* ]]'
s="$(mkpair "${V}" 12 offsite)"; jq '.sha256_origen = ("0" * 64)' "${V}/MANIFIESTO-${s}.json" > "${V}/m" && mv "${V}/m" "${V}/MANIFIESTO-${s}.json"
check "validate_pair: sha256_origen distinto -> inválida"     '[[ "$(vp "${s}")" == INVALID:* ]]'
s="$(mkpair "${V}" 13)"; jq '.created_at = "no es una fecha"' "${V}/MANIFIESTO-${s}.json" > "${V}/m" && mv "${V}/m" "${V}/MANIFIESTO-${s}.json"
check "validate_pair: fecha ilegible -> inválida"             '[[ "$(vp "${s}")" == *fecha* ]]'

# --- select_retention_pairs ---
NOW=$(date +%s); RET=$((90 * 86400))
nm() { printf '%s.sql.gz MANIFIESTO-%s.json ' "$1" "$1"; }   # nombres de una pareja
cs() { printf 'backup_%s' "$(date -d "@$(( NOW - $1 * 86400 ))" +%Y%m%d_%H%M%S)"; }
S1="$(cs 200)"; S2="$(cs 120)"; S3="$(cs 100)"; S4="$(cs 95)"; S5="$(cs 91)"; S6="$(cs 80)"; S7="$(cs 1)"; S0="$(cs 300)"
ALL="$(nm "${S1}")$(nm "${S2}")$(nm "${S3}")$(nm "${S4}")$(nm "${S5}")$(nm "${S6}")$(nm "${S7}")"
sel() { run_fn "select_retention_pairs ${NOW} ${RET} $1 '$2' ${3}; printf '%s\n' \"\${RETENTION_PAIRS[@]:-}\" | tr '\n' ' '; echo \"|pend=\${RETENTION_PENDING}|orf=\${#RETENTION_ORPHANS[@]}\""; }

R="$(sel 10 "" "${ALL}")"
check "retención: borra las parejas caducadas, de más antigua a más reciente" '[[ "${R}" == "${S1} ${S2} ${S3} ${S4} ${S5} |pend=0|orf=0" ]]'
check "retención: nunca la pareja más reciente ni las que están dentro del plazo" '[[ "${R}" != *"${S6}"* && "${R}" != *"${S7}"* ]]'
R="$(sel 4 "" "${ALL}")"
check "retención: el tope de ficheros recorta por PAREJAS (4 ficheros = 2 parejas) y cuenta las pendientes" '[[ "${R}" == "${S1} ${S2} |pend=3|orf=0" ]]'
R="$(sel 3 "" "${ALL}")"
check "retención: tope impar -> 1 pareja, nunca una pareja partida" '[[ "${R}" == "${S1} |pend=4|orf=0" ]]'
R="$(sel 10 "${S2} ${S4}" "${ALL}")"
check "retención: las parejas protegidas no se borran"  '[[ "${R}" == "${S1} ${S3} ${S5} |pend=0|orf=0" ]]'
R="$(sel 10 "" "$(nm "${S1}")$(nm "${S2}")")"
check "retención: la pareja completa más reciente se conserva aunque sea caducada" '[[ "${R}" == "${S1} |pend=0|orf=0" ]]'
R="$(sel 10 "" "$(nm "${S1}")${S2}.sql.gz $(nm "${S7}")")"
check "retención: una pareja incompleta (volcado sin manifiesto) no se borra, se avisa" '[[ "${R}" == "${S1} |pend=0|orf=1" ]]'
R="$(sel 10 "" "$(nm "${S1}")MANIFIESTO-${S0}.json $(nm "${S7}")")"
check "retención: un manifiesto suelto no se borra, se avisa" '[[ "${R}" == "${S1} |pend=0|orf=1" ]]'
R="$(sel 10 "" "$(nm "${S7}")otro.txt ")"
check "retención: nombres ajenos se ignoran"                  '[[ "${R}" == " |pend=0|orf=0" ]]'

# =============================================================================
# B. FLUJO COMPLETO CON RCLONE SIMULADO
# =============================================================================
echo "== B. flujo completo (rclone simulado) =="

# B1. ZascArr no instalado
new_case; rm "${C}/zroot/.env"; run_main
check "sin ZascArr: rc=0 y no toca rclone"          '[[ $RC -eq 0 ]] && not_called "rclone"'

# B2. Caso completo: válidas + corrupta + huérfano + vieja
new_case
P1="$(mkpair "${PG}" 30 offsite)"; P2="$(mkpair "${PG}" 6 offsite)"
BAD="$(mkpair "${PG}" 3 offsite)"; printf 'X' >> "${PG}/${BAD}.sql.gz"                 # corrupta: alterada tras el manifiesto
ORF="$(mkpair "${PG}" 2 offsite)"; rm "${PG}/MANIFIESTO-${ORF}.json"                    # huérfano: volcado sin manifiesto
OUT_RET="$(mkpair "${PG}" 2400 offsite)"                                                # válida pero fuera de la retención de la nube
O1="$(cs 200)"; O2="$(cs 120)"; CLOUD_ORF="$(cs 150)"
{ nm "${O1}"; nm "${O2}"; nm "${P1}"; nm "${P2}"; printf '%s.sql.gz ' "${CLOUD_ORF}"; } | tr ' ' '\n' | sed '/^$/d' > "${C}/lsf.out"
run_main
check "completo: rc=0"                                                   '[[ $RC -eq 0 ]]'
EXPECT="${P1}.sql.gz MANIFIESTO-${P1}.json ${P2}.sql.gz MANIFIESTO-${P2}.json"
check "completo: copy recibe SOLO las dos parejas válidas (lista exacta)" '[[ "$(list_of copy)" == "${EXPECT}" ]]'
check "completo: la pareja corrupta NO se sube"                          '! list_of copy | grep -q "${BAD}"'
check "completo: el volcado huérfano NO se sube"                         '! list_of copy | grep -q "${ORF}"'
check "completo: la válida fuera de retención NO se sube"                '! list_of copy | grep -q "${OUT_RET}"'
check "completo: cryptcheck usa LA MISMA lista que copy"                 '[[ "$(list_of cryptcheck)" == "$(list_of copy)" ]]'
check "completo: cryptcheck con --one-way"                               'called "--one-way"'
check "completo: copy con --immutable"                                   'grep -F "rclone copy" "${CALLS}" | grep -q -- "--immutable"'
check "completo: nunca sync"                                             '! grep -qE "rclone .*sync" "${CALLS}"'
check "completo: copy -> cryptcheck -> lsf -> delete, en ese orden"      '[[ $(line_no "rclone copy") -lt $(line_no "rclone cryptcheck") && $(line_no "rclone cryptcheck") -lt $(line_no "rclone lsf") && $(line_no "rclone lsf") -lt $(line_no "rclone delete") ]]'
check "completo: se avisa de la corrupta y del huérfano"                 'out_has "${BAD}" && out_has "${ORF}"'
check "completo: borra primero los manifiestos y luego los volcados, solo de las parejas caducadas" \
      '[[ "$(list_of delete)" == "MANIFIESTO-${O1}.json MANIFIESTO-${O2}.json" ]] && [[ "$(grep -F "LIST[delete]" "${CALLS}" | sed -n 2p | sed "s/^LIST\[delete\] //; s/ \$//")" == "${O1}.sql.gz ${O2}.sql.gz" ]]'
check "completo: --max-delete = nº de ficheros de cada borrado"          '[[ "$(grep -c -- "--max-delete=2" "${CALLS}")" -eq 2 ]]'
check "completo: el fichero suelto de la nube NO se borra, se avisa"     '! grep -q "LIST\[delete\].*${CLOUD_ORF}" "${CALLS}" && out_has "${CLOUD_ORF}"'
check "completo: nunca se borra una pareja recién subida"                '! grep -q "LIST\[delete\].*${P1}" "${CALLS}" && ! grep -q "LIST\[delete\].*${P2}" "${CALLS}"'
check "completo: la configuración y las contraseñas no se registran"     '! grep -qiE "password|secret|token" "${C}/out.log" "${C}/run.log"'

# B3. cryptcheck falla -> ni siquiera se lista, nada se borra
new_case; mkpair "${PG}" 5 offsite >/dev/null; nm "$(cs 200)" | tr ' ' '\n' | sed '/^$/d' > "${C}/lsf.out"
FAKES+=(FAKE_CRYPTCHECK_RC=1); run_main
check "cryptcheck falla: rc≠0"                    '[[ $RC -ne 0 ]]'
check "cryptcheck falla: no se borra NADA"        'called "rclone cryptcheck" && not_called "rclone delete"'
check "cryptcheck falla: ni se consulta la nube para la retención" 'not_called "rclone lsf"'
check "cryptcheck falla: se explica en el log"    'out_has "cryptcheck"'

# B4. copy falla
new_case; mkpair "${PG}" 5 offsite >/dev/null; FAKES+=(FAKE_COPY_RC=1); run_main
check "copy falla: rc≠0, sin cryptcheck ni borrado" '[[ $RC -ne 0 ]] && not_called "rclone cryptcheck" && not_called "rclone delete"'

# B5. sin pareja válida y reciente
new_case; mkpair "${PG}" 72 offsite >/dev/null; B="$(mkpair "${PG}" 2 offsite)"; printf 'X' >> "${PG}/${B}.sql.gz"; run_main
check "sin pareja fresca válida: rc≠0 y no sube ni borra" '[[ $RC -ne 0 ]] && not_called "rclone copy" && not_called "rclone delete"'
new_case; run_main
check "directorio vacío: rc≠0 y no sube ni borra"         '[[ $RC -ne 0 ]] && not_called "rclone copy" && not_called "rclone delete"'

# B6. la copia diaria de ZascArr sigue en curso
new_case; mkpair "${PG}" 5 offsite >/dev/null; printf 'activating\nactivating\n' > "${C}/states"; run_main
check "copia de ZascArr en curso y sin margen: rc≠0, no sube" '[[ $RC -ne 0 ]] && not_called "rclone copy" && out_has "sigue en curso"'
new_case; mkpair "${PG}" 5 offsite >/dev/null; printf 'activating\ninactive\n' > "${C}/states"; FAKES+=(ZASCARR_BACKUP_WAIT_SECONDS=60); run_main
check "copia de ZascArr en curso: espera a que termine y sube" '[[ $RC -eq 0 ]] && called "sleep 15" && called "rclone copy"'

# B7. configuración
new_case; mkpair "${PG}" 5 offsite >/dev/null; echo '{"NubeCifrada":{"type":"drive"}}' > "${C}/config_dump.json"; run_main
check "remote que no es crypt: rc≠0, nada sale en claro" '[[ $RC -ne 0 ]] && not_called "rclone copy" && out_has "no es de tipo crypt"'
new_case; mkpair "${PG}" 5 offsite >/dev/null; echo '{}' > "${C}/config_dump.json"; run_main
check "remote inexistente en la configuración: rc≠0"     '[[ $RC -ne 0 ]] && not_called "rclone copy"'
new_case; mkpair "${PG}" 5 offsite >/dev/null; chmod 644 "${C}/rc.conf"; run_main
check "configuración con modo 644: rc≠0 sin llamar a rclone" '[[ $RC -ne 0 ]] && not_called "rclone"'
new_case; mkpair "${PG}" 5 offsite >/dev/null; rm "${C}/rc.conf"; run_main
check "sin configuración de rclone: rc≠0 y explica cómo crearla" '[[ $RC -ne 0 ]] && not_called "rclone" && out_has "rclone config --config"'
new_case; mkpair "${PG}" 5 offsite >/dev/null; FAKES+=(FAKE_MOUNTPOINT_RC=1); run_main
check "disco de copias sin montar: rc≠0 sin llamar a rclone" '[[ $RC -ne 0 ]] && not_called "rclone"'

# B8. validación del job
new_case; mkpair "${PG}" 5 offsite >/dev/null
sed -i 's|NubeCifrada:zascarr/postgres|NubeCifrada:|' "${C}/confi/configs/static/cloud_uploads.json"; run_main
check "destino = raíz del remote: rc≠0"                   '[[ $RC -ne 0 ]] && not_called "rclone copy"'
new_case; mkpair "${PG}" 5 offsite >/dev/null
sed -i 's|NubeCifrada:zascarr/postgres|NubeCifrada:zascarr/../x|' "${C}/confi/configs/static/cloud_uploads.json"; run_main
check "destino con '..': rc≠0"                            '[[ $RC -ne 0 ]] && not_called "rclone copy"'
new_case; mkpair "${C}/other" 5 offsite >/dev/null
sed -i "s|${PG}|${C}/other|" "${C}/confi/configs/static/cloud_uploads.json"; run_main
check "origen fuera de PATH_BACKUP: rc≠0"                 '[[ $RC -ne 0 ]] && not_called "rclone copy"'
new_case; mkpair "${PG}" 5 offsite >/dev/null
ln -s "${C}/other" "${C}/disk/enlace"; sed -i "s|${PG}|${C}/disk/enlace|" "${C}/confi/configs/static/cloud_uploads.json"; run_main
check "origen que es un enlace a fuera de PATH_BACKUP: rc≠0" '[[ $RC -ne 0 ]] && not_called "rclone copy"'
new_case; mkpair "${PG}" 5 offsite >/dev/null
sed -i 's|"retencion_dias":90|"retencion_dias":1|' "${C}/confi/configs/static/cloud_uploads.json"; run_main
check "retención de 1 día (demasiado corta): rc≠0"        '[[ $RC -ne 0 ]] && not_called "rclone copy"'
new_case; mkpair "${PG}" 5 offsite >/dev/null
sed -i 's|"max_borrados":10|"max_borrados":"diez"|' "${C}/confi/configs/static/cloud_uploads.json"; run_main
check "JSON con tipo inesperado: rc≠0"                    '[[ $RC -ne 0 ]] && not_called "rclone"'

# B9. dry-run
new_case; mkpair "${PG}" 5 offsite >/dev/null; nm "$(cs 200)" | tr ' ' '\n' | sed '/^$/d' > "${C}/lsf.out"; run_main --dry-run
check "dry-run: rc=0"                                     '[[ $RC -eq 0 ]]'
check "dry-run: no sube, no verifica, no borra"           'not_called "rclone copy" && not_called "rclone cryptcheck" && not_called "rclone delete"'
check "dry-run: sí consulta (solo lectura) y lo anuncia"  'called "rclone lsf" && out_has "DRY-RUN"'
new_case; mkpair "${PG}" 5 offsite >/dev/null; FAKES+=(FAKE_LSF_RC=3); run_main --dry-run
check "dry-run: destino que aún no existe -> rc=0"        '[[ $RC -eq 0 ]]'

# B10. retención: tope, fallos
new_case; mkpair "${PG}" 5 offsite >/dev/null
sed -i 's|"max_borrados":10|"max_borrados":2|' "${C}/confi/configs/static/cloud_uploads.json"
{ nm "$(cs 200)"; nm "$(cs 150)"; nm "$(cs 120)"; } | tr ' ' '\n' | sed '/^$/d' > "${C}/lsf.out"; run_main
check "tope de 2 ficheros: borra 1 pareja (la más antigua) con --max-delete=1" \
      '[[ $RC -eq 0 && "$(list_of delete)" == "MANIFIESTO-$(cs 200).json" ]] && called "--max-delete=1"'
new_case; mkpair "${PG}" 5 offsite >/dev/null
sed -i 's|"max_borrados":10|"max_borrados":0|' "${C}/confi/configs/static/cloud_uploads.json"; nm "$(cs 200)" | tr ' ' '\n' | sed '/^$/d' > "${C}/lsf.out"; run_main
check "max_borrados=0: sube y verifica, pero no consulta ni borra" '[[ $RC -eq 0 ]] && called "rclone cryptcheck" && not_called "rclone lsf" && not_called "rclone delete"'
new_case; mkpair "${PG}" 5 offsite >/dev/null; FAKES+=(FAKE_LSF_RC=5); run_main
check "no se puede listar la nube: rc≠0 y no borra"       '[[ $RC -ne 0 ]] && not_called "rclone delete"'
new_case; PN="$(mkpair "${PG}" 5 offsite)"; { nm "$(cs 200)"; nm "${PN}"; } | tr ' ' '\n' | sed '/^$/d' > "${C}/lsf.out"; FAKES+=(FAKE_DELETE_FAIL_ON=1); run_main
check "falla el borrado de manifiestos: rc≠0 y NO se borran los volcados" '[[ $RC -ne 0 ]] && [[ "$(grep -c "rclone delete" "${CALLS}")" -eq 1 ]]'

# =============================================================================
# C. RCLONE REAL SOBRE UN REMOTE CRYPT LOCAL
# =============================================================================
echo "== C. rclone real (crypt local) =="
if ! command -v rclone >/dev/null 2>&1; then
    echo "SKIP rclone no está instalado: se omite la sección C"
else
    new_case
    CLOUD="${C}/cloud"; mkdir -p "${CLOUD}"
    PASS1="$(rclone obscure 'clave-de-prueba-1')"; PASS2="$(rclone obscure 'sal-de-prueba-2')"
    cat > "${C}/rc.conf" <<EOF
[NubeCifrada]
type = crypt
remote = ${CLOUD}
filename_encryption = standard
directory_name_encryption = true
password = ${PASS1}
password2 = ${PASS2}
EOF
    chmod 600 "${C}/rc.conf"
    RCB="${TMP}/realbin"; mkdir -p "${RCB}"; cp "${BIN}/systemctl" "${BIN}/mountpoint" "${RCB}/"   # rclone: el real
    cloud_ls()  { rclone lsf --config="${C}/rc.conf" --files-only NubeCifrada:zascarr/postgres 2>/dev/null | sort | tr '\n' ' ' | sed 's/ $//'; }
    run_real() {
        : > "${CALLS}"; RC=0
        (
            export PATH="${RCB}:${PATH}" CALLS
            export "${FAKES[@]}"
            export REPO_ROOT="${C}/confi" LOG_FILE="${C}/run.log" ZASCARR_ROOT="${C}/zroot"
            export RCLONE_UPLOAD_CONFIG="${C}/rc.conf" RCLONE_UPLOAD_DETAIL_LOG="${C}/detail.log"
            export CONFIRASPA_UPLOAD_LOCK_FILE="${C}/lock"
            # shellcheck source=/dev/null
            source "${SCRIPT}"
            validate_root() { :; }
            eval "$(declare -f config_is_private | sed '1s/^config_is_private/orig_config_is_private/')"
            config_is_private() { orig_config_is_private "$1" "$(id -u)"; }
            main "$@"
        ) > "${C}/out.log" 2>&1 || RC=$?
        SHOW_ON_FAIL="${C}/out.log"
    }
    # Pareja "vieja" ya en la nube (la retención la tiene que borrar) y otra más.
    seed_cloud() {  # stem…
        local st d="${C}/seed"; mkdir -p "${d}"
        for st in "$@"; do
            printf 'viejo %s\n' "${st}" > "${d}/${st}.sql.gz"; printf '{"viejo":true}\n' > "${d}/MANIFIESTO-${st}.json"
        done
        rclone copy --config="${C}/rc.conf" "${d}" NubeCifrada:zascarr/postgres
        rm -rf "${d}"
    }

    # --- C1. camino feliz + idempotencia ---
    OLD1="$(cs 200)"; OLD2="$(cs 120)"
    seed_cloud "${OLD1}" "${OLD2}"
    P1="$(mkpair "${PG}" 30 offsite)"; P2="$(mkpair "${PG}" 6 offsite)"
    BAD="$(mkpair "${PG}" 3 offsite)"; printf 'X' >> "${PG}/${BAD}.sql.gz"
    ORF="$(mkpair "${PG}" 2 offsite)"; rm "${PG}/MANIFIESTO-${ORF}.json"
    run_real
    check "real: rc=0"                                          '[[ $RC -eq 0 ]]'
    check "real: en la nube solo están las dos parejas válidas (las viejas, borradas)" \
          '[[ "$(cloud_ls)" == "$(printf "%s\n" "MANIFIESTO-${P1}.json" "MANIFIESTO-${P2}.json" "${P1}.sql.gz" "${P2}.sql.gz" | sort | tr "\n" " " | sed "s/ \$//")" ]]'
    check "real: la corrupta y el huérfano NO están en la nube" '! cloud_ls | grep -q "${BAD}" && ! cloud_ls | grep -q "${ORF}"'
    check "real: lo subido está CIFRADO (ningún nombre en claro en disco)" '! find "${CLOUD}" -type f | grep -q "backup_\|MANIFIESTO"'
    check "real: las contraseñas no salen en los logs"          '! grep -qF -e "${PASS1}" -e "${PASS2}" -e clave-de-prueba -e sal-de-prueba "${C}/out.log" "${C}/run.log" "${C}/detail.log" 2>/dev/null'
    BEFORE="$(cloud_ls)"
    run_real
    check "real: segunda ejecución idéntica: rc=0 y la nube no cambia (idempotente, --immutable)" '[[ $RC -eq 0 && "$(cloud_ls)" == "${BEFORE}" ]]'

    # --- C2. cryptcheck detecta lo que copy da por bueno -> no se borra nada ---
    new_case
    CLOUD="${C}/cloud"; mkdir -p "${CLOUD}"
    cat > "${C}/rc.conf" <<EOF
[NubeCifrada]
type = crypt
remote = ${CLOUD}
filename_encryption = standard
directory_name_encryption = true
password = ${PASS1}
password2 = ${PASS2}
EOF
    chmod 600 "${C}/rc.conf"
    OLD1="$(cs 200)"; seed_cloud "${OLD1}"
    P2="$(mkpair "${PG}" 6 offsite)"
    # Fichero alterado en la nube: mismo nombre, mismo tamaño y misma fecha que el original.
    # `rclone copy` lo da por subido (no compara contenido); solo cryptcheck lo detecta.
    T="${C}/tamper"; mkdir -p "${T}"
    head -c "$(stat -c %s "${PG}/${P2}.sql.gz")" /dev/zero > "${T}/${P2}.sql.gz"; touch -r "${PG}/${P2}.sql.gz" "${T}/${P2}.sql.gz"
    cp -p "${PG}/MANIFIESTO-${P2}.json" "${T}/"
    rclone copy --config="${C}/rc.conf" "${T}" NubeCifrada:zascarr/postgres
    BEFORE="$(cloud_ls)"
    run_real
    check "real: cryptcheck detecta el fichero alterado: rc≠0"            '[[ $RC -ne 0 ]]'
    check "real: y NO borra nada (la pareja vieja sigue en la nube)"      '[[ "$(cloud_ls)" == "${BEFORE}" ]] && cloud_ls | grep -q "${OLD1}"'
    check "real: el log lo explica"                                       'out_has "cryptcheck"'
fi

echo ""
# =============================================================================
# D. ESTÁTICO
# =============================================================================
echo "== D. estático =="
check "el script nunca usa rclone sync"                      '! grep -qE "^[^#]*rclone[^#]*\bsync\b" "${SCRIPT}"'
check "el script usa listas exactas (--files-from-raw)"      'grep -q -- "--files-from-raw" "${SCRIPT}"'
check "el script no usa ufw ni curl|sh"                      '! grep -qE "^[^#]*(\bufw\b|curl[^#]*\| *(ba)?sh)" "${SCRIPT}"'
check "cloud_uploads.json es JSON válido y solo tiene ZascArr" 'jq -e ".jobs | length == 1 and .[0].name == \"ZascArr BD\"" "${REAL_REPO}/configs/static/cloud_uploads.json" >/dev/null'
check "el destino del JSON apunta a un remote, no a la raíz" 'jq -e ".jobs[0].destino | test(\"^[A-Za-z0-9_]+:[^/]\")" "${REAL_REPO}/configs/static/cloud_uploads.json" >/dev/null'
check "cron: subida diaria a las 04:45, tras la copia de ZascArr" 'grep -qE "^45 4 \* \* \* \\$\{CONFIRASPA_ROOT\}/scripts/40-maintenance/backup_cloud_upload\.sh" "${REAL_REPO}/configs/static/crontabs.txt"'

echo ""
if [[ "${fail}" -eq 0 ]]; then
    echo "PASS: todos los asserts."
else
    echo "FAIL: hay asserts en rojo."
fi
exit "${fail}"
