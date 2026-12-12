# Conclusiones

## 1. Filtros de convolución, automatización y calidad (Persona A)

- **Separabilidad del filtro gaussiano**: descomponer la convolución $5 \times 5$ en dos pasadas 1D redujo el costo aritmético por píxel en un **60 %** (de 25 a 10 multiplicaciones), pasando de **687,40 ms** a **303,17 ms** con 1 hilo, manteniendo equivalencia exacta frente a la referencia directa.
- **Validación de corrección**: las pruebas unitarias (`prueba_filtros`) y el comparador byte a byte (`tests/pruebas.sh`) verificaron coincidencia exacta entre las versiones secuenciales y paralelas (`1` y `8` hilos) para gaussiano, Sobel y la cadena completa.
- **CI/CD y calidad de código**: el flujo en GitHub Actions automatizó la compilación con `-Wall -Wextra` (promoviendo *warnings* críticos a error), la ejecución de pruebas, el análisis estático en SonarCloud (con el *Quality Gate* en **Passed** tras corregir `cpp:S5145` y `bash:S7679`) y el despliegue continuo a GKE mediante Workload Identity Federation y etiquetas inmutables (`github.sha`).

## 2. Paralelización y análisis de rendimiento (Persona B)

- **El patrón de cómputo manda sobre el número de hilos**: sobre $4096 \times 4096$ en 4 núcleos físicos / 8 hilos (Ryzen 5 7520U), **Sobel** fue el filtro que mejor escaló ($S(8) = 4{,}48$, $E(8) = 0{,}56$) por su alta intensidad aritmética por byte leído, mientras que el **gaussiano separable** fue el que peor escaló ($S(8) = 2{,}11$, $E(8) = 0{,}26$) y condicionó la cadena completa ($S(8) = 3{,}08$, $E(8) = 0{,}38$), donde pasó de pesar el 37 % con 1 hilo al 55 % con 8 hilos.
- **El perfilador explica la pérdida de escalabilidad**: con `valgrind --tool=cachegrind` se comprobó que el gaussiano separable realiza ~3 veces menos accesos a datos que el directo $5 \times 5$, pero genera **~10 veces más fallos de caché** (tanto en L1 como en el último nivel) debido al búfer intermedio en `double` (128 MiB para $4096 \times 4096$, frente a 4 MiB de L3). Con 1 hilo gana la mejora algorítmica ($2{,}3\times$); con 8 hilos la memoria limita el escalado y la ventaja cae a $1{,}2\times$.
- **Reducciones y Ley de Amdahl**: en el histograma, acumular con `#pragma omp atomic` sobre un arreglo compartido resultó siempre más lento que la versión secuencial (**30,10 ms** con 8 hilos frente a **7,90 ms** secuencial, $0{,}26\times$). Pasar a histogramas privados por hilo eliminó la contención y bajó el tiempo a **1,62 ms** ($4{,}88\times$). En Otsu, el barrido secuencial de 255 umbrales representa menos del **0,018 %** del tiempo total ($S_{\max}(8) \approx 7{,}99$ según Amdahl); la fracción serial efectiva estimada con Karp–Flatt ($e \approx 0{,}22\text{–}0{,}25$) proviene de la asignación/inicialización de memoria y el ancho de banda, no del barrido.

## 3. Servicio distribuido y despliegue en la nube (Persona C)

- **Escalado local vs. aislamiento en GKE**: sobre el lote de 64 imágenes de $1024 \times 1024$ (`OMP_NUM_THREADS=2`, `CONCURRENCIA=8`):
  - En **Docker Compose local** (Ryzen 5 5600H, 6 núcleos / 12 hilos), escalar de 1 a 4 trabajadores elevó el *throughput* de **17,29 a 37,63 img/s** ($2{,}18\times$), pero el tiempo promedio interno del motor se degradó de **48,48 ms a 80,36 ms** ($1{,}66\times$) por contención de núcleos físicos, SMT y caché L3 compartida.
  - En **GKE** (3 nodos `e2-standard-2` aislados), el tiempo interno del motor se mantuvo constante (**88,88 ms** con 1 réplica vs. **89,84 ms** con 3 réplicas) gracias al aislamiento en máquinas virtuales distintas; sin embargo, el *throughput* subió de **10,00 a 13,25 img/s** ($1{,}33\times$) porque con 3 réplicas el cómputo bajó a $\approx 1{,}92\text{ s}$ y el cuello de botella se trasladó a la transferencia de $\approx 268\text{ MB}$ (red VPC + disco `standard-rwo`) desde un único pod despachador.
