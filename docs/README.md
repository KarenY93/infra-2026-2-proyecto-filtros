# Informe

- [Arquitectura del servicio](./01-arquitectura.md)
- [El motor: filtros, paralelización y mediciones](./02-motor.md)
- [Despliegue](./03-despliegue.md)
- [Conclusiones](./04-conclusiones.md)

## Criterio de la rúbrica y archivo donde se atiende

| Criterio | Documento / Sección | Responsable |
|---|---|---|
| Corrección de los filtros nuevos | [`02-motor.md` §1 (Gaussiano y Sobel)](./02-motor.md#1-filtros-de-convolución-gaussiano-separable-y-sobel) y [`02-motor.md` §2.10](./02-motor.md#210-corrección) | Persona A y Persona B |
| Paralelización con OpenMP | [`02-motor.md` §2.3–§2.5 y §2.7](./02-motor.md#2-reducciones-y-mediciones) | Persona B |
| Instrumentación y análisis | [`02-motor.md` §2.1–§2.2, §2.6, §2.8–§2.9 y §2.11](./02-motor.md#2-reducciones-y-mediciones) | Persona B |
| Separación de componentes y despliegue local | [`01-arquitectura.md`](./01-arquitectura.md) y [`03-despliegue.md` §1–§2](./03-despliegue.md#1-contenedores-dockerfile) | Persona C |
| Despliegue en la nube con Kubernetes | [`03-despliegue.md` §3–§4](./03-despliegue.md#3-despliegue-en-la-nube-con-google-kubernetes-engine-gke) | Persona C |
| Automatización y calidad de código | [`03-despliegue.md` §5 (GitHub Actions y SonarQube)](./03-despliegue.md#5-integración-continua-calidad-y-despliegue-automático-github-actions-y-sonarqube) | Persona A |
| Informe y conclusiones | [`04-conclusiones.md`](./04-conclusiones.md) | Equipo (A, B, C) |
