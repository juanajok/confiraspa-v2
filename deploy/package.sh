#!/usr/bin/env bash
# Prepara el paquete firmado de una versión. No publica nada.
set -euo pipefail
[[ $# == 2 && -r ${1:-} && -d ${2:-} ]] || {
    printf 'Uso: bash deploy/package.sh CLAVE_PRIVADA.pem CARPETA_DE_SALIDA\n' >&2; exit 1; }
key=$(realpath "$1")
output=$(realpath "$2")
cd "$(dirname "${BASH_SOURCE[0]}")/.."
version=$(<src/confitura/VERSION)
number='(0|[1-9][0-9]{0,3})' # Como VERSION en release.py: otra forma no la ofrecería ninguna Raspberry.
[[ $version =~ ^$number\.$number\.$number(-(alpha|beta|rc)\.[1-9][0-9]{0,3})?$ ]] || { printf 'Versión no válida en src/confitura/VERSION\n' >&2; exit 1; }
content=(LICENSE deploy web forge/catalog.json src/confitura)
[[ -s deploy/release.pem ]] || { printf 'Falta deploy/release.pem, la clave pública. Consulta docs/publicar.md\n' >&2; exit 1; }
# SECURITY: con otra clave, las Raspberry instaladas rechazarían el paquete y las siguientes.
if [[ $(openssl pkey -in "$key" -pubout) != "$(openssl pkey -pubin -in deploy/release.pem -pubout)" ]]; then
    printf 'La clave privada no corresponde a deploy/release.pem\n' >&2
    exit 1
fi
epoch=${SOURCE_DATE_EPOCH:-0}
if [[ -e .git ]]; then
    if [[ -n $(git status --porcelain -- "${content[@]}") ]]; then
        printf 'Hay cambios sin confirmar. El paquete debe salir de un commit.\n' >&2
        exit 1
    fi
    epoch=$(git log -1 --format=%ct)
fi
name=confitura-$version
package=$output/$name.tar.gz
[[ ! -e $package ]] || { printf 'Ya existe %s\n' "$package" >&2; exit 1; }
# El mismo commit produce el mismo archivo.
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$epoch" --mode='u=rwX,go=rX' --format=gnu \
    --exclude=__pycache__ --transform="s,^,$name/," -cf - "${content[@]}" | gzip -n -9 > "$package"
openssl dgst -sha256 -sign "$key" -out "$package.sig" "$package"
openssl dgst -sha256 -verify deploy/release.pem -signature "$package.sig" "$package"
sha256sum "$package"
printf 'Súbelos a una release con la etiqueta confitura-v%s\n' "$version"
