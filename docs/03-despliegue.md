# Despliegue

## 1. Contenedores (`Dockerfile`)

Cada componente se empaqueta en su propia imagen mínima basada en Debian `bookworm`:

### Trabajador (`trabajador/Dockerfile`)

Se utiliza una construcción multietapa (*multi-stage build*) para compilar el motor en C++ sin llevar el compilador ni las herramientas de desarrollo a la imagen final:

- **Etapa 1 (`compilador`, `debian:bookworm-slim`)**: instala `g++` y `make`, copia `motor/Makefile` y `motor/src/`, y ejecuta `make motor` (compilando con `-std=c++17 -O2 -Wall -Wextra -fopenmp`). Usar la misma base `debian:bookworm-slim` garantiza compatibilidad de ABI con `libstdc++.so.6` de la etapa final (durante las pruebas iniciales, compilar con `gcc:13-bookworm` falló en `/readyz` por requerir `GLIBCXX_3.4.32`, ausente en `python:3.11-slim-bookworm`).
- **Etapa 2 (`python:3.11-slim-bookworm`)**: instala únicamente `libgomp1` (biblioteca de ejecución de OpenMP), copia el binario `/usr/local/bin/motor` y `trabajador/servidor.py`, expone el puerto `8000` y fija `OMP_NUM_THREADS=2` por defecto.

### Despachador (`despachador/Dockerfile`)

Parte de `python:3.11-slim-bookworm`, copia `despachador.py` y no requiere dependencias externas (usa exclusivamente la biblioteca estándar de Python: `concurrent.futures`, `urllib.request`, `csv`, `pathlib`). Configura por defecto `URL_TRABAJADOR=http://trabajador:8000`, `CONCURRENCIA=8`, `FILTROS=gris,gaussiano,sobel,otsu`, `NUM_IMAGENES=64` y `TAMANO_IMAGEN=1024`.

## 2. Despliegue local con Docker Compose

El archivo [`deploy/local/docker-compose.yml`](../deploy/local/docker-compose.yml) levanta el servicio completo con una sola orden:

```yaml
services:
  trabajador:
    build:
      context: ../..
      dockerfile: trabajador/Dockerfile
    environment:
      OMP_NUM_THREADS: "${OMP_NUM_THREADS:-2}"
    healthcheck:
      test:
        [
          "CMD",
          "python",
          "-c",
          "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=2)",
        ]
      interval: 5s
      timeout: 3s
      retries: 5
      start_period: 3s

  despachador:
    build:
      context: ../../despachador
      dockerfile: Dockerfile
    environment:
      URL_TRABAJADOR: "http://trabajador:8000"
      CONCURRENCIA: "${CONCURRENCIA:-8}"
      FILTROS: "${FILTROS:-gris,gaussiano,sobel,otsu}"
      NUM_IMAGENES: "${NUM_IMAGENES:-64}"
      TAMANO_IMAGEN: "${TAMANO_IMAGEN:-1024}"
      ENTORNO: "local"
      TRABAJADORES: "${TRABAJADORES:-1}"
    volumes:
      - lote:/datos
    depends_on:
      trabajador:
        condition: service_healthy

volumes:
  lote:
```

Puntos clave de la configuración:

- **Contexto de construcción**: `trabajador` construye desde la raíz del repositorio (`../..`) para poder compilar `motor/` dentro del contenedor sin duplicar código fuente.
- **Sonda de salud (`healthcheck`)**: el despachador espera a que el trabajador responda `200 OK` en `/readyz` (`condition: service_healthy`), asegurando que el binario del motor está listo antes de despachar el lote.
- **Volumen exclusivo**: el volumen `lote:/datos` solo se monta en `despachador`. Si `/datos/entrada/` está vacío en una ejecución limpia, el despachador genera automáticamente el lote de 64 imágenes PPM de $1024 \times 1024$ antes de iniciar el cronómetro, de modo que el servicio corre sin pasos manuales adicionales.

### Órdenes de ejecución local

```bash
# Con 1 trabajador
docker compose -f deploy/local/docker-compose.yml up --build --scale trabajador=1 --abort-on-container-exit --exit-code-from despachador

# Con 4 trabajadores
docker compose -f deploy/local/docker-compose.yml up --build --scale trabajador=4 --abort-on-container-exit --exit-code-from despachador
```

## 3. Despliegue en la nube con Google Kubernetes Engine (GKE)

Toda la configuración del clúster está declarada en manifiestos YAML versionados dentro de [`deploy/nube/`](../deploy/nube/):

| Archivo | Recurso | Función |
|---|---|---|
| `00-configmap.yaml` | `ConfigMap` (`config-servicio`) | Centraliza `OMP_NUM_THREADS="2"`, `FILTROS="gris,gaussiano,sobel,otsu"`, `CONCURRENCIA="8"`, `URL_TRABAJADOR`, `NUM_IMAGENES` y `TAMANO_IMAGEN` |
| `01-trabajador-deployment.yaml` | `Deployment` (`trabajador`) | Despliega **3 réplicas** del trabajador desde Artifact Registry con etiqueta inmutable, sondas `livenessProbe` (`/healthz`) y `readinessProbe` (`/readyz`), y `requests`/`limits` |
| `02-trabajador-service.yaml` | `Service` (`trabajador`, `ClusterIP`) | Publica el trabajador dentro del clúster en `http://trabajador:8000` y reparte las conexiones entre las réplicas listas |
| `03-almacenamiento-pvc.yaml` | `PersistentVolumeClaim` (`lote-pvc`) | Solicita `2Gi` en modo `ReadWriteOnce` para `entrada/` y `salida/` |
| `04-despachador-job.yaml` | `Job` (`despachador`) | Ejecuta el lote hasta completarlo (`restartPolicy: OnFailure`), montando `lote-pvc` en `/datos` |

