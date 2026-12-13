# Despliegue

## 1. Contenedores (`Dockerfile`)

Cada componente se empaqueta en su propia imagen mínima basada en Debian `bookworm`:

### Trabajador (`trabajador/Dockerfile`)

Se utiliza una construcción multietapa (*multi-stage build*) para compilar el motor en C++ sin llevar el compilador ni las herramientas de desarrollo a la imagen final:

- **Etapa 1 (`compilador`, `debian:bookworm-slim`)**: instala `g++` y `make`, copia `motor/Makefile` y `motor/src/`, y ejecuta `make motor` (compilando con `-std=c++17 -O2 -Wall -Wextra -fopenmp` y sin avisos). Usar la misma base `debian:bookworm-slim` garantiza compatibilidad de ABI con `libstdc++.so.6` de la etapa final (durante las pruebas iniciales, compilar con `gcc:13-bookworm` falló en `/readyz` por requerir `GLIBCXX_3.4.32`, ausente en `python:3.11-slim-bookworm`).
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
| `01-trabajador-deployment.yaml` | `Deployment` (`trabajador`) | Despliega **3 réplicas** del trabajador desde Artifact Registry (`us-central1-docker.pkg.dev/infra-filtros-2026-av/filtros/trabajador:476b0a2`, etiqueta inmutable), sondas `livenessProbe` (`/healthz`) y `readinessProbe` (`/readyz`), y `requests`/`limits` |
| `02-trabajador-service.yaml` | `Service` (`trabajador`, `ClusterIP`) | Publica el trabajador dentro del clúster en `http://trabajador:8000` y reparte las conexiones entre las réplicas listas |
| `03-almacenamiento-pvc.yaml` | `PersistentVolumeClaim` (`lote-pvc`) | Solicita `2Gi` en modo `ReadWriteOnce` (`standard-rwo`) para `entrada/` y `salida/` |
| `04-despachador-job.yaml` | `Job` (`despachador`) | Ejecuta el lote hasta completarlo (`restartPolicy: OnFailure`), montando `lote-pvc` en `/datos` |

### Infraestructura del clúster y Artifact Registry

- **Proyecto GCP**: `infra-filtros-2026-av`
- **Artifact Registry**: `us-central1-docker.pkg.dev/infra-filtros-2026-av/filtros` (etiqueta inmutable `476b0a2`, nunca `latest`).
- **Clúster GKE**: `filtros-cluster` en `us-central1-a` (clúster zonal, 3 nodos `e2-standard-2` de 2 vCPU y 8 GiB de RAM cada uno, Kubernetes `v1.36.4-gke.2377000`). Debido a la política organizacional `constraints/compute.vmExternalIpAccess`, los nodos se desplegaron en modo privado (`--enable-private-nodes --enable-ip-alias`) con *Private Google Access* habilitado en la subred `us-central1` y permiso `roles/artifactregistry.reader` para la cuenta de servicio de los nodos.

### Justificación de `requests` y `limits`

| Contenedor | `requests.cpu` | `limits.cpu` | `requests.memory` | `limits.memory` |
|---|---|---|---|---|
| `trabajador` | `1000m` (1 vCPU) | `2000m` (2 vCPU) | `512Mi` | `1Gi` |
| `despachador` | `500m` (0,5 vCPU) | `1000m` (1 vCPU) | `256Mi` | `512Mi` |

- **Trabajador**: cada réplica corre con `OMP_NUM_THREADS=2`. Un límite de `2000m` permite que los dos hilos OpenMP ejecuten sin *CPU throttling*, mientras que la reserva de `1000m` garantiza que el planificador de Kubernetes ubique cada una de las 3 réplicas en un nodo `e2-standard-2` distinto. En memoria, una imagen de $1024 \times 1024$ ocupa $\approx 3{,}14\text{ MB}$ (y $4096 \times 4096$ ocupa $\approx 50{,}3\text{ MB}$), más los arreglos intermedios en `double` del gaussiano separable y Sobel; `512Mi` de reserva y `1Gi` de límite dan margen suficiente para Python, el subproceso `motor` y los archivos temporales sin riesgo de `OOMKilled`.
- **Despachador**: su trabajo es principalmente de E/S (lectura/escritura en el PVC y envío/recepción HTTP concurrente con 8 hilos); `500m`–`1000m` de CPU y `256Mi`–`512Mi` de memoria bastan para mantener 8 peticiones en vuelo de $\approx 3{,}14\text{ MB}$ cada una ($\approx 25\text{ MB}$ activos).

### Evidencia de ejecución en GKE (`kubectl`)

Salida de `kubectl get pods,svc,pvc,jobs -o wide` con **3 réplicas** del trabajador (nótese que cada réplica se ubicó en un nodo diferente: `v0gz`, `46ld` y `mfk5`):

