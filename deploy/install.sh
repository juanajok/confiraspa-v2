#!/usr/bin/env bash
# Instalación independiente del aprovisionamiento de Confiraspa.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
dest=/opt/confitura
config=/etc/confitura
units=/etc/systemd/system
command=/usr/local/bin/confitura
modules=(src/confitura/{__init__,__main__,account,apply,apps,backup,catalog,client,executor,formatting,jobs,mounts,release,server,settings,storage,system,transmission,update,wizard}.py src/confitura/VERSION)
services=(deploy/confitura.service deploy/confitura-executor.{service,socket} deploy/confitura-{format,app,backup,backup-daily,update,trash}.service deploy/confitura-{backup-daily,trash}.timer)
files=("${modules[@]}" web/{panel.html,horizonte.css,panel.css,panel.js} "${services[@]}" deploy/confitura deploy/confitura.conf deploy/52confitura-parches forge/catalog.json)
for file in "${files[@]}"; do
    [[ -s "$file" ]] || { printf 'Falta %s\n' "$file" >&2; exit 1; }
done
if [[ ${1:-} == --dry-run ]]; then
    printf 'Confitura %s\n' "$(<src/confitura/VERSION)"
    printf 'Simulación sin cambios. Se instalarían python3-aiohttp, openssl, iproute2, curl, fdisk, rsync y unattended-upgrades si faltan.\n'
    printf 'Cuenta de sistema confitura-panel. Panel en %s, certificado en %s y unidades confitura, confitura-executor, confitura-format, confitura-app, confitura-backup, confitura-update y confitura-trash en %s. HTTPS IPv4 en 8443.\n' "$dest" "$config" "$units"
    printf 'Se activarían los parches de seguridad automáticos de Debian, sin reinicios automáticos.\n'
    printf 'Ejecutor root que solo aplica los ajustes, montajes, formateos, instalaciones y copias autorizados. Orden de terminal en %s.\n' "$command"
    exit 0
