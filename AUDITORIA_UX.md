# Auditoría de experiencia de usuario · Confitura

23 de diciembre de 2026 · rama `feat/confitura-horizonte`, commit `1a1ba8c`

Punto de vista: una persona que quiere un servidor en casa y no sabe qué es systemd, una IP ni un certificado.

## Resumen

La base es buena: diseño cuidado, sin desbordes entre 320 y 2560 px y sin infracciones de axe en el panel, tanto en claro como en oscuro. Para alguien sin conocimientos hay tres problemas de fondo:

1. **Llegar al panel es lo más difícil.** La guía da por hecho SSH, Git, IP y huellas de certificado.
2. **El panel puede decir que todo va bien cuando no es así.** Un disco al 99 % no genera ningún aviso.
3. **Cuando avisa, no explica qué pasa ni qué hacer.** «Fallo en systemd» no nombra la aplicación ni ofrece un paso siguiente.

Gravedad: **alta** = bloquea o engaña; **media** = confunde o hace perder tiempo; **baja** = pulido.

## Estado de las correcciones

El primer bloque está corregido en la rama de trabajo: A1, A2, A5, A6, A7, M4, M5 y M8. De paso se resolvieron M6 y la parte de M7 que confundía un error interno con una falta de conexión. Los textos de abajo describen el panel **antes** de estos cambios y sus números de línea son los del commit indicado arriba.

- Disco: aviso desde el 85 % y urgente desde el 95 %. Memoria: aviso si se mantiene al 90 % o más durante un minuto.
- Intentos de acceso: 8 por minuto y dirección, 24 en total. Queda un riesgo: quien use tres o más direcciones de la red aún puede agotar el total. Ese límite se mantiene porque cada intento consume 128 MiB.
- Comprobado con las pruebas de Python y JavaScript y en Chromium y Firefox, con lecturas simuladas. Falta una Raspberry física.

El segundo bloque también está corregido: A3, A4, M3, I3 e I4.

- A3: `sudo confitura restablecer` quita la cuenta y da un código nuevo sin tocar discos ni archivos. Sirve también si el código caduca. La pantalla de acceso lo explica en «¿Has olvidado la contraseña?».
- A4: la contraseña se escribe dos veces, se puede mostrar y se rechazan las evidentes. La regla solo se aplica al crearla: las cuentas anteriores siguen entrando.
- M3: el código se muestra en grupos de cuatro y se admite con mayúsculas, espacios o guiones.
- I3: al terminar, el instalador anuncia el aviso del navegador y qué pulsar. Sigue pidiendo comparar la huella completa: comparar solo una parte daría menos garantías.
- I4: sin IP privada, el instalador avisa de que aún no se puede abrir desde otro equipo y pide conectar la red y repetir. Termina sin error, porque el panel sí queda instalado.
- Comprobado además en QEMU con `pi4-1`, sin discos adicionales: instalación, reinstalación, restablecimiento y segundo arranque. Con `pi5-2` pasó la instalación, pero el ensayo agotó sus 20 minutos antes del restablecimiento. Los nombres de los botones del aviso de certificado no se han cotejado con navegadores reales.

## Cómo se probó

- Panel y API reales (`server.py`, `panel.js`) por HTTPS en loopback, con lecturas del equipo simuladas. Se usaron Chromium y Firefox.
- Alta, acceso, cierre de sesión, varias pestañas, código erróneo o caducado, bloqueo por intentos, servidor lento, error 500 y pérdida de red.
- Equipo sano, disco y memoria llenos, fallos, servicio parado, lecturas vacías y muchas redes.
- Anchos de 320, 390, 820, 1366 y 2560 px, teclado, contraste forzado y axe.
- Las nueve vistas de la maqueta y el asistente completo.
- Instalador: `--dry-run`, `--help` y ejecución sin root. Además se leyó un registro de instalación ya guardado del laboratorio QEMU.
- Las pruebas existentes siguen pasando: 12 de Python y la de JavaScript.

**Sin probar:** personas reales, Raspberry física, Safari/WebKit (faltan bibliotecas en este equipo), lectores de pantalla reales y la pantalla de certificado del navegador. Lo que se dice de esta última sale del código y la documentación.

## Panel: gravedad alta

### A1. Disco al 99 % y memoria al 98 % sin ningún aviso
El sol sigue completo, «Sistema» dice «Sensores sin alertas» y las cifras conservan su color. Un disco lleno es una avería muy probable en un servidor de descargas.
- **Causa:** `diagnose()` (`web/panel.js:141`) solo mira temperatura, tensión y límite térmico.
- **Propuesta:** avisar del disco desde el 85 % y con más urgencia desde el 95 %. Para la memoria, avisar solo si la falta se mantiene.

