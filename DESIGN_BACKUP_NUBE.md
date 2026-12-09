# Diseño: subir a la nube las copias de la BD de ZascArr

> **Estado:** propuesta, pendiente de decisión. No hay código.
> **Por qué es un cambio de diseño:** el motor de copias en la nube (`backup_cloud.sh`) solo baja de la nube al disco. Subir es una dirección nueva, toca el cron y maneja datos sensibles (`CLAUDE.md`, «Risk and Change Management»).

## 1. Qué hay hoy

**ZascArr** (`scripts/backup.sh`, timer `zascarr-backup.timer`, a diario a las 04:00):
- Vuelca PostgreSQL en `/var/backups/zascarr/postgres/backup_<TS>.sql.gz`.
- Lo copia, verificado por sha256, a `/media/Backup/zascarr/postgres/`. Es otro disco, pero en la misma Pi y la misma casa.
- Cada copia va con su manifiesto (`MANIFIESTO-backup_<TS>.json`), que lleva el sha256 y si se ha verificado.
- La retención es de `RETENTION_DAYS=14`.
- Permisos: directorio `root:root 700` y ficheros `600`.

**Confiraspa** (`backup_cloud.sh`, domingos a las 05:00):
- Hace `rclone copy|sync` de `GDriveJuanjo:…` a `/media/Backup/…`.
- rclone se ejecuta como `pi` (`sudo -u pi`, con el `rclone.conf` de `pi`) para que el token de OAuth se guarde en su home.

**Qué falta:** la copia de la BD no sale de la casa. Si se pierden la Pi y sus discos (robo, incendio, un fallo eléctrico que se lleve los dos discos), se pierde la biblioteca organizada: catálogo, wishlist y lecturas. Los ficheros de los tebeos ya están cubiertos por `backup_rsync.json` (de `Tebeos` a `/media/Backup/Tebeos`) y por el job de bajada «Colección Tebeos».

## 2. Restricciones que salen del código

| # | Restricción | Consecuencia |
|---|---|---|
| R1 | rclone se ejecuta como `pi`, pero los volcados son `root 700/600`, y ZascArr vuelve a poner esos permisos en cada copia (`chmod 600`) | `pi` no puede leerlos. Cambiar los permisos chocaría con ZascArr, que los fija a propósito |
| R2 | Si rclone se ejecuta como root con el `rclone.conf` de `pi`, al refrescar el token reescribe el fichero (lo escribe en un temporal y lo renombra) y pasa a ser de root | Se rompería el rclone de `pi` y los jobs de bajada |
| R3 | El volcado contiene datos de la aplicación, que pueden incluir hashes de contraseñas y claves de integraciones (Prowlarr, Transmission…) | **Tiene que subirse cifrado.** Un remote `crypt` de rclone, no texto en claro en Drive |
| R4 | Un remote `crypt` no da hashes, así que `--checksum` no sirve | La verificación tiene que hacerse con `rclone cryptcheck` |
| R5 | `sync` copia también los borrados. Si el directorio local se queda vacío (disco mal montado, un fallo), vaciaría la copia de la nube | En la subida solo `copy`. La retención en la nube se hace aparte, con un tope de borrado |
| R6 | En `backup_cloud.sh`, el remote se saca de `origen`, el disco se comprueba en el destino, el destino se crea con `install -d` y los ajustes de Drive van por el origen | Meter la subida en el mismo motor obliga a reescribir casi todas sus funciones |

## 3. Opciones

### A. Campo `direction` en `cloud_backups.json`, dentro de `backup_cloud.sh`
- **A favor:** un solo motor, con el mismo lock, la misma limitación de ancho de banda y el mismo log.
- **En contra:** obliga a reescribir las validaciones (R6) en el script que protege los documentos de la familia. Una regresión ahí afecta a 9 jobs que hoy funcionan. Además no resuelve R1 ni R2 por sí solo.

### B. Script aparte: `backup_cloud_upload.sh` con `configs/static/cloud_uploads.json` ← **recomendada**
- **A favor:** no toca la bajada. Se revierte borrando dos ficheros y una línea del cron. Puede imponer reglas propias de la subida: solo `copy`, solo remotes `crypt`, verificación y retención.
- **En contra:** duplica un poco de código (la limitación de ancho de banda y la validación de remotes). Si se repite una tercera vez, se puede mover a `lib/`.

### C. Que ZascArr suba sus propias copias
- **En contra:** ZascArr tendría que depender de rclone y de credenciales de nube, y quedaría fuera del modelo de Confiraspa. Descartada.

## 4. Diseño propuesto (opción B)

### 4.1 Configuración

`configs/static/cloud_uploads.json`:
```json
{
  "jobs": [
    {
      "name": "ZascArr BD",
      "origen": "/media/Backup/zascarr/postgres",
      "destino": "NubeCifrada:zascarr/postgres",
      "incluir": ["backup_*.sql.gz", "MANIFIESTO-backup_*.json"],
      "retencion_dias": 90
    }
  ]
}
```

Los patrones salen de ZascArr: el volcado es `backup_<TS>.sql.gz` (`backup.sh:151`) y su manifiesto, `MANIFIESTO-backup_<TS>.json` (`escribir_manifiesto`, `_comun.sh:366`).

