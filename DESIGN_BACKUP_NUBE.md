# Diseño: subir a la nube las copias de la BD de ZascArr

> **Estado:** decidido e implementado (opción B). Pendiente de la configuración manual en la Pi y de una prueba de restauración real (sección 7).
> **Por qué es un cambio de diseño:** el motor de copias en la nube (`backup_cloud.sh`) solo baja de la nube al disco. Subir es una dirección nueva, toca el cron y maneja datos sensibles (`CLAUDE.md`, «Risk and Change Management»).

## 1. Qué hay hoy

**ZascArr** (`scripts/backup.sh`, timer `zascarr-backup.timer`, a diario a las 04:00 **más hasta 15 min de `RandomizedDelaySec`**):
- Vuelca PostgreSQL en `/var/backups/zascarr/postgres/backup_<TS>.sql.gz`.
- Lo copia, verificado por sha256, a `/media/Backup/zascarr/postgres/`. Es otro disco, pero en la misma Pi y la misma casa.
- Cada copia va con su manifiesto (`MANIFIESTO-backup_<TS>.json`). Los nombres los fija ZascArr; Confiraspa no los puede cambiar.
- La retención local es de `RETENTION_DAYS=14`.
- Permisos: directorio `root:root 700` y ficheros `600`.
- El servicio `zascarr-backup.service` es `Type=oneshot` con `TimeoutStartSec=30min`: mientras corre, su estado es `activating`.

**Confiraspa** (`backup_cloud.sh`, domingos a las 05:00): hace `rclone copy|sync` de `GDriveJuanjo:…` a `/media/Backup/…`, como `pi`, con el `rclone.conf` de `pi`.

**Qué falta:** la copia de la BD no sale de la casa. Si se pierden la Pi y sus discos, se pierde la biblioteca organizada (catálogo, wishlist, lecturas). Los ficheros de los tebeos ya los cubren `backup_rsync.json` y el job de bajada «Colección Tebeos».

## 2. Restricciones que salen del código

| # | Restricción | Consecuencia |
|---|---|---|
| R1 | rclone se ejecuta como `pi`, pero los volcados son `root 700/600` y ZascArr los vuelve a fijar | `pi` no puede leerlos |
| R2 | Con el `rclone.conf` de `pi`, root reescribiría el fichero al refrescar el token y lo dejaría de root | Se rompería la bajada |
| R3 | El volcado puede contener hashes de contraseñas y claves de integraciones | **Se sube cifrado:** remote `crypt` |
| R4 | `crypt` no da hashes, `--checksum` no sirve | Verificar con `rclone cryptcheck` |
| R5 | `sync` propaga borrados | Solo `copy`; la retención es aparte y acotada |
| R6 | `backup_cloud.sh` está construido sobre «origen = nube, destino = disco» | Meter la subida ahí obliga a reescribirlo |
| R7 | El timer de ZascArr puede arrancar hasta a las 04:15 y el volcado tarda | A las 04:45 puede haber una copia en curso |
| R8 | `rclone --max-delete` **no es atómico** (medido con rclone 1.60.1: con tope 1 y 2 ficheros borró 1 antes de abortar) | El tope real lo impone nuestra propia lista; `--max-delete` es solo una red de seguridad |
| R9 | `rclone copy` da por iguales dos ficheros con mismo tamaño y fecha | Solo `cryptcheck` detecta un fichero alterado en la nube |

## 3. Opciones

- **A.** Campo `direction` en `cloud_backups.json`: un solo motor, pero hay que reescribir validaciones (R6) en el script que protege 9 jobs que funcionan. Descartada.
- **B.** Script aparte `backup_cloud_upload.sh` con `configs/static/cloud_uploads.json` ← **elegida**. No toca la bajada; se revierte borrando dos ficheros y una línea del cron.
- **C.** Que ZascArr suba sus propias copias: lo ata a rclone y credenciales de nube. Descartada.

## 4. Diseño (opción B)

### 4.1 Configuración

`configs/static/cloud_uploads.json`:
```json
{
  "jobs": [
    {
      "name": "ZascArr BD",
      "origen": "/media/Backup/zascarr/postgres",
      "destino": "NubeCifrada:zascarr/postgres",
      "retencion_dias": 90,
      "max_borrados": 10,
      "frescura_horas": 48
    }
  ]
}
```

No hay patrones `incluir`: los nombres los fija ZascArr (`backup_<TS>.sql.gz` y `MANIFIESTO-backup_<TS>.json`) y el script solo trabaja con **parejas validadas**. Validación de campos: `retencion_dias` 7–3650, `max_borrados` 0–100, `frescura_horas` 1–168; `origen` (tras `realpath`) estrictamente dentro de `PATH_BACKUP`; `destino` con la forma `remote:ruta`, ruta no vacía y sin `.`/`..`.

Alcance: **solo el volcado de ZascArr y su manifiesto**. No se generaliza a otras subidas.

