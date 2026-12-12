# El motor

## 1. Filtros de convolución: Gaussiano separable y Sobel

### Separabilidad del filtro gaussiano

El filtro gaussiano $5 \times 5$ utiliza el núcleo binomial discreto:

$$
K_{1\text{D}} = \frac{1}{16} \begin{bmatrix} 1 & 4 & 6 & 4 & 1 \end{bmatrix}, \qquad K_{5\times 5} = K_{1\text{D}}^T \cdot K_{1\text{D}}
$$

Al ser un núcleo separable de rango 1, la convolución 2D se descompone en dos pasadas 1D consecutivas (primero horizontal sobre la imagen de entrada hacia un búfer intermedio, y luego vertical sobre ese búfer hacia la salida):

- **Convolución directa $5 \times 5$**: requiere $25$ multiplicaciones y $24$ sumas por píxel y canal ($O(k^2)$ con $k=5$).
- **Convolución separable ($2 \times 5 \times 1$)**: requiere $5 + 5 = 10$ multiplicaciones y $8$ sumas por píxel y canal ($O(2k)$). Esto reduce las operaciones aritméticas por píxel en un **60 %** ($25 \to 10$ multiplicaciones) y disminuye la presión sobre la caché al acceder a vecindarios lineales contiguos en la pasada horizontal. En la medición con 1 hilo, el gaussiano separable tomó **303,17 ms** frente a **687,40 ms** de la convolución directa $5 \times 5$.

### Operador de Sobel en un solo recorrido

El filtro de Sobel calcula las derivadas parciales $G_x$ y $G_y$ sobre una imagen de un canal (PGM) usando las máscaras $3 \times 3$:

$$
G_x = \begin{bmatrix} -1 & 0 & +1 \\ -2 & 0 & +2 \\ -1 & 0 & +1 \end{bmatrix}, \qquad G_y = \begin{bmatrix} -1 & -2 & -1 \\ 0 & 0 & 0 \\ +1 & +2 & +1 \end{bmatrix}
$$

Ambos gradientes se evalúan **en un único recorrido** sobre los píxeles de entrada, evitando leer la imagen dos veces y manteniendo la vecindad $3 \times 3$ caliente en registros/caché L1. La magnitud final se obtiene como $\text{clamp}(\text{round}(\sqrt{G_x^2 + G_y^2}), 0, 255)$.

### Estrategia de paralelización con OpenMP

- **Gaussiano separable**: tanto la pasada horizontal como la vertical se paralelizan por filas mediante `#pragma omp parallel for schedule(static)`. Cada hilo escribe exclusivamente en sus filas asignadas del búfer intermedio (pasada 1) y de la imagen de salida (pasada 2), eliminando condiciones de carrera sin necesidad de sincronización atómica. La barrera implícita al final del primer `parallel for` garantiza que el búfer intermedio esté completo antes de iniciar la pasada vertical.
- **Sobel**: el bucle exterior sobre las filas se paraleliza con `#pragma omp parallel for schedule(static)`. Cada píxel de salida depende únicamente de su vecindad $3 \times 3$ de entrada, por lo que no existen dependencias entre iteraciones.

### Manejo de bordes

Para coordenadas $(x, y)$ fuera de los límites $[0, W-1] \times [0, H-1]$ se aplica **extensión por sujeción (*clamp* al borde)**: cualquier índice negativo se fija a `0` y cualquier índice $\ge W$ o $\ge H$ se fija a `W - 1` o `H - 1`, respectivamente. Esto preserva las dimensiones originales de la imagen sin introducir artefactos oscuros como ocurriría con relleno de ceros (*zero-padding*).

### Validación de corrección

La corrección funcional se verifica en `motor/tests/` mediante dos mecanismos:

