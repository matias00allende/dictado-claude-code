"""Worker de dictado: captura el microfono con ffmpeg, agrupa el audio en tramos
y transcribe cada tramo con whisper local mientras la persona sigue hablando.

La grabacion nunca se corta: los tramos solo deciden cuando se manda audio a whisper.

Protocolo
  stdin : una linea "STOP" termina la captura.
  stdout: una linea JSON por evento (UTF-8):
          {"event":"ready"}                      modelo cargado
          {"event":"text","text":"..."}          tramo transcrito
          {"event":"warn","message":"..."}       aviso; el dictado sigue
          {"event":"done","text":"<completo>"}   fin; ya no habra mas eventos
          {"event":"error","message":"..."}      fallo; el proceso termina con codigo 1

Uso: python dictar_worker.py --mic "<nombre dshow>" [--input archivo.wav]
         [--model small] [--lang es] [--max-seconds 600] [--dictionary ruta.json]
         [--last-file ruta.txt]

El ultimo dictado completo queda en --last-file (por defecto en la carpeta temporal).
"""
import argparse
import collections
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading

import numpy as np

SR = 16000
FRAME = SR // 10            # 100 ms
BYTES_FRAME = FRAME * 2     # int16 mono
MIN_FRAMES = 100            # no cortar antes de 10 s
MAX_FRAMES = 250            # forzar corte a los 25 s (whisper trabaja en ventanas de 30 s)
SIL_FRAMES = 15             # solo una pausa larga (1,5 s) es punto de corte; las pausas normales del habla no cortan
MIN_THR = 150.0             # RMS minimo para considerar voz
MIN_VOICED = 0.08           # fraccion minima de tramos con voz para transcribir
MAX_NO_SPEECH = 0.5          # whisper marca como "sin voz" el ruido que no es habla (voz real: <= 0,05; ruido: ~0,85)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def emit(**kw):
    try:
        print(json.dumps(kw, ensure_ascii=False), flush=True)
    except OSError:  # la tuberia se cerro: nadie escucha
        pass


def frame_rms(pcm):
    n = len(pcm) // FRAME
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    f = pcm[: n * FRAME].astype(np.float32).reshape(n, FRAME)
    return np.sqrt((f * f).mean(axis=1))


def threshold(rms):
    # Fraccion del nivel de voz (percentil 90), con piso fijo. Si hay un ruido de fondo
    # constante claramente por debajo de la voz (percentil 10), el umbral lo supera para
    # que las pausas se detecten tambien con ruido. Con habla continua no interviene.
    p10, p90 = (float(v) for v in np.percentile(rms, [10, 90]))
    suelo = 1.5 * p10 if p10 < 0.3 * p90 else 0.0
    return max(MIN_THR, 0.10 * p90, suelo)


def has_speech(pcm):
    rms = frame_rms(pcm)
    if len(rms) == 0:
        return False
    return float((rms > threshold(rms)).mean()) >= MIN_VOICED


def keep_segment(seg):
    """Descarta lo que whisper considera ruido sin voz (texto inventado ante silencio o clics)."""
    return seg["no_speech_prob"] <= MAX_NO_SPEECH


def find_cut(rms):
    """Indice de tramo (100 ms) donde cortar, o None si todavia no corresponde."""
    n = len(rms)
    if n >= MAX_FRAMES:
        tail = rms[n - 50 :]
        return n - 50 + int(np.argmin(tail)) + 1
    if n >= MIN_FRAMES and bool((rms[-SIL_FRAMES:] <= threshold(rms)).all()):
        return n
    return None


def _read_rules(ruta):
    """Devuelve (reglas, avisos) de un JSON de correcciones. Una regla invalida se omite y se avisa."""
    with open(ruta, encoding="utf-8") as fh:
        datos = json.load(fh)
    reglas, avisos = [], []
    for k, v in datos.items():
        if k.startswith("_"):
            continue
        try:
            if k.startswith("re:"):  # expresion regular; en el reemplazo, \1 \2 ...
                reglas.append((re.compile(k[3:], re.IGNORECASE), v))
            else:                    # palabra o frase literal, sin distinguir mayusculas
                reglas.append((re.compile(r"\b" + re.escape(k) + r"\b", re.IGNORECASE), v))
        except re.error as exc:
            avisos.append(f"regla omitida {k!r}: {exc}")
    return reglas, avisos


def load_corrections(script_dir, extra=""):
    """Reglas del diccionario compartido y, si se indica, del diccionario propio de la persona."""
    reglas, avisos = [], []
    base = os.path.join(script_dir, "diccionario.json")
    if os.path.exists(base):
        reglas, avisos = _read_rules(base)
    if extra:
        try:
            r2, a2 = _read_rules(extra)
            reglas += r2
            avisos += a2
        except (OSError, ValueError) as exc:
            avisos.append(f"diccionario propio no se pudo leer ({extra}): {exc}")
    return reglas, avisos


def apply_corrections(texto, reglas):
    for patron, nuevo in reglas:
        try:
            texto = patron.sub(nuevo, texto)
        except (re.error, IndexError):  # reemplazo mal formado: se omite esa regla
            continue
    return texto


