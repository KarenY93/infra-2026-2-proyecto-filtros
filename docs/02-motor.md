# El motor

## 1. Filtros de convolución: Gaussiano separable y Sobel

### Separabilidad del filtro gaussiano

El filtro gaussiano $5 \times 5$ utiliza el núcleo binomial discreto:

$$
K_{1\text{D}} = \frac{1}{16} \begin{bmatrix} 1 & 4 & 6 & 4 & 1 \end{bmatrix}, \qquad K_{5\times 5} = K_{1\text{D}}^T \cdot K_{1\text{D}}
$$

Al ser un núcleo separable de rango 1, la convolución 2D se descompone en dos pasadas 1D consecutivas (primero horizontal sobre la imagen de entrada hacia un búfer intermedio, y luego vertical sobre ese búfer hacia la salida):

- **Convolución directa $5 \times 5$**: requiere $25$ multiplicaciones y $24$ sumas por píxel y canal ($O(k^2)$ con $k=5$).
- **Convolución separable ($2 \times 5 \times 1$)**: requiere $5 + 5 = 10$ multiplicaciones y $8$ sumas por píxel y canal ($O(2k)$). Esto reduce las operaciones aritméticas por píxel en un **60 %** ($25 \to 10$ multiplicaciones) y disminuye la presión sobre la caché al acceder a vecindarios lineales contiguos en la pasada horizontal.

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

## 2. Reducciones y mediciones (Persona B)

> [COMPLETAR — Sección reservada para Persona B: histograma compartido vs. privado, *false sharing*, Otsu, ley de Amdahl, tablas T/S/E, gráfica de *speedup* y perfilado.]
