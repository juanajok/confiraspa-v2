# Panel local de Confitura

Esta versión está pensada para ensayos en una Raspberry Pi con Raspberry Pi OS Lite de 64 bits, Python 3.9 o posterior y systemd con soporte para LoadCredential. Se ha probado la API por HTTPS en Linux con datos locales. Queda por comprobar el despliegue en hardware real, con la [guía de pruebas físicas](pruebas-fisicas.md).

## Antes de instalar

Trabaja desde una copia de la rama de desarrollo en la Pi. La release de Confiraspa v1.1.0 es anterior al panel. Necesitarás acceso por SSH, sudo, una dirección IPv4 privada y el puerto TCP 8443 disponible. La instalación descarga paquetes de APT si faltan dependencias. Tras iniciar el servicio espera a que HTTPS responda, con hasta 60 reintentos y un límite de 90 segundos para iniciar nuevos intentos.

Desde la raíz puedes comprobar los archivos y ver las rutas previstas sin modificar el equipo.

```bash
bash deploy/install.sh --dry-run
```

La simulación no comprueba el hardware, la red ni los permisos. Para instalar ejecuta

```bash
sudo bash deploy/install.sh
```

El script instala python3-aiohttp, OpenSSL, curl e iproute2 si hacen falta. Copia el panel a `/opt/confitura`, guarda el certificado y el resumen del código en `/etc/confitura` y habilita `confitura.service`. El panel usa la cuenta de sistema dedicada `confitura-panel`, sin inicio de sesión, para que D-Bus pueda identificarlo incluso en Raspberry Pi OS Lite. La cuenta de administración se guarda en `/var/lib/confitura/admin.sqlite` con un verificador scrypt. También instala `confitura-executor.service`, un proceso root separado que aplica los cambios autorizados. En esta versión gestiona los montajes de Biblioteca, Descargas y Copias, el formateo de discos y la instalación y gestión de Samba y Transmission. Solo root y el panel pueden usar su socket, `/run/confitura-executor.sock`. Guarda el historial en `/var/lib/confitura-executor`. Con `sudo confitura trabajos` se consulta por SSH. [Diseño y límites](ejecutor.md).

El script no ejecuta las etapas de Confiraspa ni modifica el cortafuegos.

## Primer acceso