### Justificación de `requests` y `limits`

| Contenedor | `requests.cpu` | `limits.cpu` | `requests.memory` | `limits.memory` |
|---|---|---|---|---|
| `trabajador` | `1000m` (1 vCPU) | `2000m` (2 vCPU) | `512Mi` | `1Gi` |
| `despachador` | `500m` (0,5 vCPU) | `1000m` (1 vCPU) | `256Mi` | `512Mi` |

- **Trabajador**: cada réplica corre con `OMP_NUM_THREADS=2`. Un límite de `2000m` permite que los dos hilos OpenMP ejecuten sin *CPU throttling*, mientras que la reserva de `1000m` garantiza al menos un núcleo físico/vCPU completo para el planificador de Kubernetes. En memoria, una imagen de $1024 \times 1024$ ocupa $\approx 3{,}14\text{ MB}$ (y $4096 \times 4096$ ocupa $\approx 50{,}3\text{ MB}$), más los arreglos intermedios en `double` del gaussiano separable y Sobel; `512Mi` de reserva y `1Gi` de límite dan margen suficiente para el proceso Python, el subproceso `motor` y los archivos temporales sin riesgo de `OOMKilled`.
- **Despachador**: su trabajo es principalmente de E/S (lectura/escritura en disco y envío/recepción HTTP concurrente con 8 hilos); `500m`–`1000m` de CPU y `256Mi`–`512Mi` de memoria bastan para mantener 8 peticiones en vuelo de $\approx 3{,}14\text{ MB}$ cada una ($\approx 25\text{ MB}$ activos).

### Evidencia del despliegue en GKE, gasto del crédito y apagado

> *Pendiente de ejecutar con el proyecto de GCP del equipo (requiere conexión al proyecto en Google Cloud / ejecución del flujo de GitHub Actions):*
> - Salida de `kubectl get pods,svc,pvc,jobs` con 3 réplicas del trabajador y el `Job` del despachador completado.
> - Mediciones de *throughput* en GKE con 1 y 3 réplicas (agregar filas `gke,1,...` y `gke,3,...` en `mediciones/servicio.csv`).
> - Gasto total reportado en el tablero de facturación de Google Cloud.
> - Orden de eliminación del clúster (`gcloud container clusters delete <CLUSTER> --region <REGION> --quiet`) y evidencia de que quedó eliminado (`gcloud container clusters list`).

## 4. Medición de *throughput* (local y nube)

Las mediciones locales se ejecutaron en una máquina con procesador **AMD Ryzen 5 5600H** (6 núcleos físicos, 12 hilos lógicos, Docker Desktop con 12 vCPUs y 7,46 GiB de RAM) sobre el lote estándar de **64 imágenes de $1024 \times 1024$**, cadena `gris,gaussiano,sobel,otsu`, `OMP_NUM_THREADS=2` y `CONCURRENCIA=8`. Los datos crudos están en [`mediciones/servicio.csv`](../mediciones/servicio.csv).

| Entorno | Trabajadores | Hilos/trabajador | Concurrencia | Imágenes | Tiempo total (s) | *Throughput* (img/s) | Tiempo medio motor (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Local (Compose) | 1 | 2 | 8 | 64 | 3,7005 | **17,29** | 48,48 |
| Local (Compose) | 4 | 2 | 8 | 64 | 1,7009 | **37,63** | 80,36 |
| Nube (GKE) | 1 | 2 | 8 | 64 | *Pendiente* | *Pendiente* | *Pendiente* |
| Nube (GKE) | 3 | 2 | 8 | 64 | *Pendiente* | *Pendiente* | *Pendiente* |

### Análisis del escalado local

Al pasar de 1 a 4 trabajadores locales con `OMP_NUM_THREADS=2`, el *throughput* sube de **17,29 img/s** a **37,63 img/s** (un factor de **$2{,}18\times$**, no $4\times$). El tiempo promedio interno del motor por imagen aumentó de **48,48 ms** a **80,36 ms** ($1{,}66\times$ más lento por imagen individual). Esto confirma lo esperado en una máquina compartida:

1. **Saturación de núcleos físicos y SMT**: 4 trabajadores × 2 hilos = 8 hilos de cómputo intensivo corriendo simultáneamente sobre 6 núcleos físicos (12 hilos lógicos), por lo que varios hilos comparten unidades de ejecución vía SMT.
2. **Contención de memoria y caché L3**: cuatro procesos `motor` recorriendo filtros de tipo *stencil* (gaussiano y Sobel) al mismo tiempo compiten por el ancho de banda de memoria y la caché compartida L3.
3. **E/S y red en la misma máquina**: el único despachador lee $\approx 201\text{ MB}$ de PPM, los envía por la red virtual de Docker y escribe $\approx 67\text{ MB}$ de PGM en el mismo disco y CPU.

Dar más hilos a una réplica conviene cuando se busca reducir la **latencia** de una sola imagen grande (mientras el filtro escale bien en OpenMP), mientras que añadir más réplicas conviene cuando se busca maximizar el ***throughput* de un lote** de múltiples imágenes independientes y se cuenta con nodos/núcleos separados donde las réplicas no compitan por la misma memoria y caché.

## 5. Automatización con GitHub Actions y calidad con SonarQube

> *Sección asignada a Persona A (flujo de GitHub Actions, autenticación WIF/llave, evidencia del rollout y configuración/hallazgos de SonarQube).*
