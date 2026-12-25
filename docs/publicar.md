# Publicar una versión de Confitura

Cada versión es un paquete firmado en las releases de GitHub. Las Raspberry instaladas solo aceptan paquetes firmados con la clave de Confitura. Este documento describe cómo prepararlos. Todavía no se ha publicado ninguna versión.

## La clave de firma

Se crea una sola vez, en un equipo de confianza. La parte privada no debe entrar en el repositorio, en la CI ni en una Raspberry.

```bash
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -aes-256-cbc -out confitura-firma.pem
```

OpenSSL pide una contraseña para cifrarla. Después se extrae la parte pública, que sí va en el repositorio

```bash
openssl pkey -in confitura-firma.pem -pubout -out deploy/release.pem
```

Guarda una copia de la clave privada y de su contraseña fuera del equipo.

- **Si se pierde**, las Raspberry instaladas no aceptarán más versiones. Habrá que repetir en ellas la instalación por SSH con una clave nueva.
- **Si la obtiene otra persona**, podría firmar una versión que se instalaría como root. Haría falta además que la publicase en el repositorio. No hay forma de revocarla a distancia.
- **Para cambiarla**, publica una versión firmada con la clave antigua que incluya la nueva en `deploy/release.pem`.

Sin `deploy/release.pem`, Confitura funciona igual, pero el panel indica que no puede actualizarse.

## Preparar el paquete

1. Cambia `src/confitura/VERSION`. Admite `0.1.0` y las versiones de prueba `0.1.0-alpha.1`, `0.1.0-beta.1` y `0.1.0-rc.1`.
2. Haz commit. El empaquetador rechaza los cambios sin confirmar, y el mismo commit produce siempre el mismo archivo.
3. Prepara el paquete en una carpeta que exista

   ```bash
   bash deploy/package.sh confitura-firma.pem ~/publicar
   ```

4. Crea en GitHub una release con la etiqueta `confitura-v` seguida de la versión y sube los dos archivos, `.tar.gz` y `.tar.gz.sig`.

Las releases de Confiraspa comparten repositorio. Confitura solo mira las que llevan su etiqueta y los dos archivos. Una Raspberry con una versión estable no recibe versiones de prueba. Una con versión de prueba recibe la más nueva de cualquier tipo.

## Condiciones para que se pueda volver atrás

- `deploy/install.sh --actualizar` debe seguir existiendo y devolver un error si algo falla: lo ejecuta la versión anterior.
- La copia previa incluye el programa, `/etc/confitura`, las unidades `confitura*` y las bases de datos del panel y del historial. Si una versión cambia otros archivos durante la instalación, hay que añadirlos a `TRACKED` en una versión anterior a esa.