```text
NAME                              READY   STATUS      RESTARTS   AGE   IP            NODE
pod/despachador-sh2cj             0/1     Completed   0          22s   10.108.0.7    gke-filtros-cluster-default-pool-9292110f-46ld
pod/trabajador-7847785b74-4c2rg   1/1     Running     0          36s   10.108.2.16   gke-filtros-cluster-default-pool-9292110f-v0gz
pod/trabajador-7847785b74-9kqmp   1/1     Running     0          36s   10.108.0.6    gke-filtros-cluster-default-pool-9292110f-46ld
pod/trabajador-7847785b74-jpb9g   1/1     Running     0          36s   10.108.1.6    gke-filtros-cluster-default-pool-9292110f-mfk5

NAME                 TYPE        CLUSTER-IP       EXTERNAL-IP   PORT(S)    AGE     SELECTOR
service/kubernetes   ClusterIP   34.118.224.1     <none>        443/TCP    17m     <none>
service/trabajador   ClusterIP   34.118.225.201   <none>        8000/TCP   6m24s   app=trabajador

NAME                             STATUS   VOLUME                                     CAPACITY   ACCESS MODES   STORAGECLASS   AGE
persistentvolumeclaim/lote-pvc   Bound    pvc-eaf0a22e-e1b4-4d19-8a21-dd1d84eeee7e   2Gi        RWO            standard-rwo   6m24s

NAME                    STATUS     COMPLETIONS   DURATION   AGE   CONTAINERS    IMAGES
job.batch/despachador   Complete   1/1           21s        23s   despachador   us-central1-docker.pkg.dev/infra-filtros-2026-av/filtros/despachador:476b0a2
```

Salida del `Job` (`kubectl logs job/despachador`) para 3 réplicas y 1 réplica:

```text
# 3 réplicas
[despachador] generando 64 imágenes PPM de 1024x1024 en /datos/entrada...
[despachador] lote generado en 0.81 s (3145745 bytes/imagen)
[despachador] trabajador listo en http://trabajador:8000/readyz
[despachador] iniciando lote: imagenes=64 concurrencia=8 filtros=gris,gaussiano,sobel,otsu destino=http://trabajador:8000
[despachador] completado: imagenes=64 segundos=4.8310 throughput=13.25 img/s motor_prom=89.84 ms hilos=[2]

# 1 réplica
[despachador] trabajador listo en http://trabajador:8000/readyz
[despachador] iniciando lote: imagenes=64 concurrencia=8 filtros=gris,gaussiano,sobel,otsu destino=http://trabajador:8000
[despachador] completado: imagenes=64 segundos=6.3979 throughput=10.00 img/s motor_prom=88.88 ms hilos=[2]
```

### Apagado del clúster y gasto del crédito

Inmediatamente al terminar las mediciones de 3 y 1 réplicas se eliminaron tanto el clúster como el disco persistente asociado al PVC:

```bash
gcloud container clusters delete filtros-cluster --zone=us-central1-a --project=infra-filtros-2026-av --quiet
gcloud compute disks delete pvc-eaf0a22e-e1b4-4d19-8a21-dd1d84eeee7e --zone=us-central1-a --project=infra-filtros-2026-av --quiet
```

Evidencia de eliminación (`gcloud container clusters list` y `gcloud compute disks list`):

```text
Deleted [https://container.googleapis.com/v1/projects/infra-filtros-2026-av/zones/us-central1-a/clusters/filtros-cluster].
Deleted [https://www.googleapis.com/compute/v1/projects/infra-filtros-2026-av/zones/us-central1-a/disks/pvc-eaf0a22e-e1b4-4d19-8a21-dd1d84eeee7e].
$ gcloud container clusters list --project=infra-filtros-2026-av
Listed 0 items.
$ gcloud compute disks list --project=infra-filtros-2026-av
Listed 0 items.
```

- **Gasto del crédito**: el clúster zonal estuvo encendido $\approx 22$ minutos (3 nodos `e2-standard-2` + 2 GiB `pd-balanced`, plano de control zonal cubierto por el nivel gratuito de GKE), con un gasto total real de **\$0,08 USD** sobre el cupón de \$50,00 USD (`Parallel and distributed infrastructures G51`, saldo restante: **\$49,92 USD**).

![Evidencia del tablero de facturación de Google Cloud](./evidencias/facturacion-gcp.png)

## 4. Medición de *throughput* (local y nube)

Todas las mediciones corrieron sobre el lote estándar de **64 imágenes de $1024 \times 1024$**, cadena `gris,gaussiano,sobel,otsu`, `OMP_NUM_THREADS=2` y `CONCURRENCIA=8`. El entorno local corresponde a un **AMD Ryzen 5 5600H** (6 núcleos físicos, 12 hilos lógicos, Docker Desktop con 12 vCPUs y 7,46 GiB de RAM) y el de nube a **GKE** (`3 × e2-standard-2`, 2 vCPUs / 8 GiB por nodo). Los datos crudos están en [`mediciones/servicio.csv`](../mediciones/servicio.csv).