### 4.2 Credenciales y material de recuperación

- rclone se ejecuta **como root** con un config propio: `/etc/confiraspa/rclone-upload.conf`, de root, modo `0600` (el script rechaza otro modo, un enlace simbólico u otro propietario). `# SECURITY:`.
- Contiene un remote Drive (token propio) y encima el remote `crypt` `NubeCifrada`, con destino en **una carpeta dedicada del mismo Google Drive**. El `rclone.conf` de `pi` y la bajada no se tocan.
- El script rechaza el job si el remote de `destino` no es de tipo `crypt` (`rclone config dump | jq`).
- **Límite asumido:** al ser el mismo Google Drive, la pérdida o el bloqueo de la cuenta de Google **no está cubierta**.

**Material de recuperación que debe guardarse FUERA de la Pi** (gestor de contraseñas y una copia aparte):

| Dato | Para qué |
|---|---|
| `password` del `crypt` | Descifrar contenido |
| `password2` (la sal) | Sin ella, no se descifra aunque se tenga `password` |
| `filename_encryption` y `directory_name_encryption` (por defecto `standard` y `true`) | Reconstruir los mismos nombres cifrados |
| Ruta subyacente del remote (`remote = <remote Drive>:<carpeta dedicada>`) | Dónde está lo cifrado |
| Ajustes del remote Drive (`type = drive`, `scope`, `root_folder_id` si se usó) y cómo autorizar de nuevo (OAuth con la cuenta de Google) | Recrear el acceso a Drive en otra máquina |

Guardar las contraseñas **en claro**, tal como se introdujeron, no la versión ofuscada del `rclone.conf`: es reversible, pero solo rclone la entiende y es fácil confundirla con la real. `rclone config create` ofusca por sí mismo las contraseñas que recibe en claro.

### 4.3 Flujo de cada job

1. **Validaciones:** root, `jq` y `rclone`, config de rclone con modo `0600`, remote de tipo `crypt`, `PATH_BACKUP` montado, campos del JSON.
2. **Esperar a ZascArr:** si `zascarr-backup.service` está activo (`systemctl show --property=ActiveState --value`; `is-active` no sirve en `oneshot` porque devuelve distinto de cero en `activating`), se espera hasta `ZASCARR_BACKUP_WAIT_SECONDS` (900 s por defecto, sondeo cada 15 s). Si sigue en curso, error y no se sube nada (R7).
3. **Seleccionar y validar cada pareja** (volcado + manifiesto). Una pareja es válida solo si:
   - el manifiesto cumple `schema == 1`, `.backup` igual al nombre del volcado, `sha256` de 64 hex, `bytes` entero > 0 y `created_at` presente;
   - el tamaño real y el sha256 real coinciden con el manifiesto, y `gzip -t` pasa;
   - criterio según el tipo de manifiesto: si trae `verificacion`, todos sus campos valen `"ok"` (manifiesto local); si trae `sha256_origen` (manifiesto del disco de copia), debe ser igual a `sha256`. El manifiesto del disco de copia **no** trae `verificacion`.
   - Las parejas inválidas o huérfanas se **avisan y se omiten**, nunca se suben. También se omiten las más antiguas que la retención y las de fecha futura.
4. **Guardia de frescura:** debe haber al menos una pareja válida de menos de `frescura_horas`. Si no, error y no se sube nada.
5. **Una sola lista exacta** de ficheros (las parejas válidas, `--files-from-raw`) se usa para:
   - `rclone copy --immutable` (nunca `sync`; `--immutable` hace fallar la subida en vez de sobrescribir), y
   - `rclone cryptcheck --one-way` sobre **esa misma lista** (R4, R9).

   Ambos con `timeout`, limitación de ancho de banda y dry-run vía `execute_cmd`.
6. **La retención solo se ejecuta si `copy` y `cryptcheck` terminaron bien.** Un fallo de cualquiera de los dos impide todo borrado.
7. **Retención por parejas completas** (`# RISK:` en el código):
   - se lee la nube con `rclone lsf --files-only` (solo lectura);
   - solo se consideran parejas completas, estrictamente más antiguas que `retencion_dias`;
   - **nunca** se borra la última pareja completa de la nube ni ninguna pareja verificada en esta ejecución;
   - el número de ficheros se acota **por parejas** (≤ `max_borrados`/2 parejas), porque R8 impide fiarse de `--max-delete`; este se pasa igualmente como red de seguridad;
   - se borran primero los manifiestos y después los volcados, con listas explícitas; si falla el borrado de manifiestos, no se borran los volcados (un fallo a medias deja un volcado sin manifiesto, que el aviso de huérfanos señala, y no un manifiesto que prometa un volcado inexistente);
   - los ficheros huérfanos en la nube se avisan, no se borran;
   - `max_borrados = 0` desactiva el borrado.
