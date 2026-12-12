export type Phase = 'idle' | 'recording' | 'transcribing'

declare module 'claude-code' {
  interface PluginState {
    dictado: { phase: Phase; note: string }
  }
}