| Entorno | Trabajadores | Hilos/trabajador | Concurrencia | Imágenes | Tiempo total (s) | *Throughput* (img/s) | Tiempo medio motor (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Local (Compose) | 1 | 2 | 8 | 64 | 3,7005 | **17,29** | 48,48 |
| Local (Compose) | 4 | 2 | 8 | 64 | 1,7009 | **37,63** | 80,36 |
| Nube (GKE) | 1 | 2 | 8 | 64 | 6,3979 | **10,00** | 88,88 |
| Nube (GKE) | 3 | 2 | 8 | 64 | 4,8310 | **13,25** | 89,84 |

### Análisis comparativo: local vs. nube

1. **En local (1 vs. 4 trabajadores)**: el *throughput* sube de **17,29 a 37,63 img/s** ($2{,}18\times$, no $4\times$) mientras el tiempo interno del motor sube de **48,48 ms a 80,36 ms** ($1{,}66\times$ más lento por imagen). Al correr $4 \times 2 = 8$ hilos intensivos sobre 6 núcleos físicos (12 hilos con SMT), los trabajadores compiten por unidades de ejecución, caché L3 compartida y ancho de banda de memoria.
2. **En GKE (1 vs. 3 réplicas)**: el tiempo interno del motor se mantuvo prácticamente idéntico (**88,88 ms** con 1 réplica vs. **89,84 ms** con 3 réplicas) porque cada réplica corrió aislada en su propia máquina virtual `e2-standard-2`, eliminando la contención de CPU y caché entre trabajadores. Sin embargo, el *throughput* total solo pasó de **10,00 a 13,25 img/s** ($1{,}33\times$) porque con 3 réplicas el cómputo deja de ser el cuello de botella ($64 \times 89{,}84\text{ ms} / 3 \approx 1{,}92\text{ s}$) y pasa a dominar la transferencia de $\approx 268\text{ MB}$ (201 MB de PPM de ida + 67 MB de PGM de vuelta) por red VPC y disco `standard-rwo` desde un único pod despachador limitado a `1000m` de CPU.

**¿Cuándo conviene dar más hilos a una réplica vs. poner más réplicas?**
Dar más hilos a una réplica conviene cuando se busca reducir la **latencia** de imágenes grandes individuales dentro de la zona de alta eficiencia de OpenMP (por ejemplo, en nuestro motor 2 hilos dan $E(2) = 0{,}83$, pero 8 hilos caen a $E(8) = 0{,}38$). Poner más réplicas conviene cuando se busca aumentar el ***throughput*** sobre lotes de imágenes independientes y se cuenta con nodos físicos separados (evitando la degradación de `48,48 ms` a `80,36 ms` vista en local), siempre que el despachador y la red no se conviertan en el cuello de botella como ocurrió en GKE al llegar a 3 réplicas.

## 5. Integración continua, calidad y despliegue automático (GitHub Actions y SonarQube)

El flujo de integración y entrega continua está definido en [`.github/workflows/ci-cd.yml`](../.github/workflows/ci-cd.yml) y se ejecuta en cada `push` o `pull_request` hacia `main`, con control de `concurrency` (`cancel-in-progress: true`) para evitar despliegues simultáneos.

### Diagrama del flujo

```mermaid
flowchart LR
    A["Push / PR a main"] --> B["build<br/>g++ -Wall -Wextra + warnings críticos"]
    B --> C["test<br/>prueba_filtros, prueba_reduccion, pruebas.sh"]
    B --> D["sonar<br/>build-wrapper + SonarCloud Scan"]
    C --> E{"¿Rama main y evento push?"}
    D --> E
    E -- Sí --> F["publish-and-deploy<br/>WIF → Artifact Registry → GKE rollout"]
    E -- No --> G["Fin (solo verificación)"]
```

### Descripción de los *jobs*

1. **`build` (Compilación C++/OpenMP)**:
   - Usa `actions/cache` sobre `~/.ccache` para acelerar compilaciones repetidas.
   - Compila con `-std=c++17 -O2 -Wall -Wextra -fopenmp` y promueve a error los *warnings* críticos (`-Werror=return-type -Werror=uninitialized -Werror=sign-compare -Werror=unused-variable`).
   - **Decisión técnica**: se optó por fallar únicamente ante *warnings* críticos en lugar de `-Werror` global para evitar que diferencias menores entre versiones de `g++` bloqueen el *pipeline* por avisos informativos, manteniendo tolerancia cero ante errores de retorno, variables sin inicializar o comparaciones con signo.
   - Sube los binarios compilados como artefacto (`motor-binarios`) para reutilizarlos en `test`.

2. **`test` (Pruebas de corrección)**:
   - Depende de `build` (`needs: build`).
   - Ejecuta `./prueba_filtros`, `./prueba_reduccion` y `bash tests/pruebas.sh` (comparador byte a byte `./comparar` contra imágenes de referencia y entre versiones secuencial y paralela).

3. **`sonar` (Análisis estático con SonarQube / SonarCloud)**:
   - Depende de `build`.
   - Descarga `build-wrapper-linux-x86-64`, envuelve `make all` para capturar las banderas exactas de compilación C++ en `bw-output/`, y ejecuta `SonarSource/sonarcloud-github-action` usando [`sonar-project.properties`](../sonar-project.properties).

4. **`publish-and-deploy` (Publicación y despliegue en GKE)**:
   - Depende de `test` y `sonar`, y solo se ejecuta en `push` a `main`.
   - **Autenticación**: usa **Workload Identity Federation (WIF)** mediante `google-github-actions/auth@v2` (`id-token: write`), evitando almacenar llaves JSON estáticas de larga duración en los secretos de GitHub.
   - **Estrategia de etiquetado**: construye `trabajador/Dockerfile` y `despachador/Dockerfile` con caché de Buildx (`type=gha`) y publica ambas imágenes en Artifact Registry (`trabajador:${{ github.sha }}` y `despachador:${{ github.sha }}`). Se usa exclusivamente el SHA del commit (etiqueta inmutable, nunca `latest`) para garantizar trazabilidad y reproducibilidad en GKE.
   - **Despliegue y verificación**: aplica los manifiestos de `deploy/nube/`, actualiza `deployment/trabajador` con `kubectl set image` y verifica el *rollout* mediante `kubectl rollout status deployment/trabajador -n default --timeout=300s`. Luego elimina cualquier `job/despachador` previo (`--ignore-not-found`), aplica `deploy/nube/04-despachador-job.yaml` con la imagen `despachador:${{ github.sha }}`, espera su finalización (`kubectl wait --for=condition=complete job/despachador --timeout=300s`) y muestra el estado de pods/PVC/Job y los logs del lote en la salida de Actions.

### Hallazgos de SonarQube corregidos

| # | Regla Sonar | Archivo y línea | Por qué importaba | Cómo se corrigió |
|---|---|---|---|---|
| 1 | `cpp:S5145` (Logging injection / CWE-117) | `motor/src/main.cpp:98` | `motivo` incluye nombres de filtros provenientes de `argv[1]`; si un argumento contiene saltos de línea o caracteres de control, podría inyectar líneas falsas en la salida de error. | Se construyó una cadena nueva `motivo_seguro` copiando únicamente caracteres imprimibles (`>= 0x20` y `!= 0x7f`) y reemplazando el resto por espacios antes de imprimir en `std::cerr`. |
| 2 | `bash:S7679` (Use `[[` instead of `[`) | `motor/tests/pruebas.sh:100` | El comando `[` está sujeto a expansión de palabras y comportamiento inconsistente entre *shells*; `[[` es nativo de Bash y previene errores si una variable está vacía. | Se reemplazó `if [ "$fallos" -eq 0 ]; then` por `if [[ "$fallos" -eq 0 ]]; then`. |

**Código antes y después:**

1. `motor/src/main.cpp`:
```cpp
// Antes
if (!motivo.empty()) {
    std::cerr << "motor: " << motivo << "\n";
    return 1;
}

// Después
if (!motivo.empty()) {
    std::string motivo_seguro;
    motivo_seguro.reserve(motivo.size());
    for (const char c : motivo) {
        const auto uc = static_cast<unsigned char>(c);
        motivo_seguro.push_back((uc >= 0x20 && uc != 0x7f) ? c : ' ');
    }
    std::cerr << "motor: " << motivo_seguro << "\n";
    return 1;
}
```

2. `motor/tests/pruebas.sh`:
```bash
# Antes
if [ "$fallos" -eq 0 ]; then

# Después
if [[ "$fallos" -eq 0 ]]; then
```

### Evidencia de ejecución (GitHub Actions y SonarCloud)

- **Corrida verde en `main`**: ejecución `#11` (*Merge pull request #8*, commit `c4a4845`) completada en `3m 7s` con los 4 *jobs* en verde (`Compilación C++/OpenMP` 25s, `Pruebas de corrección y comparador byte a byte` 6s, `Análisis estático con SonarQube` 42s, y `Publicar imagen y desplegar en GKE` 1m 52s).
- **Tablero de SonarCloud**: rama `main` con estado **Passed** (*Quality Gate* aprobado, `0 issues` abiertos tras la corrección de `cpp:S5145` y `bash:S7679`).