1. **Pruebas unitarias (`prueba_filtros`)**: validan casos base, manejo de bordes y equivalencia entre `gaussiano_secuencial` y `gaussiano_directo_secuencial` (`ok    gaussiano separable igual a la convolución directa 5x5` y `ok    Sobel paralelo y secuencial, imagen plana y validación`).
2. **Comparación byte a byte (`comparar` y `tests/pruebas.sh`)**:
   - Compara la salida de `./motor gaussiano` y `./motor sobel` contra las imágenes de referencia en `motor/tests/datos/`.
   - Compara la versión paralela contra la secuencial sobre una imagen generada de $512 \times 512$ con distintos conteos de hilos (`OMP_NUM_THREADS=1` y `8`), verificando coincidencia exacta (`ok    gaussiano idéntico a la secuencial con 1 hilo(s)`, `8 hilo(s)`; `ok    gris,sobel idéntico a la secuencial con 1 hilo(s)`, `8 hilo(s)`; `ok    gris,gaussiano,sobel idéntico a la secuencial con 1 hilo(s)`, `8 hilo(s)` — resultado final: `todas las pruebas pasaron`).

---

## 2. Reducciones y mediciones 

Esta sección cubre el histograma, la ecualización y el umbral de Otsu, además de toda la instrumentación del motor: tablas de $T(p)$, $S(p)$ y $E(p)$ para los filtros de ambas personas, la gráfica de speedup, el perfilado y la optimización de localidad.

### 2.1 Máquina de las mediciones

| Elemento | Valor |
|---|---|
| Procesador | AMD Ryzen 5 7520U |
| Núcleos físicos / hilos | 4 / 8 (SMT, 2 hilos por núcleo) |
| Caché L1d / L1i | 128 KiB / 128 KiB en total (4 instancias: 32 KiB de cada una por núcleo) |
| Caché L2 | 2 MiB en total (4 instancias: 512 KiB por núcleo) |
| Caché L3 | 4 MiB, compartida por los 4 núcleos (1 instancia) |
| Memoria visible | 7.4 GiB |
| Entorno | WSL2 sobre Windows (hipervisor Microsoft) |
| Compilador | g++ 15.2.0, `-std=c++17 -O2 -Wall -Wextra -fopenmp` |

Con 4 núcleos físicos, los hilos 5 a 8 comparten núcleo con otro hilo. Por eso el speedup con $p = 8$ no puede acercarse a 8, y su análisis depende de esa limitación. El procesador es de 15 W, así que la frecuencia puede variar con la temperatura. Esa variabilidad condiciona la metodología de la sección 2.2.

### 2.2 Metodología de medición

- **Problema:** una imagen de $4096 \times 4096$ generada con `generar`. La imagen no se versiona. `gris` y `cadena` reciben el PPM de color. Los demás filtros reciben el PGM de un canal que produce `motor gris`.
- **Hilos:** $p \in \{1, 2, 4, 8\}$, fijados con `OMP_NUM_THREADS`.
- **Repeticiones:** cinco por configuración, se descarta la primera y se toma la mediana de las cuatro restantes.
- **Tiempo:** `omp_get_wtime` alrededor del filtro, sin lectura ni escritura de archivos.
- **Métricas:** $S(p) = T(1)/T(p)$ y $E(p) = S(p)/p$, donde $T(1)$ es la versión paralela corrida con un hilo.

Esta medición se aparta del enunciado en dos puntos:

1. **Ubicación de los hilos.** Además de `OMP_NUM_THREADS`, se fijan `OMP_PLACES=cores` y `OMP_PROC_BIND=close`. Sin esto, el sistema puede poner dos hilos en hermanos SMT del mismo núcleo físico y la medición con 2 hilos sale pesimista. Se comprobó con Sobel (mediana en ms, una sola sesión de cinco repeticiones):

   | Configuración | 1 hilo | 2 hilos | 4 hilos | 8 hilos |
   |---|--:|--:|--:|--:|
   | Sin fijar | 416 | 300 | 142 | 109 |
   | `cores` + `close` | 384 | 200 | 129 | 81 |
   | `cores` + `spread` | 378 | 205 | 135 | 83 |

   Con 2 hilos el speedup pasa de 1.4 a 1.9. `close` y `spread` dan lo mismo, y se usó `close`.

