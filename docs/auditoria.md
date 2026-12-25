# Auditoría de privilegios

Revisión de diciembre de 2026 para [#41](https://github.com/juanajok/confiraspa-v2/issues/41), sobre el código con copias y actualización ya integradas. Cubre autenticación, sesiones, ejecutor, permisos y registros. Dos revisiones independientes leyeron el código y reprodujeron los fallos, y una tercera revisó los arreglos.

**No sustituye a una auditoría externa ni a las pruebas en una placa física**, que siguen pendientes.

## Atacantes considerados

| Quién | Qué puede hacer de partida |
| --- | --- |
| Equipo de la red local | Conectarse al puerto 8443, con varias direcciones |
| Página web en el navegador del propietario | Enviar peticiones desde ese navegador |
| Panel comprometido | Pedir operaciones al ejecutor y escribir en `/var/lib/confitura` |
| Usuario local sin privilegios | Crear archivos en `/run/lock` y en los discos donde tenga permiso |
| Disco preparado | Nombres, etiquetas, enlaces y archivos especiales |

No se encontró forma de entrar sin la contraseña ni de ejecutar órdenes como root desde la red.

## Fallos corregidos

| Fallo | Gravedad | Arreglo |
| --- | --- | --- |
| Al restablecer el acceso, root abría la base de datos del panel. Un panel comprometido podía hacer que SQLite borrara cualquier archivo | Alta | Root solo guarda el código. El panel vacía su carpeta al arrancar |
| Un panel comprometido podía desplazar todas las copias buenas en minutos | Alta | Se conserva la primera copia de cada uno de los últimos siete días |
| Tras actualizar Confitura, la copia diaria quedaba parada hasta reiniciar | Alta | El temporizador vuelve a arrancar |
| Conexiones sin petición, o peticiones encadenadas, agotaban los descriptores o la memoria del panel | Alta | Límites por dirección, en total, de tiempo y de bytes. Una petición por conexión |
| Un equipo con varias direcciones impedía entrar al propietario | Media | Las direcciones que ya han entrado no gastan el cupo común |
| Un usuario local podía ocupar los bloqueos e impedir trabajos y recuperaciones | Media | Se crean al arrancar, a nombre de root |
| Un enlace en el volumen compartido podía exponer `/etc` por Samba al arrancar y cambiar sus permisos | Media | Se comprueba el origen del montaje antes de iniciar Samba |
| Archivos extraños en la carpeta del panel impedían actualizar | Media | Solo se copian los nombres esperados, si son archivos normales |
| Un dispositivo en la Biblioteca hacía fallar todas las copias, sin explicar la causa | Media | Se omiten. Si algo no se puede leer, el aviso lo dice |
| Un disco de Copias preparado bloqueaba consultas o copias | Baja | Se validan nombres, tipos y tamaños |
| Etiquetas con órdenes para la terminal | Baja | Se sustituyen los caracteres de control |

Los fallos de acceso con contraseña incorrecta quedan ahora en el diario del panel, con la dirección y sin la contraseña.

## Comprobado sin fallos

- **Alta.** Código de 64 bits que caduca, guardado como resumen y comparado en tiempo constante. Dos altas simultáneas no crean dos cuentas.
- **Contraseña y sesión.** scrypt con sal. Sesiones de 256 bits en memoria, 12 horas y 16 como máximo. Cookie `__Host-`, `Secure`, `HttpOnly` y `SameSite=Strict`.
- **Navegador.** Sin CSRF, inclusión en marcos ni inyección de contenido. Todo POST exige origen, cabecera propia y JSON.
- **Ejecutor.** Identidad comprobada por el núcleo, protocolo estricto y ningún dato externo en una orden de shell, en `fstab` ni en `smb.conf` sin validar.
- **Secretos.** La contraseña de Samba no aparece en argumentos, historial ni diario. Claves, copias de `fstab` y copias de la Biblioteca solo las lee root.
- **Actualización.** La firma se comprueba antes de abrir el paquete. Se rechazan enlaces, rutas fuera de la carpeta y versiones anteriores.

## Riesgos aceptados

- Un ataque sostenido desde la red local puede dejar el panel lento o fuera de servicio. No afecta a los datos, y queda SSH.
- Tras reiniciar el panel, ninguna dirección figura como conocida. Un ataque de contraseñas en ese momento puede retrasar la entrada del propietario.
- Raspberry Pi OS puede arrancar sin el control de memoria del núcleo. Entonces `MemoryMax` no actúa y solo valen los límites del propio panel.
- Quien pueda escribir en la Biblioteca puede dejar un archivo que impida completar las copias. El panel avisa del fallo.
- Si la raíz del disco de Copias pertenece a otro usuario del equipo, este puede estropear las copias, aunque no leerlas. Confitura formatea los discos a nombre de root.
- [Lo que podría hacer un panel comprometido](ejecutor.md#si-el-panel-queda-comprometido).