### 4.2 Credenciales (resuelve R1 y R2)

- rclone se ejecuta **como root**, con un `rclone.conf` **propio de la subida**: `/etc/confiraspa/rclone-upload.conf`, `root:root 600`, `# SECURITY:`.
- Ese fichero contiene solo lo necesario:
  - un remote Drive con su propio token (o una cuenta de servicio);
  - encima, el remote `crypt` `NubeCifrada`, con contraseña y sal generadas al configurarlo.
- El `rclone.conf` de `pi` y los jobs de bajada no se tocan.
- El script rechaza el job si el remote de `destino` no es de tipo `crypt` (`rclone config show`, comprobando el campo `type`) (R3).

> **Importante:** la contraseña del `crypt` tiene que guardarse **fuera de la Pi** (gestor de contraseñas). Sin ella, la copia de la nube no se puede recuperar, y precisamente se quiere para cuando la Pi ya no existe.

### 4.3 Flujo de cada job

1. Validaciones: root, `jq` y `rclone`, que el config exista con modo `600`, que el remote sea `crypt` y que `origen` sea un directorio dentro de `PATH_BACKUP` montado.
2. **Guardia contra subir una copia vacía o rota:** hace falta al menos un volcado de menos de 48 h cuyo manifiesto (`MANIFIESTO-backup_<TS>.json`) tenga `.verificacion.sha256 == "ok"` y cuyo sha256 coincida con el del fichero. Es el mismo criterio que usa ZascArr (`_comun.sh:448`). Si no, el job falla y no sube nada.
3. Ejecuta `rclone copy` (nunca `sync`) con `--include` de los patrones, la misma limitación de ancho de banda que la bajada, `timeout` y `execute_cmd` (dry-run → `--dry-run`).
4. Verifica con `rclone cryptcheck` el origen contra el destino, solo los ficheros incluidos (R4).
5. Retención en la nube: `rclone delete --min-age <retencion_dias>d --max-delete 10` sobre el destino. `--max-delete` limita el daño si algo va mal (R5), con su `# RISK:`.
6. Resumen y salida distinta de cero si algún job falla.

### 4.4 Cron

Una línea nueva dentro del bloque `BEGIN/END CONFIRASPA` existente, sin cambiar los marcadores:

```
# 8. Subida cifrada a la nube (Diario 04:45 AM, tras la copia de ZascArr de las 04:00)
45 4 * * * ${CONFIRASPA_ROOT}/scripts/40-maintenance/backup_cloud_upload.sh > /dev/null 2>&1
```

Es diaria y no semanal porque los volcados son pequeños (MB). Así el tiempo máximo de pérdida en la nube pasa de 7 días a 1.

### 4.5 Instalación de la configuración

Sería un `scripts/30-services/rclone_upload.sh` o una sección en `rclone.sh` que solo comprueba que existe `/etc/confiraspa/rclone-upload.conf` con permisos `600`, y si falta explica cómo crearlo (`rclone config --config /etc/confiraspa/rclone-upload.conf`). No crea credenciales: configurar OAuth y la contraseña del `crypt` es interactivo y lo hace la persona.

### 4.6 Restauración

Hay que documentar en `restore.json` o en el README el procedimiento:
1. `rclone copy NubeCifrada:zascarr/postgres/<fichero> …`
2. Comprobar el sha256 contra el manifiesto.
3. Restaurar con el procedimiento de ZascArr (`scripts/restaurar_datos.sh` / `rollback.sh`).

Y probarlo una vez de verdad antes de dar la copia por buena.

## 5. Riesgos

| Riesgo | Mitigación |
|---|---|
| Se pierde la contraseña del `crypt` y la copia queda inútil | Guardarla fuera de la Pi; comprobarlo en la prueba de restauración |
| El token de Drive caduca y la subida falla en silencio | Salida distinta de cero y log; se ve en el log del cron. Más adelante, un aviso |
| Un error en la retención borra la nube | Solo `delete --min-age`, nunca `sync`; `--max-delete 10`; `--dry-run` en la primera ejecución |
| Se sube un volcado corrupto | La guardia del 4.3.2 (manifiesto verificado y sha256) |
| Cuota de Drive | 90 volcados de unos pocos MB. Despreciable; revisar si la BD crece |

## 6. Decisiones que te tocan

1. **Opción B** (script aparte), sí o no.
2. **Destino:** ¿el mismo Google Drive (`GDriveJuanjo`) con una carpeta cifrada, u otro proveedor? Otro proveedor protege también si se pierde la cuenta de Google.
3. **Credenciales:** ¿un `rclone.conf` de root aparte (recomendado) o reutilizar el de `pi`, aceptando el riesgo R2?
4. **Frecuencia y retención:** diaria, con 90 días en la nube.
5. ¿Generalizarlo ya a otras subidas (configuración de los *arr, `.env` cifrado…) o limitarlo de momento a ZascArr?

Con eso decidido, la implementación lleva:
- el script;
- el JSON;
- la línea del cron;
- la comprobación de la configuración de rclone;
- un test con un rclone simulado: guardia de volcado vacío, rechazo de un remote que no sea `crypt`, `copy` y no `sync`, y `--max-delete`.