2. **Tres sesiones en vez de una.** Los tiempos de una misma configuración variaron entre sesiones más de lo que se puede atribuir al filtro. Por ejemplo, en una sesión descartada $T(1)$ de Sobel llegó a 588 ms, contra 378 ms en las tres sesiones usadas. Por eso se midió la sesión completa tres veces (`mediciones/sesiones/`) y el valor reportado es la **mediana de las tres medianas**. La sección 2.11 lista las configuraciones donde las sesiones todavía difieren.

### 2.3 Filtros implementados

Los tres comparten un histograma de enteros `std::array<long long, 256>`. Como todo es entero, el resultado no depende del orden en que los hilos acumulen, y por eso se puede exigir salida idéntica byte a byte.

**Histograma.** Cuatro versiones que dan exactamente el mismo conteo:

| Versión | Estrategia |
|---|---|
| `histograma_secuencial` | un solo arreglo, un solo hilo |
| `histograma_compartido` | un arreglo para todos, cada incremento con `#pragma omp atomic` |
| `histograma_privado` | un histograma por hilo en un `std::vector` contiguo, suma al final |
| `histograma_privado_relleno` | igual, pero cada histograma alineado a 64 bytes (`alignas(64)`) |

**Ecualización.** Con $c(v) = \sum_{u \le v} h(u)$, $c_{\min}$ el primer acumulado distinto de cero y $N = W \cdot H$:

$$O(x,y) = \operatorname{redondeo}\!\left(\frac{c\big(I(x,y)\big) - c_{\min}}{N - c_{\min}} \cdot 255\right)$$

Se construye una tabla de 256 entradas a partir del histograma y después se aplica a cada píxel. El cociente se calcula con una sola división, con el numerador entero $(c - c_{\min}) \cdot 255$, para que el redondeo coincida con la referencia en aritmética exacta. Si la imagen es constante ($N = c_{\min}$) la fórmula divide por cero, y en ese caso la imagen se devuelve sin cambios.

**Otsu.** Se barren los umbrales $0 \le t < 255$ sobre el histograma y se elige el que maximiza la varianza entre clases:

$$\sigma_B^2(t) = \omega_0(t)\,\omega_1(t)\,\big(\mu_0(t) - \mu_1(t)\big)^2$$

Los umbrales con una clase vacía se saltan. Con un empate en la varianza gana el umbral más bajo (comparación `>` estricta). La salida es $O = 0$ si $I \le t^*$ y $255$ en otro caso. En una imagen constante el umbral queda en 0, así que un 0 sale 0 y cualquier otro valor sale 255.

### 2.4 Estrategia de paralelización

| Etapa | Patrón | Reparto |
|---|---|---|
| Histograma | reducción | `omp parallel` + `omp for schedule(static)` por filas, con un histograma privado por hilo |
| Suma de los histogramas privados | — | secuencial, $256 \cdot p$ sumas |
| Acumulado y tabla de ecualización | barrido | secuencial |
| Barrido de umbrales de Otsu | barrido | secuencial |
| Aplicar la tabla a la imagen | map | `parallel for schedule(static)` por filas |

```mermaid
flowchart LR
    I[Imagen de un canal] --> H0[Hilo 0: histograma privado]
    I --> H1[Hilo 1: histograma privado]
    I --> Hn[Hilo p-1: histograma privado]
    H0 --> S[Suma de los 256 contadores]
    H1 --> S
    Hn --> S
    S --> B[Acumulado y tabla, o barrido de Otsu: secuencial]
    B --> M[Aplicar tabla: parallel for por filas]
    M --> O[Imagen de salida]
```

**Por qué el reparto va sobre las filas.** La imagen se guarda por filas, de modo que dentro de una fila los píxeles son contiguos. El ciclo interno recorre `x`, y cada línea de caché de 64 bytes sirve para 64 píxeles de un canal. Si el ciclo interno recorriera columnas, cada acceso saltaría $W$ bytes y traería una línea nueva. Repartir por filas además le da a cada hilo una banda contigua, y dos hilos solo comparten las líneas de la frontera de sus bandas.

