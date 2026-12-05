# Arquitectura del servicio

## 1. Componentes e interacción

El servicio de procesamiento por lotes se divide en tres componentes desacoplados, cada uno empaquetado en su propio contenedor:

1. **Trabajador (`trabajador/`)**: contiene el binario compilado del motor en C++17 con OpenMP (`/usr/local/bin/motor`) y una capa delgada HTTP en Python (`servidor.py`, biblioteca estándar `http.server.ThreadingHTTPServer`). Recibe una imagen en crudo y la cadena de filtros, invoca el motor con `--tiempo` y devuelve la imagen procesada junto con las métricas de ejecución en cabeceras HTTP. Es el único componente que se replica.
2. **Despachador (`despachador/`)**: programa en Python (`despachador.py`) que lee el lote de imágenes desde el almacenamiento, envía múltiples peticiones en vuelo mediante `concurrent.futures.ThreadPoolExecutor`, recibe las salidas procesadas, las persiste en disco y reporta el *throughput* del lote.
3. **Almacenamiento**: volumen con los directorios `entrada/` y `salida/` (`lote` en Docker Compose; `PersistentVolumeClaim` `lote-pvc` en Kubernetes). Lo monta **exclusivamente el despachador**.

```mermaid
flowchart LR
    subgraph Storage["Almacenamiento (volumen /datos)"]
        IN["entrada/<br/>(*.ppm)"]
        OUT["salida/<br/>(*.pgm)"]
    end

    subgraph Cluster["Red de Compose / Clúster GKE"]
        DISP["Despachador<br/>(Python, 1 réplica / Job)<br/>ThreadPoolExecutor"]
        SVC["Service / DNS<br/>http://trabajador:8000"]
        W1["Trabajador 1<br/>(HTTP + motor C++ OpenMP)"]
        W2["Trabajador 2<br/>(HTTP + motor C++ OpenMP)"]
        W3["Trabajador N<br/>(HTTP + motor C++ OpenMP)"]
    end

    IN -->|lee lote| DISP
    DISP -->|escribe resultados| OUT
    DISP -->|"POST /procesar?filtros=..."| SVC
    SVC --> W1
    SVC --> W2
    SVC --> W3
```

## 2. Contrato HTTP del trabajador

El trabajador escucha en el puerto `8000` (configurable mediante `PORT`) y expone tres rutas:

| Ruta | Método | Propósito | Códigos de estado |
|---|---|---|---|
| `/procesar?filtros=<lista>` | `POST` | Aplica la cadena de filtros sobre la imagen recibida en el cuerpo | `200 OK`, `400 Bad Request` |
| `/healthz` | `GET` | Sonda de *liveness*: verifica que el servidor HTTP esté vivo | `200 OK` |
| `/readyz` | `GET` | Sonda de *readiness*: verifica que el binario del motor exista, sea ejecutable y responda | `200 OK`, `503 Service Unavailable` |

Cualquier otra ruta responde `404 Not Found`.

### Ejemplo de petición y respuesta de `POST /procesar`

**Petición:**

```http
POST /procesar?filtros=gris,gaussiano,sobel,otsu HTTP/1.1
Host: trabajador:8000
Content-Type: application/octet-stream
Connection: close

<bytes en crudo del archivo PPM de entrada>
```

**Respuesta exitosa:**

```http
HTTP/1.1 200 OK
Content-Type: application/octet-stream
Content-Length: 1048591
X-Tiempo-Ms: 42.15
X-Hilos: 2
Connection: close

<bytes en crudo del archivo PGM de salida>
```

**Validación y rechazo (`400 Bad Request`):**

- Si falta el parámetro `filtros`, si la lista está vacía o si incluye un filtro desconocido (fuera de `gris`, `caja`, `gaussiano`, `sobel`, `otsu`, `ecualizar`), la capa HTTP rechaza la petición con `400 Bad Request` antes de invocar al motor.
- Si el cuerpo está vacío, no tiene `Content-Length` válido, la imagen está corrupta o la secuencia de filtros es incompatible con el número de canales de la imagen (por ejemplo, aplicar `sobel` sobre una imagen RGB de 3 canales sin pasar antes por `gris`), el motor termina con código distinto de cero y el trabajador devuelve `400 Bad Request` con el motivo en texto plano.

