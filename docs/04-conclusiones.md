# Conclusiones

## 1. Filtros de convolución, automatización y calidad (Persona A)

- **Separabilidad del filtro gaussiano**: descomponer la convolución $5 \times 5$ en dos pasadas 1D redujo el costo aritmético por píxel en un **60 %** (de 25 a 10 multiplicaciones), pasando de **687,40 ms** a **303,17 ms** con 1 hilo, manteniendo equivalencia exacta frente a la referencia directa.
- **Validación de corrección**: las pruebas unitarias (`prueba_filtros`) y el comparador byte a byte (`tests/pruebas.sh`) verificaron coincidencia exacta entre las versiones secuenciales y paralelas (`1` y `8` hilos) para gaussiano, Sobel y la cadena completa.
- **CI/CD y calidad de código**: el flujo en GitHub Actions automatizó la compilación con `-Wall -Wextra` (promoviendo *warnings* críticos a error), la ejecución de pruebas, el análisis estático en SonarCloud (con el *Quality Gate* en **Passed** tras corregir `cpp:S5145` y `bash:S7679`) y el despliegue continuo a GKE mediante Workload Identity Federation y etiquetas inmutables (`github.sha`).

## 2. Paralelización y análisis de rendimiento (Persona B)

> [COMPLETAR — Conclusiones de Persona B sobre escalabilidad OpenMP, *false sharing*, ley de Amdahl y optimización de localidad.]

## 3. Servicio distribuido y despliegue en la nube (Persona C)

> [COMPLETAR — Conclusiones de Persona C sobre arquitectura desacoplada, Compose local vs. GKE y consumo de recursos.]