**Por qué `schedule(static)`.** Todas las filas cuestan lo mismo: el mismo número de píxeles y un incremento (o una consulta a la tabla) por píxel. `static` le da a cada hilo una banda y no paga costo de reparto en tiempo de ejecución. Con `dynamic` o `guided` se pagaría ese costo sin ganar equilibrio, porque no hay desbalance que corregir.

**Por qué no se paraleliza el barrido de Otsu.** Son 255 iteraciones sobre el histograma, y su costo frente a la imagen es despreciable (sección 2.7).

**Por qué no se usó `critical`.** Proteger el acumulador compartido con `critical` serializaría todo el recorrido de la imagen. Solo se implementó y se midió la variante con `atomic`, que es la más favorable de las dos para el acumulador compartido.

### 2.5 Histograma: acumulador compartido contra histogramas privados

Mediana de las tres sesiones, en ms. La línea base secuencial tarda 7.90 ms.

| Variante | $p=1$ | $p=2$ | $p=4$ | $p=8$ |
|---|--:|--:|--:|--:|
| compartido (`atomic`) | 68.74 | 40.53 | 34.38 | 30.10 |
| privado | 8.19 | 4.28 | 2.87 | 1.62 |
| privado con relleno | 7.79 | 3.82 | 3.08 | 1.61 |

Aceleración respecto al histograma secuencial, $T_{\text{sec}} / T(p)$:

| Variante | $p=1$ | $p=2$ | $p=4$ | $p=8$ |
|---|--:|--:|--:|--:|
| compartido | 0.11 | 0.19 | 0.23 | 0.26 |
| privado | 0.96 | 1.84 | 2.75 | 4.88 |
| privado con relleno | 1.01 | 2.06 | 2.57 | 4.90 |

- **El acumulador compartido es siempre más lento que el secuencial**, incluso con 8 hilos (30.10 ms contra 7.90 ms). Con un solo hilo ya cuesta 8.7 veces más, que es el costo del incremento atómico (una instrucción con prefijo de bloqueo en lugar de un incremento normal). Al sumar hilos, todos compiten por los mismos 256 contadores, que ocupan 32 líneas de caché de 64 bytes, y esas líneas viajan entre núcleos. Agregar hilos reduce el tiempo apenas de 68.7 a 30.1 ms.
- **Los histogramas privados sí escalan**: llegan a 4.9 veces con 8 hilos. El costo que añaden es la suma final de $256 \cdot p$ contadores, que es despreciable.
- **El false sharing entre los histogramas privados no es medible aquí** (ver sección 2.9).

### 2.6 Tablas de tiempo, speedup y eficiencia

Mediana de las medianas de tres sesiones. $T(p)$ en ms.

| Filtro | Métrica | $p=1$ | $p=2$ | $p=4$ | $p=8$ |
|---|---|--:|--:|--:|--:|
| gris | $T$ | 51.67 | 27.33 | 22.12 | 16.18 |
| | $S$ | 1.00 | 1.89 | 2.34 | 3.19 |
| | $E$ | 1.00 | 0.95 | 0.58 | 0.40 |
| gaussiano separable | $T$ | 303.17 | 196.09 | 150.36 | 143.94 |
| | $S$ | 1.00 | 1.55 | 2.02 | 2.11 |
| | $E$ | 1.00 | 0.77 | 0.50 | 0.26 |
| gaussiano directo 5x5 | $T$ | 687.40 | 378.57 | 235.42 | 170.16 |
| | $S$ | 1.00 | 1.82 | 2.92 | 4.04 |
| | $E$ | 1.00 | 0.91 | 0.73 | 0.50 |
| sobel | $T$ | 378.50 | 202.26 | 120.01 | 84.47 |
| | $S$ | 1.00 | 1.87 | 3.15 | 4.48 |
| | $E$ | 1.00 | 0.94 | 0.79 | 0.56 |
| ecualizar | $T$ | 32.98 | 16.89 | 13.98 | 8.06 |
| | $S$ | 1.00 | 1.95 | 2.36 | 4.09 |
| | $E$ | 1.00 | 0.98 | 0.59 | 0.51 |
| otsu | $T$ | 33.79 | 22.22 | 14.11 | 11.74 |
| | $S$ | 1.00 | 1.52 | 2.39 | 2.88 |
| | $E$ | 1.00 | 0.76 | 0.60 | 0.36 |
| cadena completa | $T$ | 810.91 | 491.44 | 354.34 | 263.40 |
| | $S$ | 1.00 | 1.65 | 2.29 | 3.08 |
| | $E$ | 1.00 | 0.83 | 0.57 | 0.38 |