### Concurrencia interna del trabajador

El servidor usa `ThreadingHTTPServer` para que las sondas `/healthz` y `/readyz` respondan de inmediato incluso mientras hay una imagen en procesamiento. Sin embargo, la ejecución del binario `motor` se protege con un semáforo (`MAX_CONCURRENCIA_MOTOR`, por defecto `1`) para evitar sobre-suscripción de hilos OpenMP dentro de una misma réplica: así cada contenedor aprovecha exactamente sus `OMP_NUM_THREADS` hilos sin competir contra otro proceso `motor` en el mismo pod.

## 3. Cómo reparte el lote el despachador

El despachador desconoce cuántas réplicas de trabajador existen y dónde corren. Siempre envía sus peticiones al mismo nombre lógico configurado en `URL_TRABAJADOR` (`http://trabajador:8000`):

- En **Docker Compose**, la resolución DNS interna de la red reparte las conexiones entre todos los contenedores levantados con `--scale trabajador=N`.
- En **Kubernetes**, el `Service` `trabajador` de tipo `ClusterIP` balancea el tráfico TCP entre los *endpoints* que pasan la sonda `/readyz`.

Para mantener varias peticiones en vuelo, el despachador usa `concurrent.futures.ThreadPoolExecutor` con un límite de concurrencia controlado por la variable de ambiente `CONCURRENCIA` (por defecto `8`). Cada petición envía la cabecera `Connection: close` para evitar que el reuso de una misma conexión TCP (*keep-alive*) fije todas las imágenes en una sola réplica; de este modo cada petición se reparte de forma uniforme entre todos los trabajadores disponibles.

Al terminar el lote, el despachador calcula el tiempo total de pared $T_{\text{lote}}$ y el *throughput*:

$$\text{Throughput} = \frac{N_{\text{imágenes}}}{T_{\text{lote}}}$$

y registra el resultado en formato CSV con las columnas `entorno,trabajadores,concurrencia,imagenes,segundos`.

## 4. Decisiones de diseño

### Por qué las imágenes viajan en crudo y no en JSON con base64

Los archivos PPM y PGM sin compresión ocupan varios megabytes por imagen (un PPM de $1024 \times 1024$ pesa $\approx 3{,}14\text{ MB}$ y uno de $4096 \times 4096$ pesa $\approx 50{,}3\text{ MB}$). Encapsularlos en JSON codificados en base64 introduce dos penalizaciones innecesarias:

1. **Sobrecosto de tamaño del 33 %**: base64 representa cada 3 bytes binarios con 4 caracteres ASCII, aumentando en un tercio el volumen transferido por red en cada petición y en cada respuesta.
2. **Sobrecosto de CPU y memoria**: obliga a codificar, serializar JSON, deserializar y decodificar en cada petición, duplicando temporalmente los búferes en memoria en Python.

Enviar los bytes directamente en el cuerpo HTTP con `Content-Type: application/octet-stream` y devolver los metadatos (`X-Tiempo-Ms` y `X-Hilos`) en cabeceras HTTP elimina ambas penalizaciones y mantiene el contrato simple.

### Por qué el almacenamiento lo monta solo el despachador

Los trabajadores **no montan el volumen compartido** ni acceden a `entrada/` o `salida/`. Esta decisión tiene tres ventajas directas:

1. **Replicación sin estado (*stateless*)**: cualquier trabajador puede atender cualquier imagen sin coordinación, bloqueos de archivos ni condiciones de carrera sobre el disco.
2. **Portabilidad en Kubernetes**: en GKE los discos persistentes estándar (`PersistentVolumeClaim`) usan modo `ReadWriteOnce` (RWO), que solo permite montar el volumen en un nodo a la vez. Si los trabajadores necesitaran montarlo, no podrían distribuirse libremente entre nodos sin aprovisionar un sistema de archivos compartido (como Filestore/NFS).
3. **Aislamiento de fallos**: cada petición trabaja sobre archivos temporales locales del contenedor que se eliminan al terminar la invocación; si un trabajador se reinicia, no deja salidas parciales ni corrompe el almacenamiento del lote.
