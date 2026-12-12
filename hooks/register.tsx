import { atom, read, update } from 'claude-code'
import type { ProcessChildren, Register } from 'claude-code'

import type { Phase } from '../types'

const phase = atom({ plugin: 'dictado', key: 'phase' } as const, 'idle' as Phase)
const note = atom({ plugin: 'dictado', key: 'note' } as const, '')

const MAX_SECONDS = '600'
// Ruta (en la carpeta temporal) donde el worker deja el último dictado; se sobrescribe en cada uso.
const LAST_FILE_HINT = '%TEMP%\\dictado_ultimo.txt'

type Recorder = Awaited<ReturnType<ProcessChildren['open']>>

type WorkerEvent = { event: string; text?: string; message?: string }

const parseEvent = (line: string): WorkerEvent | undefined => {
  try {
    return JSON.parse(line) as WorkerEvent
  } catch {
    return undefined
  }
}

export const register: Register = (on, options) => {
  // Ajustes del usuario (ver userConfig en plugin.json).
  const mic = String(options.microfono ?? '')
  const model = String(options.modelo ?? 'small')
  const lang = String(options.idioma ?? 'es')
  const python = String(options.python ?? 'python')
  const dictionary = String(options.diccionario ?? '')

  // Dictado en curso.
  let held: Recorder | undefined
  // Evita dos arranques por doble clic mientras se abre el worker.
  let isStarting = false

  // Al iniciar o recargar el mod, el botón vuelve a "Dictar".
  on('session.start', async ($, e, next) => {
    await update($, phase, () => 'idle')
    await update($, note, () => '')

    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey) {
      return next(e)
    }

    const current = await read($, phase)
    const message = await read($, note)
    const { Box, Button, Text } = $.ui.resolve(e)

    // Lee los eventos del worker y escribe cada tramo de texto en el prompt apenas llega.
    const listen = async (recorder: Recorder) => {
      let pending = ''
      let inserted = false
      let failure = ''
      let warning = ''

      try {
        for (;;) {
          const piece = await $.process.read({ token: recorder.token })

          if ('exit' in piece) {
            const code = (piece.exit as { code?: number | null }).code

            if (code !== 0 && failure === '') {
              failure = 'El dictado terminó con error'
            }

            break
          }

          if (!('text' in piece) || piece.stream !== 'stdout') {
            continue
          }

          pending += piece.text
          const lines = pending.split('\n')
          pending = lines.pop() ?? ''

          for (const line of lines) {
            const ev = parseEvent(line)

            if (ev === undefined) {
              continue
            }

            if (ev.event === 'text' && ev.text) {
              const filled = await $.prompt.fill({ text: `${ev.text} `, mode: 'insert' })
              inserted = true

              if (!filled.isFilled) {
                failure = `No pude escribir en el prompt; el texto queda en ${LAST_FILE_HINT}`
              }
            } else if (ev.event === 'warn') {
              warning = ev.message ?? ''
            } else if (ev.event === 'error') {
              failure = ev.message ?? 'Error del dictado'
            }
          }
        }
      } catch {
        failure = 'Error leyendo el dictado'
      } finally {
        if (held === recorder) {
          held = undefined
        }

        if (failure !== '') {
          await update($, note, () => failure)
        } else if (warning !== '') {
          await update($, note, () => warning)
        } else if (!inserted) {
          await update($, note, () => 'No se escuchó nada')
        }

        await update($, phase, () => 'idle')
      }
    }

    const toggle = async () => {
      const state = await read($, phase)

      // Sin dictado activo (por ejemplo, tras recargar el mod): volver a "Dictar".
      if (state !== 'idle' && held === undefined) {
        await update($, note, () => 'Se perdió la grabación (el mod se recargó); vuelve a dictar')
        await update($, phase, () => 'idle')

        return
      }

      if (state === 'transcribing') {
        return
      }

      if (state === 'idle') {
        if (isStarting) {
          return
        }

        isStarting = true

        try {
          await update($, note, () => '')
          const env = await $.process.hookEnv()
          const recorder = await $.process.open({
            argv: [
              python, `${env.CLAUDE_PLUGIN_ROOT}/scripts/dictar_worker.py`,
              '--mic', mic, '--model', model, '--lang', lang, '--max-seconds', MAX_SECONDS,
              '--dictionary', dictionary,
            ],
            env: { PYTHONIOENCODING: 'utf-8' },
          })
          held = recorder
          await update($, phase, () => 'recording')
          void listen(recorder)
        } catch {
          await update($, note, () => 'No se pudo iniciar el dictado (python o ffmpeg)')
        } finally {
          isStarting = false
        }

        return
      }

      // state === 'recording': el worker termina el tramo en curso y cierra solo.
      await update($, phase, () => 'transcribing')

      if (held !== undefined) {
        await $.process.send({ token: held.token, text: 'STOP\n' }).catch(() => undefined)
      }
    }

    const label =
      current === 'idle' ? '[ Dictar ]' : current === 'recording' ? '[ Detener ]' : 'Terminando...'

    return (
      <Box>
        {current === 'transcribing' ? (
          <Text dimColor>{label} </Text>
        ) : (
          <Button key="dictar" label={label} onPress={toggle} />
        )}
        {current === 'recording' ? <Text bold> Grabando... </Text> : null}
        {message !== '' ? <Text dimColor> {message}</Text> : null}
      </Box>
    )
  })
}
