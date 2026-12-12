# dictado

Botón **Dictar** sobre el prompt de Claude Code. Graba el micrófono, transcribe con whisper en tu propio equipo y escribe el texto en el campo del prompt, sin enviarlo: lo revisas y presionas Enter.

- Funciona en Windows, en la terminal (cmd o PowerShell).
- El audio no sale del equipo y no consume tokens del modelo.
- El texto aparece por tramos mientras hablas, no solo al terminar.

## Requisitos

- Windows 10 u 11.
- Claude Code con soporte de mods (probado en la versión 2.1.346).
- Python 3 con `openai-whisper` (modelo en CPU; no requiere GPU).
- `ffmpeg` en el PATH.

## Instalación

```
pip install openai-whisper
winget install Gyan.FFmpeg
```

Después, desde Claude Code:

```
claude plugin marketplace add matias00allende/claude-code-skills-toolkit
claude plugin install dictado@matias-allende
```

La primera vez que se dicta, whisper descarga el modelo elegido (`small` pesa unos 460 MB) y verifica su suma SHA256. Las siguientes veces se usa la copia local.

## Uso

1. Pulsa `[ Dictar ]`, la fila que aparece sobre el prompt. Si el clic no responde, enfoca la fila con `ctrl+x tab` y presiona Enter.
2. Habla con normalidad, con tus pausas. Puedes hablar desde unos segundos hasta 10 minutos.
3. El texto va apareciendo en el prompt. Pulsa `[ Detener ]` al terminar.
4. Revisa el texto y presiona Enter.

Mientras graba, la fila muestra "Grabando...". Si algo falla (micrófono ocupado, whisper no instalado, diccionario inválido), el motivo aparece junto al botón.

## Ajustes

Funcionan con sus valores por defecto: no hace falta configurar nada. Al instalar, Claude Code avisa que hay ajustes sin definir; es solo informativo. Para cambiarlos, ejecuta `/plugin configure dictado@matias-allende` o instala con `--config CLAVE=VALOR`.

| Ajuste | Valor por defecto | Para qué sirve |
|---|---|---|
| Micrófono | vacío | Nombre exacto del dispositivo de audio de Windows. Vacío usa el primero disponible. Si el nombre no existe, usa el primero y lo avisa. Para listar los nombres: `ffmpeg -list_devices true -f dshow -i dummy` |
| Modelo de whisper | `small` | `tiny`, `base`, `small` o `medium`. Más grande es más preciso y más lento en CPU |
| Idioma del dictado | `es` | Código ISO 639-1 (`es`, `en`, `pt`, `fr`...) |
| Comando de Python | `python` | Ejecutable donde está instalado `openai-whisper` |
| Diccionario propio | vacío | Ruta de un JSON con correcciones propias (ver más abajo) |

## Cómo funciona

| Pieza | Qué hace |
|---|---|
| `hooks/register.tsx` | Dibuja el botón sobre el prompt, lanza el worker y escribe en el prompt cada tramo que llega |
| `scripts/dictar_worker.py` | Captura el micrófono con `ffmpeg`, agrupa el audio en tramos y los transcribe con whisper |

El audio se graba sin interrupciones. Para transcribir, el worker lo agrupa en tramos: cierra un tramo en una pausa de 1,5 s o más pasados 10 s, o a los 25 s en el punto más silencioso. Las pausas normales al hablar no cortan. Los tramos que whisper marca como ruido sin voz se descartan, para que el silencio o los golpes de teclado no generen texto.

El último dictado completo queda en `%TEMP%\dictado_ultimo.txt` y se sobrescribe en cada uso, por si el texto no pudo escribirse en el prompt. El mod no guarda audio.

## Correcciones de texto

Whisper escribe las horas como números sueltos ("1 41 horas"). El mod las corrige a "1:41 horas" y no toca rangos como "de 8 a 12 horas".

Para agregar correcciones propias, crea un JSON y pon su ruta en el ajuste *Diccionario propio*:

```json
{
  "mal oído": "forma correcta",
  "re:\\b(\\d+) por ciento\\b": "\\1 %"
}
```

Una clave literal se reemplaza sin distinguir mayúsculas. Una clave que empieza con `re:` es una expresión regular y el reemplazo admite `\1`, `\2`. Una regla inválida se omite y se avisa junto al botón.

## Privacidad

- El audio se procesa solo en tu equipo y no se guarda.
- La única conexión de red es la descarga inicial del modelo de whisper.
- El texto lo envías tú: el mod solo lo escribe en el prompt.
- El mod no tiene telemetría ni cuentas.

## Limitaciones conocidas

- Solo Windows: la captura usa DirectShow (`dshow`) de `ffmpeg`.
- En CPU, con el modelo `small`, transcribir toma cerca de la mitad de la duración del audio. Con un equipo ocupado puede tardar más.
- Los términos técnicos en inglés dentro de una frase en español se transcriben peor, sobre todo con modelos pequeños. Un diccionario propio ayuda con los que repites.
- Con ruido de fondo constante y alto, los tramos se cierran a los 25 s en vez de en las pausas, por lo que el texto aparece con más retraso.
- Mientras Claude Code muestra una pregunta sobre el prompt, el botón no se dibuja. Un dictado se detiene solo a los 10 minutos.

## Pruebas

```
claude plugin validate .
claude plugin test .
python -B -m unittest scripts/test_worker.py
```

Las pruebas cubren el botón, el corte de tramos en pausas, el filtro de ruido y el diccionario.

## Estructura

```
.claude-plugin/plugin.json        manifiesto y ajustes
hooks/hooks.json                  registra el módulo
hooks/register.tsx                botón y escritura en el prompt
hooks/register.test.ts            pruebas del botón
scripts/dictar_worker.py          captura y transcripción
scripts/diccionario.json          correcciones compartidas
scripts/test_worker.py            pruebas del worker
types/index.d.ts                  tipos del estado del mod
LICENSE                           MIT
```

El motor genera `.claude-plugin/types/` y `tsconfig.json` al cargar el mod; ambos están en `.gitignore`.

## Dependencias de terceros

[openai-whisper](https://github.com/openai/whisper) (MIT) y [ffmpeg](https://ffmpeg.org/) se instalan por separado; este repositorio no los redistribuye.

## Licencia

MIT. Ver [LICENSE](LICENSE).

## Autor

Matías Allende
[LinkedIn](https://www.linkedin.com/in/matiasallende/) · [GitHub](https://github.com/matias00allende)