### A2. Los avisos no dicen qué falla ni qué hacer
Con Samba caído se lee «Fallo en systemd». Con tensión baja, «Revisar sensores». Hay que bajar a buscar `smbd.service`, que tampoco va resaltado.
- **Causa:** textos en `web/panel.js:134` y `135`.
- **Propuesta:** aplicación + consecuencia + acción. Por ejemplo, «Las carpetas compartidas (Samba) no funcionan» o «La Raspberry recibe poca corriente. Usa el cargador oficial».

### A3. Olvidar la contraseña deja fuera sin salida
La pantalla no ofrece ayuda y repetir el instalador conserva la cuenta. La guía reconoce que no hay recuperación.
- **Propuesta:** una orden por SSH que restablezca la cuenta con un código nuevo, y un «¿Has olvidado la contraseña?» que la explique.

### A4. La contraseña se crea a ciegas
Un solo campo, sin repetirla ni mostrarla. Una errata lleva directamente a A3. Además se aceptan 12 espacios como contraseña.
- **Propuesta:** botón «Mostrar», campo de confirmación y rechazo de contraseñas triviales.

### A5. Si la Pi aún está arrancando, el panel no se recupera
Con la API caída al abrir, queda «Conectando…» junto a «Los datos no están actualizados». Al volver la API siguió igual 20 segundos después, hasta pulsar «Reintentar».
- **Causa:** `web/panel.js:228` solo programa la siguiente lectura si ya había datos en pantalla.
- **Propuesta:** reintentar solo y decir «Tu Raspberry puede estar arrancando».

### A6. Cualquier equipo de la red puede bloquear el acceso
Tras ocho fallos en un minuto, el propietario recibe «Demasiados intentos» desde otro navegador **con la contraseña correcta**.
- **Causa:** el contador de `src/confitura/server.py:95` es común a todos.
- **Propuesta:** contar por dirección y mantener un límite global más alto, porque cada intento consume memoria.

### A7. El teclado pierde el sitio cada 15 segundos
El refresco desactiva los botones, incluido «Salir», y el foco desaparece. Pulsar Intro después no hace nada. Ocurre en Chromium y Firefox.
- **Causa:** `web/panel.js:202`.
- **Propuesta:** no desactivar los botones en el refresco automático. Con un servidor lento, «Salir» queda bloqueado hasta 10 segundos.

## Panel: gravedad media

| N.º | Qué ocurre | Propuesta |
| --- | --- | --- |
| M1 | Jerga: `eth0`, `apt-daily.timer`, «unidades», «enlace», ZRAM, «bucle local» | «Cable de red», «Wi-Fi», «Actualizaciones automáticas». Lo técnico, en «Detalles avanzados» |
| M2 | No hay una conclusión: el título es `raspberrypi` | «Todo va bien» o «Hay 2 cosas que revisar», como ya hace la maqueta |
| M3 | El código de 16 caracteres no admite mayúsculas; pegado con espacios se recorta | Normalizarlo y mostrarlo en grupos cortos |
| M4 | Código erróneo y caducado dan el mismo mensaje y mandan reinstalar | Distinguirlos. Si es una errata, pedir que se revise |
| M5 | Una pestaña antigua en el alta muestra «Los datos no están actualizados» cuando la cuenta ya existe (error 409) | «La cuenta ya está creada. Inicia sesión» |
| M6 | Sin red, «Salir» falla con un mensaje genérico y no aclara que la sesión sigue abierta | «No se ha podido cerrar la sesión» |
| M7 | «Sin conexión» se usa también para un error interno; las cifras antiguas no se atenúan | Separar los casos y atenuar los datos viejos |
| M8 | «Entrar» y «Actualizar» no indican progreso; el error anterior sigue visible al reintentar | «Comprobando…» y limpiar el aviso al enviar |
| M9 | «Servicios» solo vigila ocho unidades. Faltan Lidarr, Prowlarr, Bazarr, Kavita, MiniDLNA y otras que instala Confiraspa | Ampliar la lista o decir cuáles se vigilan |
| M10 | Con Docker, «10 con enlace e IP»; en móvil la página pasa de 3800 px | Agrupar las redes virtuales y ocultar IPv6 por defecto |
| M11 | El panel no dice que es solo de consulta, no tiene ayuda ni enlaces | Explicarlo y enlazar una guía |

## Panel: gravedad baja