![Speedup contra número de hilos](../mediciones/speedup.png)

**Lectura de las cifras:**

- **Ningún filtro se acerca al ideal con 8 hilos**, lo cual es esperable con 4 núcleos físicos: los hilos extra comparten núcleo y aportan bastante menos que un núcleo completo.
- **Sobel es el que mejor escala** ($S(8) = 4.48$): hace mucho cálculo por byte leído.
- **`gris` escala poco** ($S(8) = 3.19$) aunque no tiene dependencias. Es un filtro que lee 3 bytes y escribe 1 por píxel con muy poco cálculo, y con varios hilos queda limitado por el ancho de banda de memoria.
- **El gaussiano separable es el que peor escala** ($E(8) = 0.26$) y casi no gana de 4 a 8 hilos ($S$ pasa de 2.02 a 2.11). Con 1 hilo es 2.3 veces más rápido que el directo (303 contra 687 ms), pero con 8 hilos la ventaja baja a 1.2 veces (144 contra 170 ms), porque el directo escala a 4.04. El perfilador (sección 2.8) apunta a la memoria como causa.
- **El gaussiano condiciona la cadena.** Pesa el 37 % del tiempo con 1 hilo (303 de 811 ms) y el 55 % con 8 hilos (144 de 263 ms). Por eso la cadena queda en $S(8) = 3.08$.
- **Ecualizar con 8 hilos** (8.06 ms) es la cifra menos confiable de la tabla, ya que las sesiones difirieron en más del 200 % (sección 2.11). No debe leerse como un resultado firme.

### 2.7 Ley de Amdahl y el barrido de Otsu

Para acotar la fracción secuencial que aporta el barrido de umbrales, se corrió Otsu con un hilo sobre una imagen de $16 \times 16$ (1000 corridas). Esa corrida incluye el histograma de 256 píxeles, el barrido y la aplicación de la tabla, así que el barrido solo puede costar menos que eso: **0.005972 ms**. Frente a los 33.79 ms de Otsu con un hilo sobre la imagen grande:

$$s \le \frac{0.005972}{33.79} \approx 1.8 \times 10^{-4} \quad (0.018\,\%)$$

$$S_{\max}(p) = \frac{1}{s + \frac{1-s}{p}} \;\Rightarrow\; S_{\max}(8) \approx 7.99, \qquad S_{\max}(\infty) = \frac{1}{s} \approx 5\,700$$

El barrido no limita el escalamiento: con 8 hilos el límite de Amdahl es 7.99 y lo medido es 2.88. No vale la pena paralelizarlo, porque lo que se ganaría es una fracción de microsegundo.

Lo que explica la diferencia es otra fracción secuencial, que se estima con la fracción serial efectiva de Karp–Flatt:

$$e(p) = \frac{1/S(p) - 1/p}{1 - 1/p}$$

Con $S(4) = 2.39$ y $S(8) = 2.88$ resulta $e \approx 0.22$ y $e \approx 0.25$: casi una cuarta parte del tiempo se comporta como secuencial. Como no es el barrido, la hipótesis es que viene de la reserva y el relleno con ceros de la imagen de salida (16 MiB por `resize`, que se hace en un solo hilo) y del ancho de banda de memoria. Esta hipótesis no se comprobó midiendo `resize` por separado. Además, Otsu tiene configuraciones ruidosas, así que $e$ se presenta como orden de magnitud.

