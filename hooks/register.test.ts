import { expect, test } from 'claude-code/testing'

const SURFACES = ['terminal', 'desktop'] as const

const BAND = {
  plugin: 'dictado',
  component: 'AbovePrompt',
  props: {
    hasSurvey: false,
    isCollapsed: false,
    isWorking: false,
    maxRows: 5,
    bodyColumns: 80,
    scroll: { offset: 0, bodyRows: 5 },
    view: {},
  },
} as const

type Addr = { plugin: string; key: string }
type Cell = { value: unknown; version: number }

// El motor, simulado debajo del plugin: un almacén de estado en memoria y el entorno del mod.
// Los hooks de una prueba son el fondo de la cadena: lo que responden llega al plugin tal cual.
const engine = (
  on: (event: never, hook: never) => void,
  seed: Record<string, unknown> = {},
) => {
  const on_ = on as unknown as (event: string, hook: (...args: never[]) => unknown) => void
  const mem = new Map<string, Cell>(Object.entries(seed).map(([k, v]) => [k, { value: v, version: 1 }]))
  const id = (e: Addr) => `${e.plugin}.${e.key}`

  on_('state.get', ((_: unknown, e: Addr) => ({ value: mem.get(id(e)) ?? { value: undefined, version: 0 } })) as never)
  on_('state.set', ((_: unknown, e: Addr & { value: unknown }) => {
    const version = (mem.get(id(e))?.version ?? 0) + 1
    mem.set(id(e), { value: e.value, version })

    return { value: { isSet: true, version } }
  }) as never)
  on_('process.hookEnv', (() => ({
    value: { CLAUDE_PLUGIN_ROOT: 'MOD_ROOT', CLAUDE_PLUGIN_DATA: 'MOD_DATA' },
  })) as never)

  return { phase: () => mem.get('dictado.phase')?.value, note: () => mem.get('dictado.note')?.value }
}

for (const surface of SURFACES) {
  test(`muestra el botón Dictar en ${surface}`, async ($, on) => {
    engine(on as never)
    const ui = await $.ui.mount({ ...BAND, surface } as never)

    expect((await ui.findAll({ type: 'Button', key: 'dictar' })).length).toBe(1)
    expect((await ui.findAll({ type: 'Text', text: /Grabando/ })).length).toBe(0)

    await ui.unmount()
  })
}

test('sin dictado activo el botón vuelve a Dictar', async ($, on) => {
  // Estado "recording" sin grabación activa (por ejemplo, tras recargar el mod).
  const state = engine(on as never, { 'dictado.phase': 'recording' })
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)

  expect((await ui.findAll({ type: 'Text', text: /Grabando/ })).length).toBe(1)

  await ui.press({ key: 'dictar' })

  expect(state.phase()).toBe('idle')
  expect(String(state.note()).includes('Se perdió la grabación')).toBe(true)

  await ui.unmount()
})

test('al iniciar, el botón vuelve a Dictar aunque el estado haya quedado a medias', async ($, on) => {
  const state = engine(on as never, {
    'dictado.phase': 'transcribing',
    'dictado.note': 'texto de un dictado anterior',
  })
  ;(on as unknown as (e: string, h: (_: unknown, e: { cwd: string }) => unknown) => void)(
    'session.start',
    (_, e) => ({ cwd: e.cwd }),
  )

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  expect(state.phase()).toBe('idle')
  expect(state.note()).toBe('')
})

test('flujo completo: dictar, el texto llega al prompt y detener', async ($, on) => {
  const state = engine(on as never)
  const opened: string[][] = []
  const sent: string[] = []
  const fills: string[] = []
  let release: () => void = () => undefined
  const stopped = new Promise<void>(resolve => {
    release = resolve
  })
  let reads = 0
  const on_ = on as unknown as (event: string, hook: (...args: never[]) => unknown) => void

  // Un worker simulado: emite un tramo de texto y cierra cuando recibe STOP.
  on_('process.open', ((_: unknown, e: { argv: string[] }) => {
    opened.push([...e.argv])

    return { value: { token: 'worker-1' } }
  }) as never)
  on_('process.send', ((_: unknown, e: { text: string }) => {
    sent.push(e.text)
    release()

    return { value: undefined }
  }) as never)
  on_('process.read', (async () => {
    reads += 1

    if (reads === 1) {
      return { value: { stream: 'stdout', text: '{"event":"ready"}\n{"event":"text","text":"hola mundo"}\n' } }
    }

    await stopped

    return {
      value:
        reads === 2
          ? { stream: 'stdout', text: '{"event":"done","text":"hola mundo"}\n' }
          : { exit: { code: 0, signal: null } },
    }
  }) as never)
  on_('prompt.fill', ((_: unknown, e: { text: string }) => {
    fills.push(e.text)

    return { isFilled: true }
  }) as never)

  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)

  await ui.press({ key: 'dictar' })

  expect(opened.length).toBe(1)
  const first = opened[0] ?? []
  expect(first[0]).toBe('python')
  expect(first.some(a => a.endsWith('dictar_worker.py'))).toBe(true)
  expect(fills).toEqual(['hola mundo '])
  expect(state.phase()).toBe('recording')

  await ui.press({ key: 'dictar' }) // Detener

  expect(sent).toEqual(['STOP\n'])
  expect(state.phase()).toBe('idle')

  await ui.unmount()
})

