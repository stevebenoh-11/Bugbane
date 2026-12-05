// Vitest setup (jsdom): unmount between tests, and a WebSocket that never connects so the live hub
// stays in polling mode unless a test drives it.
import { cleanup } from '@testing-library/react'
import { afterEach } from 'vitest'

class SilentWebSocket {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSING = 2
  static readonly CLOSED = 3
  readyState = SilentWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  readonly url: string
  constructor(url: string) {
    this.url = url
  }
  close(): void {
    this.readyState = SilentWebSocket.CLOSED
  }
  send(): void {}
}

class NoopResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

Object.assign(globalThis, { WebSocket: SilentWebSocket })
if (!('ResizeObserver' in globalThis)) Object.assign(globalThis, { ResizeObserver: NoopResizeObserver })

afterEach(() => {
  cleanup()
  sessionStorage.clear()
})