### 2.8 Perfilado

Se usó una sola herramienta, **cachegrind** (`valgrind --tool=cachegrind --cache-sim=yes`), con el binario compilado con `-g`, sobre una imagen de $1024 \times 1024$ y un hilo (la simulación es unas 50 veces más lenta y serializa los hilos). La salida está en `mediciones/perfilador.txt`.

| | Accesos a datos | Fallos en L1 | Fallos en el último nivel | Tasa de fallos L1 |
|---|--:|--:|--:|--:|
| gaussiano separable | 41 984 460 | 1 016 259 | 469 956 | 2.4 % |
| gaussiano directo 5x5 | 127 685 475 | 100 525 | 43 902 | 0.1 % |

**Conclusión.** El separable hace unas 3 veces menos accesos a memoria que el directo (coherente con 10 contra 25 multiplicaciones por píxel), pero produce unas **10 veces más fallos de caché**, tanto en L1 como en el último nivel. A un hilo domina el cálculo y el separable gana; con varios hilos la memoria pasa a limitar, y es consistente con que su ventaja caiga de 2.3 a 1.2 veces.

Una explicación coherente con los datos es el intermedio en `double`. En la imagen de medición ($4096 \times 4096$) ocupa 128 MiB, unas 32 veces el tamaño del L3 de 4 MiB, así que la pasada horizontal escribe un intermedio que ya no está en caché cuando la pasada vertical lo vuelve a leer. Además, cada fila del intermedio son 4096 `double` (32 KiB, todo el L1d de un núcleo), y la pasada vertical necesita cinco filas a la vez: 160 KiB, que no caben en L1d y solo caben en el L2 de 512 KiB. El directo no tiene intermedio y solo recorre cinco filas de bytes (20 KiB), que sí caben en L1d. Esta explicación es una hipótesis: no se separó con `cg_annotate` qué pasada concentra los fallos. Cachegrind corrió con una imagen de $1024 \times 1024$, donde el intermedio ocupa 8 MiB y tampoco cabe en el L3.

**Límites del perfilador.** Cachegrind cuenta fallos, no esperas, y no modela el ancho de banda ni la coherencia entre núcleos. Por eso tampoco puede observar el false sharing, y no sirve como evidencia de la sección 2.9.

### 2.9 Optimización de localidad

**Elegida:** separar los histogramas privados con relleno, de modo que no compartan línea de caché. Se eligió porque es la que corresponde a las reducciones. En la tabla de la sección 2.6 el filtro que peor escala es el gaussiano separable, que implementó y analizó la Persona A, y la causa de su escalamiento es de memoria, como muestra el perfilador.

**Antes y después** (mediana de las tres sesiones, en ms):

| Variante | $p=1$ | $p=2$ | $p=4$ | $p=8$ |
|---|--:|--:|--:|--:|
| antes: `histograma_privado` | 8.19 | 4.28 | 2.87 | 1.62 |
| después: `histograma_privado_relleno` | 7.79 | 3.82 | 3.08 | 1.61 |

```cpp
// antes: histogramas contiguos en un vector
std::vector<Histograma> locales(omp_get_max_threads());

// después: cada histograma empieza en un múltiplo de 64 bytes
struct alignas(64) HistogramaAlineado { Histograma h{}; };
std::vector<HistogramaAlineado> locales(omp_get_max_threads());
```

