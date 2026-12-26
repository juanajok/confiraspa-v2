# Pruebas en una Raspberry física

Guía para la segunda parte de [#41](https://github.com/juanajok/confiraspa-v2/issues/41). Comprueba lo que [QEMU](../lab/README.md) no puede: la red de casa, los sensores, la alimentación y los discos reales. Está [sin hacer](#resultados).

Hay pruebas que borran discos y cortan la corriente. **No uses una Raspberry, una tarjeta ni un disco con datos que quieras conservar.** Tampoco tu servidor de casa.

## Qué necesitas

| Material | Para qué |
| --- | --- |
| Raspberry Pi con su cargador oficial | Todas. Anota el modelo |
| Tarjeta microSD vacía | Un corte de luz puede estropearla |
| Dos discos sin datos, USB o NVMe | Biblioteca y Copias. Una memoria USB sirve, pero es menos representativa |
| Cable de red y wifi | Las pruebas de red |
| Un ordenador y un móvil en la misma red | El navegador y Samba |

Los discos USB sin alimentación propia pueden consumir más de lo que da la Raspberry. Si aparece un aviso de corriente, usa un concentrador USB con alimentador.

## Cómo anotar

- Sigue el orden: cada parte usa lo que dejó la anterior.
- En cada prueba anota **Bien**, **Falla** o **No aplica** en los [resultados](#resultados). Si algo no se pudo provocar, escríbelo: no es un «Bien».
- **Si una prueba falla, para.** Recoge [los datos del fallo](#si-algo-falla) antes de reiniciar o repetir.
- El repositorio es público. No publiques contraseñas, el código de alta, la huella, direcciones IP ni números de serie.

## 1. Instalación

Graba Raspberry Pi OS Lite de 64 bits con Raspberry Pi Imager y activa SSH. Conecta solo el cable de red, sin wifi ni discos. Entra por SSH y descarga Confitura

```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/juanajok/confiraspa-v2.git
cd confiraspa-v2
git rev-parse --short HEAD
```

Anota ese último código: identifica la versión probada.

| Prueba | Qué hacer | Qué debe pasar |
| --- | --- | --- |
| I1 | `sudo bash deploy/install.sh` | Termina con una dirección `https://`, la huella y un código |
| I2 | Abre la dirección en el ordenador y [compara la huella](instalacion.md#primer-acceso) | Coincide con la de la terminal |
| I3 | Crea la contraseña y completa el asistente sin discos ni aplicaciones. En el primer paso cambia el nombre del equipo | Llegas al final y el panel muestra el nombre nuevo |
| I4 | `sudo reboot`. Después entra por SSH y ejecuta `sudo true` | El panel vuelve solo, con el mismo nombre. `sudo` no avisa de que no puede resolver el nombre |
| I5 | `cd ~/confiraspa-v2 && sudo bash deploy/install.sh` | Dice «Se conserva la cuenta existente» y tu contraseña sigue valiendo |

Al terminar I1, guarda los registros en la tarjeta. Raspberry Pi OS los borra en cada reinicio y harán falta tras los cortes de luz

```bash
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=persistent\n' | sudo tee /etc/systemd/journald.conf.d/99-pruebas.conf
sudo systemctl restart systemd-journald
```

Si `sudo` avisa en I4, es un [límite conocido de cloud-init](ejecutor.md#ajustes-del-equipo). Anótalo y sigue.

## 2. Red

Las pruebas R3 a R5 pueden cortar tu sesión SSH. Es normal: vuelve a entrar.

| Prueba | Qué hacer | Qué debe pasar |
| --- | --- | --- |
| R1 | Mira «Red local» y espera dos lecturas, unos 30 segundos | La interfaz del cable aparece «Con enlace», con su IP y tráfico de entrada y salida |
| R2 | Abre el panel en el móvil, por wifi | Avisa del certificado, la huella coincide y puedes entrar |
| R3 | Desconecta el cable un minuto y vuelve a conectarlo | El panel avisa de que ha perdido la conexión y se recupera sin recargar la página |
| R4 | Apaga con `sudo poweroff`, quita el cable y enciende. A los tres minutos conéctalo | El panel responde en la misma dirección. Si el router ha dado otra, pasa a R5 |
| R5 | Conecta el wifi con las órdenes de abajo, quita el cable, entra por la dirección del wifi y repite I5 | La terminal muestra la dirección del wifi y una huella nueva. El panel se abre en ella |
| R6 | Vuelve a conectar el cable, sin quitar el wifi | «Red local» muestra las dos interfaces «Con enlace» |
| R7 | Desde el ordenador, `curl -k https://IP:8443/api/v1/system`. En Windows, `curl.exe` | Responde con un error 401, sin datos del equipo |

Para R5, el wifi viene bloqueado hasta elegir el país. Cambia `ES` si no estás en España

```bash
sudo raspi-config nonint do_wifi_country ES
sudo nmcli radio wifi on
sudo nmtui
ip -4 address show wlan0
```

La última orden muestra la dirección del wifi. Anótala antes de quitar el cable.

Al terminar R7, apaga el wifi con `sudo nmcli radio wifi off`, deja el cable y repite I5 para que el certificado vuelva a llevar su dirección. La huella cambia otra vez y no será la primera: compárala de nuevo.

## 3. Sensores

QEMU no tiene sensores, así que aquí un «Sin datos» importa.

Compara el panel con lo que dice el firmware

```bash
vcgencmd measure_temp
vcgencmd get_throttled
cat /proc/device-tree/model; echo
cat /sys/class/thermal/cooling_device*/type
```

| Prueba | Qué hacer | Qué debe pasar |
| --- | --- | --- |
| S1 | Compara «Modelo» en «Equipo» | Es el de tu placa |
| S2 | Compara la temperatura en reposo | Difiere en pocos grados |
| S3 | Mira «Baja tensión» en «Diagnóstico» | «Sin alerta», y `get_throttled` responde `throttled=0x0` |
| S4 | Carga la CPU diez minutos con la orden de abajo y mira el panel | Suben el uso de CPU y la temperatura, y después bajan |

```bash
for _ in 1 2 3 4; do timeout 600 sha256sum /dev/zero & done; wait
```

**«Límite térmico de CPU» puede decir «Sin datos».** Confitura busca un sensor que las imágenes actuales de Raspberry Pi OS no parecen ofrecer. Entonces «Sistema» muestra «Sin datos completos». No pares por esto: anota lo que ves y la salida de la última orden.

Con 80 °C o más, el panel debe avisar de que está muy caliente. **No tapes la ventilación para llegar ahí.** Si no se alcanza, anota la máxima y que el aviso no se ha visto.

Tampoco provoques una baja tensión con un cargador malo: puede dañar la tarjeta. Si aparece sola, comprueba que el panel dice «La Raspberry recibe poca corriente».

## 4. Discos

> **Desde aquí se borran discos.** Desconecta cualquier otro disco antes de seguir.

Apaga, conecta los dos discos y enciende. Para comparar

```bash
lsblk -o NAME,SIZE,MODEL,SERIAL,WWN,TRAN,FSTYPE,MOUNTPOINTS
```

| Prueba | Qué hacer | Qué debe pasar |
| --- | --- | --- |
| D1 | «Almacenamiento» › «Consultar discos» | Tipo, capacidad e identificador coinciden con `lsblk`. El identificador es el WWN o, si no tiene, el número de serie. La tarjeta usa otro propio, aparece como «Disco del sistema» y no se puede formatear |
| D2 | Mira un disco que traiga NTFS, exFAT u otro contenido | «No disponible · Tiene contenido reconocible». Si ninguno lo trae, «No aplica» |
| D3 | Si hace falta, [borra sus firmas](instalacion.md#formatear-un-disco) y vuelve a pulsar «Consultar discos». Pulsa «Formatear» y escribe mal los cuatro caracteres | Lo rechaza y no borra nada |
| D4 | Formatea los dos discos con los datos correctos | «Disco formateado» en ambos |
| D5 | Asigna uno a Biblioteca y otro a Copias. «Ver cambios» › «Aplicar cambios» | «Cambios aplicados». `findmnt /media/Biblioteca` y `findmnt /media/Backup` muestran cada uno su disco |
| D6 | `sudo reboot` | Los dos siguen montados |
| D7 | Apaga, cambia los discos de puerto USB y enciende | Cada función sigue en su disco, aunque cambien las letras |

Si en D1 un disco USB dice «Identificación incompleta», su adaptador no da un número de serie válido o lo repite. Confitura no lo deja usar a propósito. Anota la marca del adaptador y sigue con otro.

En «SMART», «Sin datos» es normal: Confitura no despierta los discos para preguntarlo.

## 5. Samba

Instálalo desde «Aplicaciones» como indica la [guía](instalacion.md#instalar-samba).

| Prueba | Qué hacer | Qué debe pasar |
| --- | --- | --- |
| M1 | Instala Samba | El panel muestra la dirección |
| M2 | En Windows, `\\IP\Biblioteca` con el usuario `familia` | Puedes crear, renombrar, abrir y borrar un archivo con tildes en el nombre |
| M3 | Lo mismo en macOS o Linux, con `smb://IP/Biblioteca` | Igual |
| M4 | Lo mismo en un móvil, con una aplicación de archivos que admita SMB | Igual |
| M5 | Entra con una contraseña incorrecta, desde un equipo que no haya entrado antes. En Windows, cierra la sesión con `net use \\IP\Biblioteca /delete` | La rechaza |
| M6 | Copia un archivo de varios GB desde el ordenador y vuelve a descargarlo con otro nombre | Los dos tienen el mismo SHA-256 |

Anota la versión de cada sistema. Si no tienes alguno, «No aplica».

Para M6, la suma se calcula con `sha256sum ARCHIVO` en Linux, `shasum -a 256 ARCHIVO` en macOS y `Get-FileHash ARCHIVO` en PowerShell.

## 6. Copias

| Prueba | Qué hacer | Qué debe pasar |
| --- | --- | --- |
| C1 | Con algunos archivos en Biblioteca, «Consultar copias» › «Copiar ahora» | «Copia terminada y comprobada» |
| C2 | Restaura un archivo en una carpeta nueva, como indica la [guía](instalacion.md#copias-de-la-biblioteca) | Se abre y es igual que el original |
| C3 | Marca la copia diaria, guarda y deja la Raspberry encendida hasta el día siguiente | Hay una copia nueva de las 04:00 y «Copia local» dice «Al día» |

## 7. Desconexión en caliente

Es una avería provocada. Cierra antes los archivos abiertos por Samba, sal de `/media/Biblioteca` en todas las terminales y ejecuta `sync`.

| Prueba | Qué hacer | Qué debe pasar |
| --- | --- | --- |
| H1 | Pulsa «Consultar discos» y no recargues la página. Con Samba en marcha, desenchufa el disco USB de Biblioteca. Espera un minuto y vuelve a consultarlos | Aparece «Desconectado». `systemctl is-active smbd` no responde `active` |
| H2 | `findmnt /media/Biblioteca` y después `sudo touch /media/Biblioteca/prueba` | La primera no muestra nada y la segunda falla. Así nada llena la tarjeta |
| H3 | «Copiar ahora» sin el disco | No copia y explica que faltan los discos. La lista dice «Sin datos» mientras tanto, pero `sudo ls /media/Backup/Confitura` muestra las copias |
| H4 | Enchufa el disco. «Consultar discos» › «Ver cambios», que avisa de discos sin montar, › «Aplicar cambios» | Biblioteca vuelve con sus archivos y Samba arranca |

**No desenchufes en caliente un disco NVMe.** Con NVMe, estas pruebas son «No aplica».

## 8. Cortes de luz

> Desenchufar sin apagar puede estropear la tarjeta y los datos de los discos. Hazlo solo con el material de prueba.

En cada prueba, desenchufa el cargador, espera diez segundos y vuelve a enchufarlo. Al volver, entra en el panel y ejecuta `sudo confitura trabajos`.

| Prueba | Cuándo cortar | Qué debe pasar |
| --- | --- | --- |
| E1 | En reposo, con Samba y los dos discos montados | Vuelven el panel, los montajes y Samba sin hacer nada |
| E2 | Durante una copia | El trabajo consta como `Fallido (interrupted)`. Las copias anteriores siguen y «Copiar ahora» termina bien |
| E3 | Mientras copias un archivo por Samba | Vuelve todo. Ese archivo puede quedar incompleto, los demás no |
| E4 | Mientras se formatea un disco | Tras «Consultar discos», el panel explica que ha quedado a medias y permite repetirlo |

Para que E2 dé tiempo, crea antes un archivo grande. Este ocupa 10 GB en Biblioteca. En Copias deja libres al menos 30 GB, porque la copia cortada ocupa espacio hasta que termina la siguiente. Con discos menores baja `count` a 4096 y bastan 12 GB

```bash
sudo dd if=/dev/urandom of=/media/Biblioteca/grande bs=1M count=10240 status=progress
```

Para E4, desactiva antes la copia diaria y retira la función Copias en «Almacenamiento». El disco ya tiene contenido, así que hay que [borrar sus firmas](instalacion.md#formatear-un-disco) y volver a consultar los discos para poder formatearlo. Perderás las copias de prueba. El formateo puede durar pocos segundos: si consta como terminado, o el panel dice que no se ha cambiado nada, anota que no se pudo provocar.

## 9. Repaso final

```bash
systemctl --failed
sudo journalctl _TRANSPORT=kernel --no-pager | grep -iE 'under-?voltage|I/O error|EXT4-fs error|reset .*usb'
vcgencmd get_throttled
```

| Prueba | Qué debe pasar |
| --- | --- |
| F1 | La primera orden no muestra ninguna unidad de Confitura ni de Samba |
| F2 | No hay errores de disco, salvo a la hora en que desenchufaste algo. La orden muestra todos los arranques desde I1 |
| F3 | `throttled=0x0`. Otro valor indica que hubo poca corriente o demasiado calor desde el arranque |

## Si algo falla

Guarda esto antes de reiniciar

```bash
sudo confitura trabajos
sudo journalctl -b -u 'confitura*' -u smbd.service --no-pager > ~/fallo.txt
sudo dmesg >> ~/fallo.txt
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS >> ~/fallo.txt
```

Tras un corte de luz, cambia `-b` por `-b -1` para ver el arranque anterior. **`fallo.txt` contiene direcciones IP y números de serie: no lo publiques sin revisarlo.**

Anota la prueba, qué esperabas y qué ha pasado. Un fallo que pierda datos, deje el equipo sin arrancar o permita entrar sin contraseña impide publicar. Los demás se corrigen o se documentan en #41.

## Lo que esta guía no cubre

- **Actualizar Confitura desde el panel.** Requiere una versión publicada y [su clave de firma](publicar.md).
- **Un corte durante el cambio de nombre o de zona horaria.** Dura demasiado poco para acertar a mano.
- **Otros modelos de Raspberry.** Un resultado solo vale para la placa, el sistema y los discos anotados.

## Resultados

| Dato | Valor |
| --- | --- |
| Fecha | Pendiente |
| Código probado | Pendiente |
| Placa y memoria | Pendiente |
| Sistema y núcleo | Pendiente |
| Cargador | Pendiente |
| Discos y adaptadores, sin número de serie | Pendiente |

| Parte | Pruebas | Resultado | Notas |
| --- | --- | --- | --- |
| Instalación | I1 a I5 | Pendiente | |
| Red | R1 a R7 | Pendiente | |
| Sensores | S1 a S4 | Pendiente | |
| Discos | D1 a D7 | Pendiente | |
| Samba | M1 a M6 | Pendiente | |
| Copias | C1 a C3 | Pendiente | |
| Desconexión | H1 a H4 | Pendiente | |
| Cortes de luz | E1 a E4 | Pendiente | |
| Repaso | F1 a F3 | Pendiente | |