- El tema elegido se pierde al recargar y se ignora la preferencia clara del sistema. La maqueta sí lo recuerda.
- El título de la pestaña no cambia con los avisos ni muestra el nombre del equipo. No hay icono.
- El historial pone lo más reciente al final y no registra los cortes de conexión.
- Se mezclan formatos: «47,2 °C» y «87.9 KiB/s». Mejor GB y un decimal que «647,18 MiB».
- Los refrescos borran la selección, así que copiar una IP puede fallar.
- «Midiendo…» dura 15 segundos en la primera visita. Una segunda lectura a los 2 segundos lo resolvería.
- Con contraste forzado el sol pierde las franjas. El texto se mantiene.

## Instalación y documentación

| N.º | Gravedad | Qué ocurre | Propuesta |
| --- | --- | --- | --- |
| I1 | Alta | README y guía piden «una copia de esta rama», pero no dicen cómo obtenerla ni cómo entrar por SSH | Guía desde cero: grabar la tarjeta, conectar, copiar y pegar |
| I2 | Alta | Hay dos instaladores. `install.sh` y `bootstrap.sh`, en la raíz, son los de Confiraspa y cambian discos, usuarios y cortafuegos | Moverlos o pedir confirmación explicando cuál es cuál. Es un cambio de arquitectura que hay que acordar |
| I3 | Alta | El aviso de seguridad del navegador no se anuncia al terminar de instalar; hay que comparar 64 dígitos hexadecimales | Explicar en la terminal qué se verá y qué pulsar |
| I4 | Alta | Sin IP privada, el instalador anuncia `https://127.0.0.1:8443/` como disponible. Así figura en el registro del laboratorio. Desde otro equipo no funciona | Avisar de que falta red y no presentarlo como éxito |
| I5 | Media | Si se escribe `http://`, la conexión se corta sin explicación | Responder con una redirección o una página de ayuda |
| I6 | Media | Desde Tailscale (100.64.0.0/10) o IPv6 no se admite el acceso; el error del servidor es «403: Forbidden», en inglés | Página en español que explique el motivo |
| I7 | Media | Si cambia la IP, dejan de valer la dirección y el certificado | Incluir `nombre.local` en el mensaje y el certificado, y recomendar reservar la IP |
| I8 | Media | `--help` responde solo «Uso: …» y termina con error. `--dry-run` no avisa de que el equipo no es una Raspberry | Ayuda real y comprobaciones previas en la simulación |
| I9 | Baja | La instalación muestra la salida de APT en inglés, sin pasos ni duración | «Paso 2 de 4: instalando componentes» |

## Maqueta: corregir antes de convertirla en producto

| N.º | Gravedad | Qué ocurre | Propuesta |
| --- | --- | --- | --- |
| D1 | Alta | Para borrar un disco se pide un código que está escrito justo debajo. No obliga a mirar el disco | No mostrarlo, o pedir el nombre del disco y recordar lo que se perderá |
| D2 | Media | Se puede instalar Sonarr sin Transmission, y nada avisa de que no podrá descargar | Explicar dependencias y proponer lo que falta |
| D3 | Media | El buscador no encuentra «peliculas» ni «musica» sin tilde, ni «backup» | Ignorar tildes y añadir sinónimos |
| D4 | Media | «Parar» Samba actúa al primer clic, sin decir que se cortan las carpetas de la familia | Confirmar o permitir deshacer |
| D5 | Media | Recargar pierde el asistente; el botón Atrás del navegador sale de él | Guardar el avance y dar una dirección a cada paso |
| D6 | Media | En móvil el menú no indica que hay más; la sección activa puede quedar fuera de la vista | Desplazarlo hasta la sección activa y sugerir continuidad |
| D7 | Media | Tras terminar el asistente, Estado sigue mostrando `raspberrypi` y apps no elegidas | Reflejar lo elegido o aclararlo en ese momento |
| D8 | Baja | El usuario vacío se convierte en «familia» sin avisar | Mostrar un error |
| D9 | Baja | Cambiar el idioma dice «correcto», pero todo sigue en español | Quitar la opción hasta que funcione |
| D10 | Baja | «Mocha» y «Latte» no dicen qué hacen; `j_4c2f` y `health.run` están a la vista | «Oscuro» y «Claro»; códigos solo en el detalle |

## Orden recomendado

1. **Que no engañe ni bloquee:** A1, A2, A5, A6 y A7, con M4, M5 y M8. Son cambios acotados en el panel y la API.
2. **Que se pueda entrar siempre:** A3, A4, M3, I3 e I4.
3. **Que se entienda:** M1, M2 e I1.
4. **Acordar antes:** I2 y la confirmación de borrado de D1.

Después conviene observar a tres o cinco personas sin experiencia. Tareas: instalar, entrar, decir si el servidor está bien y averiguar qué aplicación ha fallado.