fi
# confitura-update.service usa --actualizar. Ya tiene el bloqueo, y necesita saber solo si ha ido bien.
update=0
if [[ $# == 1 && $1 == --actualizar ]]; then update=1; shift; fi
[[ $# == 0 && $EUID == 0 ]] || { printf 'Uso: sudo bash deploy/install.sh\n' >&2; exit 1; }
[[ -d /run/systemd/system && -f /etc/debian_version ]] || { printf 'Se necesita Raspberry Pi OS con systemd.\n' >&2; exit 1; }
if [[ ! -r /proc/device-tree/model ]] || ! grep -aq 'Raspberry Pi' /proc/device-tree/model; then
    printf 'No se ha detectado una Raspberry Pi.\n' >&2; exit 1
fi
updates=/var/lib/confitura-update
wait=0
# SECURITY: cualquier usuario puede crear nombres en /run/lock. Se retira lo que no sea de root.
for lock in /run/lock/confitura_install.lock /run/lock/confiraspa_install.lock; do
    if [[ -L $lock || ( -e $lock && ( ! -f $lock || $(stat -c %u "$lock") != 0 ) ) ]]; then rm -rf -- "$lock"; fi
    if [[ -e $lock ]]; then chmod 0600 "$lock"; fi
done
if (( ! update )); then
    # Durante una actualización sana también hay una marca. Recuperar entonces la estropearía.
    for unit in confitura-update confitura-recover; do
        case $(systemctl show -p ActiveState --value "$unit.service") in
            inactive | failed) ;;
            *) printf 'Hay una actualización de Confitura en curso. Espera a que termine.\n' >&2; exit 1 ;;
        esac
    done
fi
if (( ! update )) && [[ -f $updates/pending.json && -f $updates/recover.py ]]; then
    printf 'Hay una actualización a medias. Se recupera antes la versión anterior.\n'
    python3 -I "$updates/recover.py" recover ||
        printf 'No se ha podido recuperar. Se instala esta versión encima.\n' >&2
    wait=60 # El ejecutor que acaba de arrancar puede estar cerrando ese trabajo.
fi
if (( ! update )); then
    # El ejecutor toma el mismo bloqueo. Solo root puede abrirlo.
    previous_umask=$(umask)
    umask 077
    exec 9>/run/lock/confitura_install.lock
    umask "$previous_umask"
    flock -w "$wait" 9 || { printf 'Hay otra instalación o un trabajo de Confitura en curso.\n' >&2; exit 1; }
fi
if [[ ! -f $config/managed ]] && [[ -e $dest || -e $config || -e $units/confitura.service || -e /var/lib/confitura ]]; then
    printf 'Ya existen rutas de Confitura sin marca de instalación. Se cancela.\n' >&2
    exit 1
fi
if [[ -e $command ]] && ! grep -q '^# Terminal de Confitura$' "$command"; then
    printf 'Ya existe otra orden en %s. Se cancela.\n' "$command" >&2
    exit 1
fi
if ! python3 -I -c 'import aiohttp, sys; assert sys.version_info >= (3, 9)' 2>/dev/null ||
    ! command -v openssl >/dev/null || ! command -v ip >/dev/null || ! command -v curl >/dev/null ||
    ! command -v sfdisk >/dev/null || ! command -v rsync >/dev/null ||
    ! command -v unattended-upgrade >/dev/null; then
    # Las actualizaciones automáticas pueden tener ocupado APT: se espera.
    apt-get -o DPkg::Lock::Timeout=300 update
    apt-get -o DPkg::Lock::Timeout=300 install -y --no-install-recommends \
        python3-aiohttp openssl curl iproute2 fdisk rsync unattended-upgrades
fi
python3 -I -c 'import aiohttp, sys; assert sys.version_info >= (3, 9)'
if [[ ! -f $config/managed ]]; then
    python3 -I -c 'import socket
with socket.socket() as sock:
    sock.bind(("0.0.0.0", 8443))' || { printf 'Puerto 8443 no disponible.\n' >&2; exit 1; }
fi
# La imagen Lite puede carecer de resolución de usuarios dinámicos para D-Bus.
if [[ ! -f $config/panel-user ]]; then
    if getent passwd confitura-panel >/dev/null || getent group confitura-panel >/dev/null; then
        printf 'Ya existe una cuenta o grupo confitura-panel sin marca de instalación.\n' >&2
        exit 1
    fi
fi
install -d -m 0700 "$config"
touch "$config/managed"
systemd-sysusers - <<'USERS'
u confitura-panel - "Panel Confitura" /nonexistent /usr/sbin/nologin
USERS
touch "$config/panel-user"
install -d -m 0755 "$dest" "$dest/confitura" "$dest/web"
install -m 0644 "${modules[@]}" forge/catalog.json "$dest/confitura/"
# SECURITY: la clave pública con la que se comprueban las versiones nuevas. Sin ella no se actualiza.
if [[ -s deploy/release.pem ]]; then install -m 0644 deploy/release.pem "$dest/confitura/"; fi
install -m 0644 web/{panel.html,horizonte.css,panel.css,panel.js} "$dest/web/"
install -m 0644 "${services[@]}" "$units/"
install -m 0755 deploy/confitura "$command"
install -d -m 0755 /etc/tmpfiles.d
install -m 0644 deploy/confitura.conf /etc/tmpfiles.d/
systemd-tmpfiles --create /etc/tmpfiles.d/confitura.conf
# SECURITY: parches de Debian cada día. Un archivo posterior, como 99local, manda sobre este.
install -m 0644 deploy/52confitura-parches /etc/apt/apt.conf.d/
systemctl enable --now apt-daily.timer apt-daily-upgrade.timer
umask 077
if [[ ! -s $config/key.pem ]]; then
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out "$config/key.pem"
fi
ip=$(hostname -I | awk '{for(i=1;i<=NF;i++) if ($i ~ /^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)/) {print $i;exit}}')
san="IP:127.0.0.1"
if [[ -n $ip ]]; then san+=",IP:$ip"; fi
previous_san=""
if [[ -f $config/san ]]; then previous_san=$(<"$config/san"); fi
margin=604800
if (( update )); then
    # Al actualizar, la huella que ya se comprobó no cambia mientras el certificado valga.
    san=$previous_san
    margin=0
fi
if ! openssl x509 -in "$config/cert.pem" -checkend "$margin" -noout >/dev/null 2>&1 ||
    [[ $previous_san != "$san" ]]; then
    openssl req -new -x509 -days 365 -key "$config/key.pem" -subj /CN=Confitura \
        -addext "subjectAltName=$san" -out "$config/cert.pem"
    printf '%s\n' "$san" > "$config/san"
fi
if (( ! update )) || [[ ! -s $config/pair.json ]]; then
    code=$(cd "$dest" && python3 -BsE -m confitura.account "$config/pair.json")
fi
if (( ! update )); then
    # Una instalación a mano sustituye a la actualización que quedó a medias. Sin esto, al
    # reiniciar se volvería a la versión anterior. SECURITY: la copia incluye las claves.
    rm -f "$updates/pending.json" "$units/confitura-recover.service" \
        "$units/multi-user.target.wants/confitura-recover.service"
    rm -rf "$updates/previous" "$updates/new" "$updates/download" "${dest%/*}"/.confitura.confitura \
        "${config%/*}"/.confitura.confitura /var/lib/confitura/.admin.sqlite*.confitura \
        /var/lib/confitura-executor/.jobs.sqlite*.confitura
fi
(cd "$dest" && python3 -BsE -c 'from confitura.apps import refresh; refresh()')
systemctl daemon-reload
systemctl enable confitura.service confitura-executor.service confitura-executor.socket
systemctl enable --now confitura-trash.timer
# systemd no reinicia un socket mientras su servicio lo usa. El bloqueo garantiza
# que no hay ningún trabajo en marcha.
systemctl stop confitura-executor.service confitura-executor.socket
systemctl start confitura-executor.socket
systemctl start confitura-executor.service
systemctl restart confitura.service
# systemd inicia Python antes de que el panel acepte conexiones TLS.
if ! status=$(curl --noproxy '*' -fs --retry 60 --retry-connrefused --retry-delay 1 --retry-max-time 90 --max-time 10 \
    --cacert "$config/cert.pem" https://127.0.0.1:8443/api/v1/auth/session); then
    printf 'El panel no respondió por HTTPS. Revisa sudo journalctl -u confitura.service -n 50\n' >&2
    exit 1
fi
if (( update )); then exit 0; fi  # SECURITY: el código de alta no debe llegar al diario.
setup=$(python3 -I -c 'import json,sys; print(json.load(sys.stdin)["setup"])' <<<"$status")
if [[ -n $ip ]]; then
    printf '\nConfitura está listo. Desde otro equipo de tu red abre\n\n    https://%s:8443/\n\n' "$ip"
    cat <<'AYUDA'
El navegador avisará de que la conexión no es privada. Es lo esperado: el
certificado lo ha creado esta Raspberry y el navegador aún no lo conoce.

  1. Antes de aceptar, abre los detalles del certificado desde el propio aviso
     o desde el icono junto a la dirección.
  2. Compara su huella SHA-256 con la de abajo. Da igual si aparece en
     minúsculas o sin los dos puntos. Si no coincide, cierra la página.
  3. Si coincide, continúa:
       Chrome o Edge   Configuración avanzada > Acceder a la dirección
       Firefox         Avanzado > Aceptar el riesgo y continuar
       Safari          Mostrar detalles > Visitar este sitio web

AYUDA
else
    # No es un fallo de instalación: el panel responde, pero solo dentro de la Raspberry.
    cat >&2 <<'AYUDA'

ATENCIÓN: Confitura está instalado, pero todavía no puedes abrirlo desde otro equipo.
La Raspberry no tiene una dirección de tu red. Conecta el cable o el wifi y repite

    sudo bash deploy/install.sh

Mientras tanto solo se puede abrir en la propia Raspberry: https://127.0.0.1:8443/

AYUDA
fi
openssl x509 -in "$config/cert.pem" -noout -fingerprint -sha256
if [[ $setup == True ]]; then
    printf '\nCódigo de alta válido 15 minutos: %s\n' "$code"
    printf 'Si caduca, pide otro con: sudo confitura restablecer\n'
else
    printf '\nSe conserva la cuenta existente. Vuelve a iniciar sesión.\n'
    printf 'Si has olvidado la contraseña: sudo confitura restablecer\n'
fi
