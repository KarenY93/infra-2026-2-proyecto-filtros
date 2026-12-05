"""Capa HTTP del trabajador que expone el motor C++ por red."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlparse

PUERTO = int(os.environ.get("PORT", "8000"))
BINARIO_MOTOR = os.environ.get("MOTOR_BIN", "/usr/local/bin/motor")
MAX_CONCURRENCIA_MOTOR = max(1, int(os.environ.get("MAX_CONCURRENCIA_MOTOR", "1")))
FILTROS_VALIDOS = frozenset({"gris", "caja", "gaussiano", "sobel", "otsu", "ecualizar"})
PATRON_TIEMPO = re.compile(r"tiempo_ms=([0-9.]+)\s+hilos=([0-9]+)")

SEMAFORO_MOTOR = threading.Semaphore(MAX_CONCURRENCIA_MOTOR)


def validar_filtros(cadena_filtros: str) -> tuple[str, str]:
    """Valida la lista de filtros y devuelve (cadena_normalizada, mensaje_error)."""
    if not cadena_filtros or not cadena_filtros.strip():
        return "", "falta el parámetro de consulta 'filtros'"
    piezas = [p.strip() for p in cadena_filtros.split(",") if p.strip()]
    if not piezas:
        return "", "la lista de filtros está vacía"
    for filtro in piezas:
        if filtro not in FILTROS_VALIDOS:
            return "", f"filtro desconocido: {filtro}"
    return ",".join(piezas), ""


def motor_disponible() -> bool:
    """Comprueba que el binario del motor exista, sea ejecutable y responda."""
    if not (os.path.isfile(BINARIO_MOTOR) and os.access(BINARIO_MOTOR, os.X_OK)):
        return False
    try:
        resultado = subprocess.run(
            [BINARIO_MOTOR],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        # Sin argumentos el motor imprime el uso y retorna código 2.
        return resultado.returncode == 2 and "uso: motor" in resultado.stderr
    except OSError:
        return False
    except subprocess.TimeoutExpired:
        return False


def parsear_metricas(salida_stdout: str) -> tuple[str, str]:
    """Extrae tiempo_ms e hilos de la salida de --tiempo del motor."""
    coincidencia = PATRON_TIEMPO.search(salida_stdout)
    if not coincidencia:
        hilos_defecto = os.environ.get("OMP_NUM_THREADS", "1")
        return "0", hilos_defecto
    tiempo_ms = f"{float(coincidencia.group(1)):.2f}"
    hilos = coincidencia.group(2)
    return tiempo_ms, hilos


def ejecutar_motor(filtros: str, datos_entrada: bytes) -> tuple[int, bytes, str, str, str]:
    """Ejecuta el motor C++ sobre los bytes recibidos usando archivos temporales."""
    with tempfile.TemporaryDirectory(prefix="motor_") as dir_tmp:
        ruta_entrada = os.path.join(dir_tmp, "entrada.img")
        ruta_salida = os.path.join(dir_tmp, "salida.img")
        with open(ruta_entrada, "wb") as archivo_in:
            archivo_in.write(datos_entrada)

        with SEMAFORO_MOTOR:
            proceso = subprocess.run(
                [BINARIO_MOTOR, filtros, ruta_entrada, ruta_salida, "--tiempo"],
                capture_output=True,
                text=True,
                check=False,
            )

        if proceso.returncode != 0:
            mensaje = proceso.stderr.strip() or "error al ejecutar el motor"
            return proceso.returncode, b"", "0", "0", mensaje

        with open(ruta_salida, "rb") as archivo_out:
            datos_salida = archivo_out.read()

        tiempo_ms, hilos = parsear_metricas(proceso.stdout)
        return 0, datos_salida, tiempo_ms, hilos, ""


class ManejadorTrabajador(BaseHTTPRequestHandler):
    """Atiende /healthz, /readyz y POST /procesar."""

    protocol_version = "HTTP/1.1"

    def _enviar_texto(self, codigo: int, mensaje: str) -> None:
        cuerpo = (mensaje + "\n").encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self) -> None:  # noqa: N802
        ruta = urlparse(self.path).path
        if ruta == "/healthz":
            self._enviar_texto(200, "ok")
            return
        if ruta == "/readyz":
            if motor_disponible():
                self._enviar_texto(200, "ready")
            else:
                self._enviar_texto(503, "motor no disponible")
            return
        self._enviar_texto(404, "ruta no encontrada")

    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        if url.path != "/procesar":
            self._enviar_texto(404, "ruta no encontrada")
            return

        parametros = parse_qs(url.query)
        cadena_filtros = parametros.get("filtros", [""])[0]
        filtros, error_filtros = validar_filtros(cadena_filtros)
        if error_filtros:
            self._enviar_texto(400, error_filtros)
            return

        encabezado_longitud = self.headers.get("Content-Length")
        if encabezado_longitud is None:
            self._enviar_texto(400, "falta la cabecera Content-Length")
            return
        try:
            longitud = int(encabezado_longitud)
        except ValueError:
            self._enviar_texto(400, "Content-Length inválido")
            return
        if longitud <= 0:
            self._enviar_texto(400, "el cuerpo de la imagen está vacío")
            return

        datos_entrada = self.rfile.read(longitud)
        codigo, datos_salida, tiempo_ms, hilos, error_motor = ejecutar_motor(
            filtros, datos_entrada
        )
        if codigo != 0:
            self._enviar_texto(400, error_motor)
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(datos_salida)))
        self.send_header("X-Tiempo-Ms", tiempo_ms)
        self.send_header("X-Hilos", hilos)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(datos_salida)

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write(f"[trabajador] {self.address_string()} - {fmt % args}\n")


def main() -> None:
    servidor = ThreadingHTTPServer(("0.0.0.0", PUERTO), ManejadorTrabajador)

    def detener(_signum: int, _frame: object) -> None:
        threading.Thread(target=servidor.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, detener)
    signal.signal(signal.SIGINT, detener)

    sys.stderr.write(
        f"[trabajador] escuchando en 0.0.0.0:{PUERTO} "
        f"(OMP_NUM_THREADS={os.environ.get('OMP_NUM_THREADS', 'auto')}, "
        f"motor={BINARIO_MOTOR})\n"
    )
    try:
        servidor.serve_forever()
    finally:
        servidor.server_close()


if __name__ == "__main__":
    main()
