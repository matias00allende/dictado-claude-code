"""Pruebas de la logica pura del worker (sin micrófono ni whisper).

Ejecutar: python -B -m unittest scripts/test_worker.py   (desde la carpeta del mod)
Cada prueba falla si se rompe la regla que describe.
"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dictar_worker as w  # noqa: E402

RNG = np.random.default_rng(0)


def voz(s, amp=2000):
    return RNG.normal(0, amp, int(s * w.SR)).astype(np.int16)


def silencio(s):
    return RNG.normal(0, 40, int(s * w.SR)).astype(np.int16)


def primer_corte(*partes):
    """Simula el worker: evalua cada 100 ms y devuelve el primer corte."""
    rms = w.frame_rms(np.concatenate(partes))
    for n in range(1, len(rms) + 1):
        c = w.find_cut(rms[:n])
        if c is not None:
            return c
    return None


def d(s):
    return int(round(s * 10))


class Segmentacion(unittest.TestCase):
    def test_pausa_normal_no_corta(self):
        self.assertIsNone(primer_corte(voz(12), silencio(0.8), voz(3)))

    def test_pausa_larga_corta(self):
        c = primer_corte(voz(12), silencio(1.6))
        self.assertTrue(d(13) <= c <= d(14), c)

    def test_tramo_corto_no_corta(self):
        self.assertIsNone(primer_corte(voz(5), silencio(2)))

    def test_habla_continua_corta_a_los_25_s(self):
        c = primer_corte(voz(30))
        self.assertTrue(200 <= c <= 250, c)

    def test_voz_suave_tambien_corta(self):
        c = primer_corte(voz(12, 400), silencio(1.6))
        self.assertTrue(d(13) <= c <= d(14), c)

    def test_silencio_no_se_transcribe(self):
        self.assertFalse(w.has_speech(silencio(8)))

    def test_voz_si_se_transcribe(self):
        self.assertTrue(w.has_speech(np.concatenate([silencio(1), voz(4)])))


class Ruido(unittest.TestCase):
    def test_ruido_sin_voz_se_descarta_y_la_voz_se_conserva(self):
        self.assertFalse(w.keep_segment({"no_speech_prob": 0.85}))
        self.assertTrue(w.keep_segment({"no_speech_prob": 0.05}))
        self.assertTrue(w.keep_segment({"no_speech_prob": 0.5}))

    def test_pausa_larga_se_detecta_con_ruido_de_fondo_constante(self):
        ruido = lambda s: RNG.normal(0, 270, int(s * w.SR)).astype(np.int16)
        c = primer_corte(voz(12) + ruido(12), ruido(1.6))
        self.assertTrue(d(13) <= c <= d(14), c)

    def test_habla_continua_no_corta_antes_de_tiempo_con_ruido_de_fondo(self):
        ruido = lambda s: RNG.normal(0, 270, int(s * w.SR)).astype(np.int16)
        c = primer_corte(voz(30) + ruido(30))
        self.assertTrue(200 <= c <= 250, c)


class Correcciones(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reglas, cls.avisos = w.load_corrections(os.path.dirname(os.path.abspath(__file__)))

    def aplicar(self, texto):
        return w.apply_corrections(texto, self.reglas)

    def test_diccionario_carga_sin_avisos(self):
        self.assertEqual(self.avisos, [])

    def test_hora_con_dos_puntos(self):
        self.assertEqual(self.aplicar("a las 14 30 horas"), "a las 14:30 horas")
        self.assertEqual(self.aplicar("1 41 horas"), "1:41 horas")
        self.assertEqual(self.aplicar("a las 14.30 horas"), "a las 14:30 horas")  # variante con punto, observada

    def test_rangos_y_horas_invalidas_no_se_tocan(self):
        for texto in ("trabajé de 8 a 12 horas", "dura 1 a 41 horas", "son 25 30 horas"):
            self.assertEqual(self.aplicar(texto), texto)

    def test_regla_invalida_se_omite(self):
        import re
        malas = [(re.compile(r"(a)"), r"\2")]  # grupo inexistente
        self.assertEqual(w.apply_corrections("a", malas), "a")


class DiccionarioPropio(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="dictado_test_")
        self.base = os.path.dirname(os.path.abspath(__file__))

    def tearDown(self):
        for nombre in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, nombre))
        os.rmdir(self.dir)

    def escribir(self, nombre, contenido):
        ruta = os.path.join(self.dir, nombre)
        with open(ruta, "w", encoding="utf-8") as fh:
            fh.write(contenido)
        return ruta

    def test_se_combina_con_el_compartido(self):
        propio = self.escribir("mio.json", '{"Cloud Code": "Claude Code"}')
        reglas, avisos = w.load_corrections(self.base, propio)
        self.assertEqual(avisos, [])
        self.assertEqual(w.apply_corrections("abre Cloud Code a las 9 15 horas", reglas), "abre Claude Code a las 9:15 horas")

    def test_archivo_ilegible_avisa_y_conserva_el_compartido(self):
        malo = self.escribir("malo.json", "{no es json")
        reglas, avisos = w.load_corrections(self.base, malo)
        self.assertEqual(len(avisos), 1)
        self.assertEqual(w.apply_corrections("a las 9 15 horas", reglas), "a las 9:15 horas")

    def test_archivo_inexistente_avisa(self):
        reglas, avisos = w.load_corrections(self.base, os.path.join(self.dir, "no_existe.json"))
        self.assertEqual(len(avisos), 1)

    def test_regex_invalida_en_el_propio_se_omite(self):
        propio = self.escribir("regex.json", '{"re:(": "x", "gato": "perro"}')
        reglas, avisos = w.load_corrections(self.base, propio)
        self.assertEqual(len(avisos), 1)
        self.assertEqual(w.apply_corrections("un gato", reglas), "un perro")


if __name__ == "__main__":
    unittest.main()
