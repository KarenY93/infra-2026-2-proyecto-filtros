# Etapa 1: compilación del motor C++ con OpenMP (misma base Debian bookworm que la etapa final)
FROM debian:bookworm-slim AS compilador

RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ make \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build/motor
COPY motor/Makefile ./
COPY motor/src/ ./src/

RUN make motor

# Etapa 2: imagen final liviana con el binario compilado y la capa HTTP en Python
FROM python:3.11-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=compilador /build/motor/motor /usr/local/bin/motor
COPY trabajador/servidor.py /app/servidor.py

ENV PORT=8000 \
    MOTOR_BIN=/usr/local/bin/motor \
    OMP_NUM_THREADS=2 \
    PYTHONUNBUFFERED=1

EXPOSE 8000

CMD ["python", "/app/servidor.py"]