8. Resumen y salida distinta de cero si algún job falla.

### 4.4 Cron

Línea nueva dentro del bloque `BEGIN/END CONFIRASPA`, sin tocar los marcadores:
```
45 4 * * * ${CONFIRASPA_ROOT}/scripts/40-maintenance/backup_cloud_upload.sh > /dev/null 2>&1
```
Diaria a las 04:45. La espera del paso 2 cubre el caso de que ZascArr aún no haya terminado.

### 4.5 Comprobación de configuración

**No se ha implementado** un script de servicio aparte que compruebe el config. En su lugar, `backup_cloud_upload.sh` falla con instrucciones claras para crear `/etc/confiraspa/rclone-upload.conf` si falta o tiene permisos incorrectos. No crea credenciales: OAuth y la contraseña del `crypt` son interactivos.

### 4.6 Tests

`tests/test_backup_cloud_upload.sh`: funciones puras, `main` completo con `rclone`/`systemctl`/`mountpoint` simulados (registran llamadas y el contenido exacto de las listas), y una sección con **rclone real** y un remote `crypt` local (se omite si no hay rclone). Casos clave:
- pareja válida junto a una corrupta, un huérfano y una pareja fuera de retención: solo la válida entra en la lista, y `copy` y `cryptcheck` reciben **la misma lista**;
- fallo de `cryptcheck` o de `copy`: no se borra nada;
- fichero alterado en la nube con mismo tamaño y fecha: solo `cryptcheck` lo detecta; no se borra nada;
- sin pareja fresca; copia en curso con y sin espera; remote que no es `crypt`; config 644 o ausente; disco sin montar; campos inválidos; dry-run; tope de borrado; `max_borrados=0`; fallo de `lsf`; fallo al borrar manifiestos;
- las contraseñas no aparecen en los logs.

## 5. Riesgos

| Riesgo | Mitigación |
|---|---|
| Se pierde la contraseña o la sal del `crypt` | Guardarlas fuera de la Pi (4.2) y partir de ese material en la prueba de restauración |
| Se pierde la cuenta de Google | **No cubierto** (decisión asumida) |
| Token de Drive caducado | El job falla con código ≠ 0 y deja log; revisar `logs/` |
| Error en la retención borra la nube | Parejas completas, antigüedad estricta, última pareja protegida, tope propio por parejas, `--max-delete` como respaldo, manifiestos primero, solo tras `copy` + `cryptcheck` OK, `--dry-run` la primera vez |
| Se sube un volcado corrupto o a medias | Selección y validación de parejas (4.3.3), espera a ZascArr (4.3.2), frescura |
| Fichero alterado en la nube | `cryptcheck --one-way` sobre la lista exacta |
| Cuota de Drive | 90 volcados de pocos MB; revisar si la BD crece |

## 6. Decisiones tomadas

1. Opción B, limitada a ZascArr.
2. Mismo Google Drive, carpeta dedicada bajo un remote `crypt`.
3. Config de root aparte, `/etc/confiraspa/rclone-upload.conf`, modo `0600`.
4. Diaria a las 04:45, 90 días de retención, máximo 10 ficheros borrados por ejecución.
5. Alcance: solo el volcado de ZascArr y su manifiesto.

## 7. Puesta en marcha y prueba de restauración

### Puesta en marcha (una vez, en la Pi)
1. Crear el config (interactivo):
   ```bash
   sudo install -d -m 700 /etc/confiraspa
   sudo rclone config --config /etc/confiraspa/rclone-upload.conf
   ```
   Crear el remote Drive y encima `NubeCifrada` (tipo `crypt`, apuntando a una carpeta dedicada, cifrado de nombres `standard`, contraseña **y** sal propias).
2. `sudo chmod 600 /etc/confiraspa/rclone-upload.conf`.
3. **Guardar fuera de la Pi** el material de 4.2.
4. Primera ejecución en simulación y lectura del log; después, sin `--dry-run`:
   ```bash
   sudo scripts/40-maintenance/backup_cloud_upload.sh --dry-run
   ```

### Prueba de restauración (debe partir del material guardado fuera de la Pi)
1. En una máquina limpia, con un config vacío: `rclone config create` del remote Drive (autorizando de nuevo con la cuenta de Google) y del remote `crypt` con `password`, `password2`, `filename_encryption` y `directory_name_encryption` guardados. No se usa el `rclone.conf` de la Pi.
2. `rclone copy NubeCifrada:zascarr/postgres/<backup_TS.sql.gz> .` y su `MANIFIESTO-backup_<TS>.json`.
3. Comprobar `sha256sum` y `gzip -t` contra el manifiesto.
4. Restaurar con el procedimiento de ZascArr (`scripts/restaurar_datos.sh` / `rollback.sh`) en un entorno de prueba y comprobar que la aplicación arranca con los datos.
5. Anotar la fecha de la prueba. Sin ella, la copia no está validada.