def list_audio_devices():
    """Nombres de los dispositivos de audio de dshow; lista vacia si no se pudo leer."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return re.findall(r'"([^"]+)" \(audio\)', r.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mic", default="")
    ap.add_argument("--input", default="")
    ap.add_argument("--model", default="small")
    ap.add_argument("--lang", default="es")
    ap.add_argument("--max-seconds", type=int, default=600)
    ap.add_argument("--dictionary", default="")
    ap.add_argument("--last-file", default=os.path.join(tempfile.gettempdir(), "dictado_ultimo.txt"))
    a = ap.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

    base = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if a.input:
        base += ["-re", "-i", a.input]
    else:
        devices = list_audio_devices()
        if devices and a.mic not in devices:
            if a.mic:  # vacio = el primero disponible, sin aviso
                emit(event="warn", message=f"Micrófono '{a.mic}' no encontrado; usando '{devices[0]}'")
            a.mic = devices[0]
        base += ["-f", "dshow", "-i", f"audio={a.mic}"]
    cmd = base + ["-t", str(a.max_seconds), "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]

    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=NO_WINDOW,
        )
    except OSError as exc:
        emit(event="error", message=f"no se pudo iniciar ffmpeg: {exc}")
        return 1

    audio_q = queue.Queue()
    stop = threading.Event()
    received = {"bytes": 0}
    ffmpeg_err = collections.deque(maxlen=5)

    def pump():
        while True:
            chunk = proc.stdout.read(BYTES_FRAME)
            if not chunk:
                break
            received["bytes"] += len(chunk)
            audio_q.put(chunk)
        audio_q.put(None)

    def drain_stderr():
        for raw in proc.stderr:
            linea = raw.decode("utf-8", errors="replace").strip()
            if linea:
                ffmpeg_err.append(linea)

    def watch_stdin():
        for line in sys.stdin:
            if line.strip().upper() == "STOP":
                stop.set()
                return
        stop.set()  # stdin cerrado: el padre murio

    for target in (pump, drain_stderr, watch_stdin):
        threading.Thread(target=target, daemon=True).start()

    textos = []

    def save_last():
        completo = " ".join(textos).strip()
        if completo:
            try:
                with open(a.last_file, "w", encoding="utf-8") as fh:
                    fh.write(completo + "\n")
            except OSError:
                pass
        return completo

    # La captura ya corre mientras se carga el modelo: no se pierde audio.
    try:
        import whisper

        model = whisper.load_model(a.model)
    except Exception as exc:  # noqa: BLE001 - cualquier fallo de carga se informa
        proc.kill()
        emit(event="error", message=f"no se pudo cargar whisper ({a.model}): {type(exc).__name__}: {exc}")
        return 1

    try:
        corrections, avisos = load_corrections(os.path.dirname(os.path.abspath(__file__)), a.dictionary)
    except (OSError, ValueError) as exc:
        corrections, avisos = [], [f"diccionario.json no se pudo leer: {exc}"]
    for aviso in avisos:
        emit(event="warn", message=aviso)
    emit(event="ready")

    def transcribe(pcm_bytes):
        pcm = np.frombuffer(pcm_bytes, dtype=np.int16)
        if not has_speech(pcm):
            return
        audio = pcm.astype(np.float32) / 32768.0
        r = model.transcribe(
            audio, language=a.lang, fp16=False, temperature=0,
            condition_on_previous_text=False,
        )
        partes = [seg["text"] for seg in r["segments"] if keep_segment(seg)]
        texto = apply_corrections("".join(partes).strip(), corrections)
        if texto:
            textos.append(texto)
            emit(event="text", text=texto)

    buf = bytearray()
    q_sent = False
    eof = False
    try:
        while not eof:
            try:
                chunk = audio_q.get(timeout=0.2)
            except queue.Empty:
                chunk = b""
            if chunk is None:
                eof = True
            else:
                buf += chunk

            if stop.is_set() and not q_sent:
                q_sent = True
                try:
                    proc.stdin.write(b"q")
                    proc.stdin.flush()
                except OSError:
                    pass

            while True:
                n = len(buf) // BYTES_FRAME
                if n == 0:
                    break
                pcm = np.frombuffer(bytes(buf[: n * BYTES_FRAME]), dtype=np.int16)
                cut = find_cut(frame_rms(pcm))
                if cut is None:
                    break
                transcribe(bytes(buf[: cut * BYTES_FRAME]))
                del buf[: cut * BYTES_FRAME]

        if len(buf) >= BYTES_FRAME:
            transcribe(bytes(buf))
    except Exception as exc:  # noqa: BLE001 - se informa al padre y se sale
        save_last()
        proc.kill()
        emit(event="error", message=f"{type(exc).__name__}: {exc}")
        return 1

    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()

    detalle = " | ".join(ffmpeg_err)
    if proc.returncode not in (0, None) and received["bytes"] == 0:
        # ffmpeg no entrego nada: un micro ocupado o desconectado no es "silencio".
        emit(event="error", message=f"ffmpeg no pudo capturar audio: {detalle or 'sin detalle'}")
        return 1
    if proc.returncode not in (0, None):
        emit(event="warn", message=f"La captura se interrumpió (ffmpeg): {detalle or 'sin detalle'}")

    emit(event="done", text=save_last())
    return 0


if __name__ == "__main__":
    sys.exit(main())
