"""Despachador concurrente que reparte un lote de imágenes entre trabajadores HTTP."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

URL_TRABAJADOR = os.environ.get("URL_TRABAJADOR", "http://trabajador:8000").rstrip("/")
CONCURRENCIA = max(1, int(os.environ.get("CONCURRENCIA", "8")))
FILTROS = os.environ.get("FILTROS", "gris,gaussiano,sobel,otsu")
DIR_DATOS = Path(os.environ.get("DIR_DATOS", "/datos"))
NUM_IMAGENES = max(1, int(os.environ.get("NUM_IMAGENES", "64")))
TAMANO_IMAGEN = max(1, int(os.environ.get("TAMANO_IMAGEN", "1024")))
ENTORNO = os.environ.get("ENTORNO", "local")
TRABAJADORES = os.environ.get("TRABAJADORES", "1")
ARCHIVO_CSV = os.environ.get("ARCHIVO_CSV", "").strip()
TIEMPO_ESPERA_LISTO = int(os.environ.get("TIEMPO_ESPERA_LISTO", "60"))


def construir_ppm_patron(ancho: int, alto: int) -> bytes:
    """Construye un PPM binario (P6) determinista con rampas, tablero y grano."""
    cabecera = f"P6\n{ancho} {alto}\n255\n".encode("ascii")
    # Se construye por filas para mantener la generación rápida en Python puro.
    rampa_x = [x * 255 // (ancho - 1) if ancho > 1 else 0 for x in range(ancho)]
    filas: list[bytes] = []
    for y in range(alto):
        rampa_y = y * 255 // (alto - 1) if alto > 1 else 0
        bloque_y = y // 64
        fila = bytearray(ancho * 3)
        for x in range(ancho):
            tablero = 40 if ((x // 64) + bloque_y) % 2 == 0 else 0
            grano = (x * 37 + y * 17 + (x * y) % 29) % 64
            base = x * 3
            fila[base] = (rampa_x[x] + grano) & 255
            fila[base + 1] = (rampa_y + tablero) & 255
            fila[base + 2] = (rampa_x[x] + rampa_y) // 2
        filas.append(bytes(fila))
    return cabecera + b"".join(filas)


def asegurar_lote(dir_entrada: Path, cantidad: int, tamano: int) -> list[Path]:
    """Devuelve las imágenes PPM de entrada; si el directorio está vacío, genera el lote."""
    dir_entrada.mkdir(parents=True, exist_ok=True)
    existentes = sorted(dir_entrada.glob("*.ppm"))
    if existentes:
        return existentes

    print(
        f"[despachador] generando {cantidad} imágenes PPM de {tamano}x{tamano} en {dir_entrada}...",
        flush=True,
    )
    t0 = time.perf_counter()
    plantilla = construir_ppm_patron(tamano, tamano)
    generadas: list[Path] = []
    for i in range(cantidad):
        ruta = dir_entrada / f"imagen_{i:03d}.ppm"
        ruta.write_bytes(plantilla)
        generadas.append(ruta)
    dt = time.perf_counter() - t0
    print(f"[despachador] lote generado en {dt:.2f} s ({len(plantilla)} bytes/imagen)", flush=True)
    return generadas


def esperar_trabajador(url_base: str, espera_max_s: int) -> None:
    """Espera hasta que GET /readyz responda HTTP 200."""
    url_readyz = f"{url_base}/readyz"
    limite = time.monotonic() + espera_max_s
    ultimo_error = ""
    while time.monotonic() < limite:
        try:
            req = Request(url_readyz, headers={"Connection": "close"}, method="GET")
            with urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    print(f"[despachador] trabajador listo en {url_readyz}", flush=True)
                    return
        except (URLError, HTTPError, OSError) as exc:
            ultimo_error = str(exc)
        time.sleep(1.0)
    raise RuntimeError(
        f"el trabajador en {url_readyz} no estuvo listo en {espera_max_s}s: {ultimo_error}"
    )


def procesar_imagen(
    ruta_entrada: Path, dir_salida: Path, url_procesar: str
) -> tuple[str, float, int, int]:
    """Envía una imagen en crudo al trabajador y escribe la salida PGM."""
    datos_entrada = ruta_entrada.read_bytes()
    peticion = Request(
        url_procesar,
        data=datos_entrada,
        headers={
            "Content-Type": "application/octet-stream",
            "Connection": "close",
        },
        method="POST",
    )
    with urlopen(peticion, timeout=300) as respuesta:
        if respuesta.status != 200:
            raise RuntimeError(f"HTTP {respuesta.status} procesando {ruta_entrada.name}")
        datos_salida = respuesta.read()
        tiempo_ms = float(respuesta.headers.get("X-Tiempo-Ms", "0"))
        hilos = int(respuesta.headers.get("X-Hilos", "0"))

    ruta_salida = dir_salida / f"{ruta_entrada.stem}.pgm"
    ruta_salida.write_bytes(datos_salida)
    return ruta_entrada.name, tiempo_ms, hilos, len(datos_salida)


def guardar_csv(
    ruta_csv: Path,
    entorno: str,
    trabajadores: str,
    concurrencia: int,
    imagenes: int,
    segundos: float,
) -> None:
    """Agrega una fila de medición al CSV con el esquema definido en el enunciado."""
    ruta_csv.parent.mkdir(parents=True, exist_ok=True)
    escribir_encabezado = not ruta_csv.exists() or ruta_csv.stat().st_size == 0
    with ruta_csv.open("a", newline="", encoding="utf-8") as archivo:
        escritor = csv.writer(archivo)
        if escribir_encabezado:
            escritor.writerow(["entorno", "trabajadores", "concurrencia", "imagenes", "segundos"])
        escritor.writerow([entorno, trabajadores, concurrencia, imagenes, f"{segundos:.4f}"])


def main() -> int:
    dir_entrada = DIR_DATOS / "entrada"
    dir_salida = DIR_DATOS / "salida"
    dir_salida.mkdir(parents=True, exist_ok=True)

    imagenes = asegurar_lote(dir_entrada, NUM_IMAGENES, TAMANO_IMAGEN)
    esperar_trabajador(URL_TRABAJADOR, TIEMPO_ESPERA_LISTO)

    consulta = urlencode({"filtros": FILTROS})
    url_procesar = f"{URL_TRABAJADOR}/procesar?{consulta}"

    print(
        f"[despachador] iniciando lote: imagenes={len(imagenes)} concurrencia={CONCURRENCIA} "
        f"filtros={FILTROS} destino={URL_TRABAJADOR}",
        flush=True,
    )

    tiempos_motor: list[float] = []
    hilos_reportados: set[int] = set()

    inicio = time.perf_counter()
    with ThreadPoolExecutor(max_workers=CONCURRENCIA) as ejecutor:
        futuros = [
            ejecutor.submit(procesar_imagen, img, dir_salida, url_procesar)
            for img in imagenes
        ]
        for futuro in as_completed(futuros):
            _nombre, tiempo_ms, hilos, _tam_salida = futuro.result()
            tiempos_motor.append(tiempo_ms)
            hilos_reportados.add(hilos)
    segundos = time.perf_counter() - inicio

    throughput = len(imagenes) / segundos if segundos > 0 else 0.0
    promedio_motor = sum(tiempos_motor) / len(tiempos_motor) if tiempos_motor else 0.0

    print(
        f"[despachador] completado: imagenes={len(imagenes)} segundos={segundos:.4f} "
        f"throughput={throughput:.2f} img/s motor_prom={promedio_motor:.2f} ms "
        f"hilos={sorted(hilos_reportados)}",
        flush=True,
    )
    print(
        f"CSV: {ENTORNO},{TRABAJADORES},{CONCURRENCIA},{len(imagenes)},{segundos:.4f}",
        flush=True,
    )

    if ARCHIVO_CSV:
        guardar_csv(
            Path(ARCHIVO_CSV),
            ENTORNO,
            TRABAJADORES,
            CONCURRENCIA,
            len(imagenes),
            segundos,
        )
        print(f"[despachador] medición guardada en {ARCHIVO_CSV}", flush=True)

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(f"[despachador] error: {error}", file=sys.stderr, flush=True)
        sys.exit(1)