type Hook = (event: string, hook: (...args: never[]) => unknown) => void

// Worker simulado que responde con una lista fija de eventos y termina con `code`.
const scripted = (on: unknown, lines: string[], code: number) => {
  const on_ = on as Hook
  const pieces = [
    ...lines.map(l => ({ stream: 'stdout', text: `${l}\n` })),
    { exit: { code, signal: null } },
  ]
  let i = 0
  const opened = { count: 0 }

  on_('process.open', (() => {
    opened.count += 1

    return { value: { token: 'worker-x' } }
  }) as never)
  on_('process.send', (() => ({ value: undefined })) as never)
  on_('process.read', (() => ({ value: pieces[Math.min(i++, pieces.length - 1)] })) as never)
  on_('prompt.fill', (() => ({ isFilled: true })) as never)

  return opened
}

test('un fallo del worker se muestra junto al botón y no deja atascado', async ($, on) => {
  const state = engine(on as never)
  scripted(on, ['{"event":"error","message":"ffmpeg no pudo capturar audio: dispositivo ocupado"}'], 1)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)

  await ui.press({ key: 'dictar' })

  expect(state.phase()).toBe('idle')
  expect(String(state.note()).includes('dispositivo ocupado')).toBe(true)

  await ui.unmount()
})

test('un aviso del worker (micrófono distinto) se muestra aunque haya texto', async ($, on) => {
  const state = engine(on as never)
  scripted(
    on,
    [
      '{"event":"warn","message":"Micrófono \'X\' no encontrado; usando \'Y\'"}',
      '{"event":"text","text":"hola"}',
      '{"event":"done","text":"hola"}',
    ],
    0,
  )
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)

  await ui.press({ key: 'dictar' })

  expect(state.phase()).toBe('idle')
  expect(String(state.note()).includes("usando 'Y'")).toBe(true)

  await ui.unmount()
})

test('sin voz el mod avisa "No se escuchó nada" y no inserta texto', async ($, on) => {
  const state = engine(on as never)
  scripted(on, ['{"event":"ready"}', '{"event":"done","text":""}'], 0)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)

  await ui.press({ key: 'dictar' })

  expect(state.phase()).toBe('idle')
  expect(state.note()).toBe('No se escuchó nada')

  await ui.unmount()
})

test('un doble clic abre un solo worker', async ($, on) => {
  engine(on as never)
  const opened = scripted(on, ['{"event":"done","text":""}'], 0)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)

  await Promise.all([ui.press({ key: 'dictar' }), ui.press({ key: 'dictar' })])

  expect(opened.count).toBe(1)

  await ui.unmount()
})

test('los ajustes del usuario llegan al comando del worker', {
  options: { microfono: 'Mi micrófono USB', modelo: 'tiny', idioma: 'en', python: 'py', diccionario: 'RUTA_DICCIONARIO' },
}, async ($, on) => {
  engine(on as never)
  const argvs: string[][] = []
  const on_ = on as unknown as Hook

  on_('process.open', ((_: unknown, e: { argv: string[] }) => {
    argvs.push([...e.argv])

    return { value: { token: 'w' } }
  }) as never)
  on_('process.send', (() => ({ value: undefined })) as never)
  on_('process.read', (() => ({ value: { exit: { code: 0, signal: null } } })) as never)
  on_('prompt.fill', (() => ({ isFilled: true })) as never)

  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)
  await ui.press({ key: 'dictar' })

  const a = argvs[0] ?? []
  expect(a[0]).toBe('py')
  expect(a[a.indexOf('--mic') + 1]).toBe('Mi micrófono USB')
  expect(a[a.indexOf('--model') + 1]).toBe('tiny')
  expect(a[a.indexOf('--lang') + 1]).toBe('en')
  expect(a[a.indexOf('--dictionary') + 1]).toBe('RUTA_DICCIONARIO')

  await ui.unmount()
})

test('sin ajustes usa los valores por defecto del manifiesto', async ($, on) => {
  engine(on as never)
  const argvs: string[][] = []
  const on_ = on as unknown as Hook

  on_('process.open', ((_: unknown, e: { argv: string[] }) => {
    argvs.push([...e.argv])

    return { value: { token: 'w' } }
  }) as never)
  on_('process.send', (() => ({ value: undefined })) as never)
  on_('process.read', (() => ({ value: { exit: { code: 0, signal: null } } })) as never)
  on_('prompt.fill', (() => ({ isFilled: true })) as never)

  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)
  await ui.press({ key: 'dictar' })

  const a = argvs[0] ?? []
  expect(a[0]).toBe('python')
  expect(a[a.indexOf('--mic') + 1]).toBe('')
  expect(a[a.indexOf('--model') + 1]).toBe('small')
  expect(a[a.indexOf('--lang') + 1]).toBe('es')
  expect(a[a.indexOf('--dictionary') + 1]).toBe('')

  await ui.unmount()
})
