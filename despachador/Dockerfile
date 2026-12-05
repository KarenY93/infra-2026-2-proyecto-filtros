FROM python:3.11-slim-bookworm

WORKDIR /app
COPY despachador.py /app/despachador.py

ENV URL_TRABAJADOR=http://trabajador:8000 \
    CONCURRENCIA=8 \
    FILTROS=gris,gaussiano,sobel,otsu \
    DIR_DATOS=/datos \
    NUM_IMAGENES=64 \
    TAMANO_IMAGEN=1024 \
    PYTHONUNBUFFERED=1

CMD ["python", "/app/despachador.py"]