- **Arquitectura *stateless* y costos controlados**: mantener los archivos en crudo (`application/octet-stream`), el almacenamiento montado únicamente en el despachador (`ReadWriteOnce`) y `Connection: close` permitió escalar réplicas sin tocar el código del despachador ni requerir balanceadores externos. Al apagar el clúster y el disco PVC inmediatamente después de cada medición/despliegue, el gasto sobre el cupón de \$50,00 USD se mantuvo mínimo (\$0,08 USD en la medición inicial; < \$0,25 USD acumulados tras la corrida de CI/CD).

## 4. Qué se intentó y no funcionó, límites encontrados y trabajo futuro

### Qué se intentó y no funcionó (o falló en el primer intento)

1. **Histograma paralelo con acumulador compartido (`#pragma omp atomic`)**: empeoró el tiempo frente a la versión secuencial en todos los conteos de hilos (de 7,90 ms a 68,74 ms con 1 hilo y 30,10 ms con 8 hilos) por el costo de las instrucciones atómicas y el tráfico de coherencia sobre las 32 líneas de caché compartidas.
2. **Relleno de histogramas privados (`alignas(64)`) como optimización de localidad**: aunque elimina formalmente la posibilidad de *false sharing* en la frontera entre histogramas vecinos, no produjo mejora medible (**1,61 ms** vs. **1,62 ms** con 8 hilos) porque cada histograma ocupa 2048 bytes (32 líneas de caché), la frontera es a lo sumo 1 línea de 32 y los 8 histogramas juntos (16 KiB) caben en L1d.
3. **Imagen de compilación `gcc:13-bookworm` en `trabajador/Dockerfile`**: el binario compilado requirió `GLIBCXX_3.4.32`, ausente en `python:3.11-slim-bookworm`. La sonda `/readyz` detectó el fallo de inmediato devolviendo `503` mientras `/healthz` seguía en `200`; se corrigió alineando ambas etapas a Debian `bookworm` (`debian:bookworm-slim` con `g++`).
4. **Creación estándar de GKE y estrategia `RollingUpdate` por defecto**: la política organizacional `constraints/compute.vmExternalIpAccess` rechazó nodos con IP pública (resuelto con `--enable-private-nodes` + *Private Google Access* y `roles/artifactregistry.reader`). En el primer despliegue automatizado por Actions, la estrategia por defecto (`maxSurge: 25%`, `maxUnavailable: 25%`) intentó crear un 4.º pod sobre 3 nodos `e2-standard-2` con `requests.cpu: 1000m`, provocando `Insufficient cpu` y *timeout* en `rollout status`; se resolvió fijando `maxSurge: 0` y `maxUnavailable: 1`.

### Límites encontrados

- **Ancho de banda de memoria y SMT**: en un procesador de 4 núcleos físicos / 8 hilos, los hilos 5–8 comparten núcleo físico, limitando el speedup máximo en filtros acotados por memoria (`gris`, `gaussiano`).
- **Variabilidad en WSL2**: en filtros cortos (8–35 ms), la virtualización sobre un procesador móvil de 15 W introdujo diferencias > 20 % entre sesiones, obligando a reportar la mediana de tres sesiones.
- **Despachador único en GKE**: con 3 réplicas de trabajador en nodos independientes, un solo pod despachador leyendo/escribiendo en un PVC `standard-rwo` y serializando 64 peticiones HTTP sin compresión se convierte en el nuevo cuello de botella.

### Qué se haría distinto con más tiempo

1. **Optimización de localidad en el gaussiano separable**: aplicar *tiling* por bloques de filas o fusionar las pasadas horizontal y vertical en una ventana deslizante de 5 filas para que el arreglo intermedio quepa en L1d/L2 y el gaussiano escale al nivel de Sobel.
2. **Desacoplar el almacenamiento del despachador en la nube**: usar **Cloud Storage** (pasando URIs o prefirmas) o múltiples despachadores particionando el lote, de modo que las imágenes no hagan doble salto de red por un único pod despachador.
3. **Compresión liviana o *streaming* en memoria**: evitar archivos temporales por petición en el trabajador (comunicando el motor vía `stdin`/`stdout` o memoria compartida) para reducir la latencia de E/S en el contenedor.