**No hay mejora medible**, y la diferencia entre las dos columnas queda dentro del ruido: con 8 hilos las dos tardan 1.6 ms, y con 2 y 4 hilos las sesiones difirieron entre 22 % y 56 % (sección 2.11). La explicación es la siguiente. Cada histograma ocupa $256 \times 8 = 2048$ bytes, o sea 32 líneas de caché. Sin alineación, dos histogramas vecinos pueden compartir solo la línea de su frontera, que contiene los contadores de los niveles cercanos a 255 de un hilo y los cercanos a 0 del siguiente. Eso es, como máximo, una línea de 32. Si la imagen tiene pocos píxeles en los extremos del rango, esos contadores casi nunca se escriben y el false sharing no llega a ocurrir. Esta última condición no se verificó contando los píxeles de la imagen de medición.
Con 8 hilos, los ocho histogramas privados suman 16 KiB, y caben en el L1d de 32 KiB de un núcleo; la contención se concentra, por tanto, en el acumulador compartido y no en los privados.

La optimización cambia el acceso a memoria (ninguna línea queda compartida entre hilos), pero el perfilador no puede mostrarlo (sección 2.8), y el tiempo no lo detecta.

### 2.10 Corrección

La salida paralela es idéntica byte a byte a la secuencial en los tres filtros y en la cadena completa, con 1 y 8 hilos. El resultado de `make pruebas` incluye:

```
ok    histograma: las cuatro variantes cuentan igual con 1, 2, 4 y 8 hilos
ok    ecualización: rampa a mano e imagen constante
ok    Otsu: imagen bimodal e imagen constante
ok    ecualización y Otsu paralelos idénticos a los secuenciales
ok    rechazo de imágenes de color
ok    ecualizar igual a la referencia con 1 hilo(s)
ok    ecualizar igual a la referencia con 8 hilo(s)
ok    otsu igual a la referencia con 1 hilo(s)
ok    otsu igual a la referencia con 8 hilo(s)
ok    gris,ecualizar idéntico a la secuencial con 1 hilo(s)
ok    gris,ecualizar idéntico a la secuencial con 8 hilo(s)
ok    gris,otsu idéntico a la secuencial con 1 hilo(s)
ok    gris,otsu idéntico a la secuencial con 8 hilo(s)
ok    gris,gaussiano,sobel,otsu idéntico a la secuencial con 1 hilo(s)
ok    gris,gaussiano,sobel,otsu idéntico a la secuencial con 8 hilo(s)
todas las pruebas pasaron
```

- Las pruebas de `motor/tests/reduccion.cpp` cubren, con 1, 2, 4 y 8 hilos, las cuatro variantes del histograma, la ecualización y Otsu, y los casos de borde: rampa calculada a mano, imagen bimodal e imagen constante.
- `motor/tests/referencia.py` es una implementación independiente en Python con `fractions.Fraction` (aritmética exacta), contra la que se compara la salida del motor.
- El código compila con `-Wall -Wextra` y sin ningún aviso.

### 2.11 Límites de la medición

La metodología con tres sesiones reduce el ruido pero no lo elimina. Comparando las medianas de las tres sesiones, 15 de las 41 configuraciones difieren más de un 15 % entre sesiones:

| Diferencia entre sesiones | Configuraciones |
|---|---|
| más de 50 % | ecualizar con 8 hilos (216 %), histograma con relleno con 8 hilos (77 %), otsu con 2 hilos (62 %), histograma privado con 2 hilos (56 %) |
| entre 20 % y 50 % | gris con 4 hilos (35 %), gaussiano con 4 hilos (34 %), otsu con 4 hilos (34 %), gris con 2 y 8 hilos (28 %), otsu con 8 hilos (26 %), histograma privado con 4 hilos (24 %), cadena con 8 hilos (23 %), ecualizar con 2 hilos (22 %), histograma con relleno con 2 hilos (22 %), gaussiano con 8 hilos (20 %) |

Las diferencias se concentran en los filtros cortos (entre 8 y 35 ms), donde una interrupción del sistema o el costo de reservar memoria pesan tanto como el cálculo. La hipótesis es que la variabilidad viene de WSL2 sobre un procesador de 15 W, pero no se aisló la causa. Las conclusiones de este informe se apoyan en las cifras que sí coinciden entre sesiones: el acumulador compartido es siempre más lento que el secuencial, el gaussiano separable es el que peor escala, y su ventaja sobre el directo se reduce con los hilos.