1. Desde la misma red abre la URL que aparece por SSH. En equipos con varias interfaces comprueba que la IP elegida sea la de la red doméstica. Si el instalador avisa de que la Pi no tiene una dirección de tu red, conecta el cable o el wifi y repítelo: el certificado debe incluir esa dirección.
2. El navegador avisará de que la conexión no es privada, porque el certificado lo ha creado la propia Pi. La terminal indica qué pulsar en cada navegador. Inspecciona sus detalles en el navegador y coteja la huella SHA-256 completa con la terminal antes de aceptar la excepción. Si no coincide, no introduzcas datos.
3. Introduce el código temporal, con o sin guiones, y elige una contraseña de 12 a 256 caracteres. Se rechazan las evidentes, como repeticiones, secuencias o «contraseña» con un número. Escríbela dos veces; «Mostrar contraseña» permite revisarla. Si el código caduca antes del alta, [pide otro](#recuperar-el-acceso). Cada código invalida el anterior. Repetir el instalador no sustituye la cuenta existente.
4. Comprueba el nombre del equipo, el tiempo encendido, la memoria y el disco. Espera una segunda lectura para ver el tráfico y revisa las [franjas del sol](arquitectura.md#el-sol-de-horizonte). Prueba «Salir» y vuelve a entrar. Las sesiones duran hasta 12 horas y se pierden al reiniciar el servicio.

## Primeros pasos

Al crear la cuenta se abre un asistente con cuatro pasos. Todos son opcionales: con «Saltar el asistente» te quedas solo con Confitura.

1. **Ajustes.** Nombre del equipo y zona horaria. Propone la zona de tu navegador. «Continuar» los guarda.
2. **Discos.** [Formatear](#formatear-un-disco) y [asignar](#asignar-los-discos). Cada cambio se confirma en este paso.
3. **Aplicaciones.** Elige un perfil o marca lo que quieras. No se instala nada todavía.
4. **Revisión.** Muestra cómo ha quedado todo y permite [instalar Samba](#instalar-samba). [Transmission](#instalar-transmission) se instala después, desde «Aplicaciones». El resto de aplicaciones aún no se instala desde Confitura.

Si cierras la página, falla algo o se apaga la Raspberry, el asistente sigue por el mismo paso cuando vuelvas a entrar. Al terminar se puede abrir otra vez con «Abrir el asistente». Recorrerlo de nuevo no repite lo que ya está hecho.

Los ajustes también se cambian después, en «Ajustes del equipo» o por SSH

```bash
sudo confitura ajustes
sudo confitura ajustes --nombre servidor --zona Europe/Madrid
```

## Recuperar el acceso

Si has olvidado la contraseña o el código ha caducado, entra por SSH y ejecuta

```bash
sudo confitura restablecer
```

Pide confirmación, quita la cuenta del panel, cierra las sesiones abiertas y muestra un código nuevo, válido 15 minutos. Con él se crea otra contraseña en el navegador. No cambia archivos, discos, montajes ni el historial de trabajos. Si hay un trabajo o una instalación en curso, no hace nada. Se puede repetir.

El panel admite 8 contraseñas incorrectas por minuto desde cada dirección y 24 en total desde direcciones que no hayan entrado antes. Las anota en su diario, sin la contraseña: `sudo journalctl -u confitura.service`.

Quien tenga `sudo` en la Raspberry puede usar esta orden. No hay recuperación desde el navegador para que nadie pueda pedirla desde la red.

## Asignar los discos

Haz antes una copia de los datos importantes. Esta función se ha probado en QEMU y todavía no en una placa física.

1. En «Almacenamiento», pulsa «Consultar discos». Solo se pueden elegir volúmenes ext4 que no estén montados por otra vía.
2. Elige un volumen para cada función y pulsa «Ver cambios».
3. Revisa las líneas de `/etc/fstab` y pulsa «Aplicar cambios». Si algo falla, se recupera el estado anterior.

Por SSH, el mismo cambio se hace con el UUID del volumen

```bash
sudo confitura montajes
sudo confitura montajes --biblioteca UUID
sudo confitura montajes --quitar biblioteca
```

Biblioteca y Descargas pueden usar el mismo volumen. Se monta en `/srv/confitura/datos`, con una carpeta para cada función, y las rutas de `/media` siguen funcionando. Sonarr, Radarr y Transmission deben usar las de `/srv/confitura/datos` para no duplicar los archivos. Copias necesita otro disco físico.

Si ese disco ya servía para Biblioteca, mueve antes sus archivos a una carpeta nueva dentro de él. Hazlo sin aplicaciones que lo estén usando

```bash
sudo mkdir /media/Biblioteca/Biblioteca
cd /media/Biblioteca && sudo find . -mindepth 1 -maxdepth 1 ! -name Biblioteca ! -name lost+found -exec mv -t Biblioteca {} +
cd && sudo confitura montajes --biblioteca UUID --descargas UUID
```

Si desconectas un disco y lo vuelves a conectar, reinicia el equipo o pulsa «Consultar discos», «Ver cambios» y «Aplicar cambios» para montarlo de nuevo.

Retirar una función desmonta el disco sin borrar nada. Su carpeta en `/media` queda vacía y bloqueada para que ningún programa llene la SD. Para borrarla, ejecuta antes `sudo chattr -i` sobre ella.

Si un trabajo pide revisión manual, la copia de `fstab` está en `/var/lib/confitura-executor/storage`, con el identificador que muestra `sudo confitura trabajos`.

## Formatear un disco

**Borra el disco completo y no se puede deshacer.** Esta función se ha probado en QEMU y todavía no en una placa física. Desconecta antes los discos que no vayas a usar.

1. En «Almacenamiento», pulsa «Consultar discos» y después «Formatear» en la ficha del disco. Solo aparece en los que no tienen contenido reconocible. Eso no garantiza que no tengan datos.
2. Comprueba modelo, capacidad y número de serie. Escribe sus cuatro últimos caracteres y tu contraseña.
3. No desconectes el disco ni apagues el equipo. Al terminar tendrá una partición ext4 a la que puedes asignar una función.

Por SSH, sin identificador muestra los discos y si se pueden formatear

```bash
sudo confitura formatear
sudo confitura formatear serial:NÚMERO
```

Un disco nuevo suele venir con una partición NTFS o exFAT, y Confitura no lo formatea. Si no necesitas nada de lo que contiene, identifícalo por su número de serie y borra sus firmas. **Un error de letra destruye otro disco.** Cambia `sdX` por el nombre del disco

```bash
lsblk -o NAME,SIZE,MODEL,SERIAL,FSTYPE,LABEL,MOUNTPOINTS
sudo wipefs --all /dev/sdX?* /dev/sdX
```

Si el disco no tiene particiones, usa solo `sudo wipefs --all /dev/sdX`. Después pulsa otra vez «Consultar discos».

Si el formateo se interrumpe, el disco queda a medias y el panel ofrece repetirlo.

## Copias de la Biblioteca

Necesitas la Biblioteca y otro disco con la función Copias. Esta función todavía no se ha probado en una placa física.

1. En «Copias», pulsa «Consultar copias», marca «Copiar cada día a las 04:00», elige cuántas conservar y guarda.
2. Pulsa «Copiar ahora» para hacer la primera. Puede tardar horas y puedes cerrar la página.
3. Al terminar se restaura una muestra y se compara con tus archivos. La lista indica si cada copia está comprobada.

Por SSH, sin opciones muestra las copias y su estado

```bash
sudo confitura copias
sudo confitura copias --activar --conservar 7
sudo confitura copias --ahora
sudo confitura copias --comprobar
```

Para recuperar un archivo, cópialo desde la carpeta de la fecha que quieras. Solo root puede leerlas. Restaura en una carpeta nueva y revisa el resultado antes de sustituir nada

```bash
sudo ls /media/Backup/Confitura
sudo cp -a /media/Backup/Confitura/FECHA/Biblioteca/CARPETA /media/Biblioteca/recuperado
```

No modifiques archivos dentro de una copia: pueden estar enlazados con las demás.

## Elegir aplicaciones

La selección es una vista previa. Solo se guarda la que haces en el [asistente](#primeros-pasos). Por ahora Confitura instala [Samba](#instalar-samba) y [Transmission](#instalar-transmission).

1. En «Aplicaciones», pulsa «Ver aplicaciones» y elige un perfil. Puedes ajustarlo o dejarlo vacío.
2. Pulsa «Ver qué hace falta». Verás qué se instalaría, qué se añade porque otra aplicación lo necesita, qué discos faltan por asignar y qué datos se conservan al desinstalar.

Quitar la marca de una aplicación ya instalada no la desinstala.

Por SSH, sin argumentos muestra el catálogo y los perfiles

```bash
confitura aplicaciones
confitura aplicaciones sonarr samba --copias
```

## Instalar Samba

Samba comparte la carpeta Biblioteca con los equipos de tu red. Esta función se ha probado en QEMU y todavía no en una placa física. Necesita conexión a Internet y un disco asignado a Biblioteca.

1. En «Aplicaciones», elige Samba, pulsa «Ver qué hace falta» y después «Instalar Samba…».
2. Escribe dos veces una contraseña de 10 a 64 caracteres, sin tildes ni eñes y distinta de la de Confitura.
3. Al terminar, el panel muestra la dirección. En Windows es `\\IP\Biblioteca`. En macOS, Linux y móviles, `smb://IP/Biblioteca`. El usuario es `familia`.

Por SSH

```bash
sudo confitura instalar samba
```

- Para cambiar la contraseña, repite la instalación.
- Si usas UFW, permite el puerto 445 desde tu red. Confitura no cambia el cortafuegos.
- Si Samba ya estaba instalado por otro medio, Confitura no lo modifica.
- Los archivos que ya tenía el disco pueden quedar en solo lectura si pertenecen a otro usuario.
- Si se desconecta el disco, Samba se detiene. Vuelve al [montarlo de nuevo](#asignar-los-discos).
- Para cambiar el disco de Biblioteca, detén antes Samba e inícialo después.

### Papelera

Lo que se borra desde la red no desaparece: pasa a la carpeta «Papelera de Confitura» de Biblioteca, con las mismas subcarpetas que tenía. Para recuperarlo, muévelo desde allí a su sitio. A los 30 días se elimina solo. Lo que borras dentro de la papelera desaparece en el momento.

- Sobrescribir un archivo no guarda la versión anterior.
- Lo que borran los programas de la propia Raspberry, o tú por SSH, no pasa por la papelera.
- Ocupa sitio en el disco de Biblioteca y no entra en las [copias](#copias-de-la-biblioteca).
- Si tenías Samba instalado desde Confitura, la papelera se activa al actualizar Confitura. Si has editado `smb.conf`, no se toca.

En «Ver qué hace falta», la ficha de Samba permite detenerlo, iniciarlo, actualizarlo y desinstalarlo. Por SSH

```bash
sudo confitura detener samba
sudo confitura iniciar samba
sudo confitura actualizar samba
sudo confitura desinstalar samba
```

Si lo detienes, seguirá detenido al reiniciar. Al desinstalarlo se conservan tus archivos, la configuración y la cuenta. Puedes instalarlo otra vez con una contraseña nueva.

Para ver por qué ha fallado

```bash
sudo journalctl -u confitura-app.service -u smbd.service -n 50 --no-pager
```

## Instalar Transmission

Transmission descarga torrents en el disco de Descargas y se maneja desde el navegador. Esta función se ha probado en QEMU y todavía no en una placa física. Necesita conexión a Internet y un disco asignado a Descargas.

1. En «Aplicaciones», elige Transmission, pulsa «Ver qué hace falta» y después «Instalar Transmission…».
2. Escribe dos veces una contraseña de 10 a 64 caracteres, distinta de la de Confitura.
3. Al terminar, abre `http://IP:9091/`. El usuario es `familia`.

Por SSH

```bash
sudo confitura instalar transmission
```

- Las descargas quedan en `/media/Descargas/torrents/completos` y, mientras no terminan, en `torrents/temp`.
- **Todavía no se ven desde las carpetas compartidas.** Samba solo comparte Biblioteca.
- **La interfaz usa HTTP, sin cifrar.** Úsala solo en tu red y no repitas una contraseña importante. No abras el puerto 9091 en el router.
- Confitura no abre puertos en el router. Sin abrir el 51413, algunas descargas pueden ir más lentas.
- Si usas UFW, permite el puerto 9091 desde tu red.
- Para cambiar la contraseña, repite la instalación. Se conservan otros ajustes, como los límites de velocidad. Las carpetas, el puerto y la seguridad vuelven a los de Confitura.
- Si Transmission ya estaba instalado por otro medio, Confitura no lo modifica.
- Si se desconecta el disco, se detiene. Vuelve al montarlo de nuevo. Para cambiar de disco, detenlo antes.

Se detiene, inicia, actualiza y desinstala como Samba, con `sudo confitura detener transmission` y las demás órdenes. Al desinstalarlo se conservan las descargas y la configuración.

## Parches de seguridad

El instalador activa `unattended-upgrades`. Cada día la Raspberry instala sola las actualizaciones de seguridad y las revisiones de Debian. El panel muestra el estado en las tareas programadas y avisa si están desactivados, llevan más de tres días sin ejecutarse o falta reiniciar.

- **No se incluyen los paquetes del repositorio de Raspberry Pi**, entre ellos el núcleo y el firmware. Para esos sigue haciendo falta `sudo apt update && sudo apt full-upgrade` por SSH de vez en cuando.
- **La Raspberry no se reinicia sola.**
- Para desactivarlos, crea `/etc/apt/apt.conf.d/99local` con `APT::Periodic::Unattended-Upgrade "0";`. Repetir el instalador no borra ese archivo.

## Actualizar Confitura

Todavía no se ha publicado ninguna versión: hasta entonces no hay nada que actualizar y el panel puede indicar que falta la clave de comprobación.

1. En «Versión de Confitura» pulsa «Ver versión» y «Buscar actualizaciones». La consulta se hace a GitHub y solo cuando la pides.
2. Si hay una versión nueva, pulsa «Actualizar a…». El panel deja de responder un par de minutos. No apagues la Raspberry.
3. Vuelve a entrar para ver el resultado. Desde otro dispositivo, pulsa «Ver versión».

Tus ajustes, la contraseña, los discos y las aplicaciones no cambian. Si la versión nueva no se instala o no responde, vuelve sola la anterior. También si se va la luz a mitad, al encenderse de nuevo.

El certificado tampoco cambia, salvo que hubiera caducado. En ese caso el navegador volverá a avisar y hay que [comprobar la huella nueva](#mantenimiento-y-límites).

Por SSH se hace lo mismo con

```bash
sudo confitura actualizar confitura
```

`confitura version` muestra la versión instalada. Si el panel no vuelve, reinicia la Raspberry. Si sigue igual, revisa `sudo journalctl -u confitura-update.service -u confitura-recover.service -n 50` y repite `sudo bash deploy/install.sh`, que conserva la cuenta y la configuración. [Detalles y límites](ejecutor.md#actualizar-confitura).

## Mantenimiento y límites

El servicio escucha por IPv4 en 8443 y admite peticiones de loopback y rangos privados. Esto puede incluir otras redes privadas enrutadas. Evita redirecciones de puertos y proxies. Si el cortafuegos bloquea la conexión, revisa su política para tu subred. El panel no necesita acceso desde Internet.

Repite el instalador tras un cambio de IP o para renovar el certificado cuando quede menos de una semana de su año de validez. Comprueba de nuevo la huella. Repetir el instalador a mano reemplaza los archivos desplegados y no se deshace solo. La [actualización desde el panel](#actualizar-confitura), sí.

Para diagnosticar el arranque y consultar la huella desde SSH

```bash
systemctl status confitura.service
sudo journalctl -u confitura.service -u confitura-executor.service -n 50 --no-pager
sudo openssl x509 -in /etc/confitura/cert.pem -noout -fingerprint -sha256
```

Detener Confitura conserva los montajes, que dependen de `fstab`. Para detenerla y desactivar el arranque automático conservando la cuenta y el historial

```bash
sudo systemctl disable --now confitura.service confitura-executor.service confitura-executor.socket
```
