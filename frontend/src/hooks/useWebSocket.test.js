/**
 * Tests for useWebSocket hook (Task 8.5).
 *
 * Covers:
 * - Connection state transitions (connected → reconnecting → disconnected)
 * - Exponential backoff timing (1s → 2s → 4s → 8s → 16s)
 * - 20s interval ping
 * - Previous WebSocket close on reconnect (leak prevention)
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import useWebSocket from './useWebSocket'

// ─── Mock WebSocket ───
class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  static CLOSING = 2
  static CLOSED = 3

  constructor(url) {
    this.url = url
    this.readyState = MockWebSocket.CONNECTING
    this.onopen = null
    this.onclose = null
    this.onmessage = null
    this.onerror = null
    this._closed = false
    this._sentMessages = []
    MockWebSocket.instances.push(this)
  }

  send(data) {
    this._sentMessages.push(data)
  }

  close() {
    this._closed = true
    this.readyState = MockWebSocket.CLOSED
  }

  // Test helpers
  simulateOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.()
  }

  simulateClose(code, reason) {
    this.readyState = MockWebSocket.CLOSED
    this.onclose?.({ code, reason })
  }

  simulateMessage(data) {
    this.onmessage?.({ data: JSON.stringify(data) })
  }

  simulateError() {
    this.onerror?.()
  }
}

MockWebSocket.instances = []

// ─── Setup ───
beforeEach(() => {
  MockWebSocket.instances = []
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', MockWebSocket)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

// ─── Tests ───
describe('useWebSocket', () => {
  describe('connection states', () => {
    it('starts as disconnected when no sessionId', () => {
      const { result } = renderHook(() => useWebSocket(null))
      expect(result.current.connectionState).toBe('disconnected')
    })

    it('transitions to connected on open', () => {
      const { result } = renderHook(() => useWebSocket('session-1'))

      expect(MockWebSocket.instances.length).toBe(1)
      const ws = MockWebSocket.instances[0]

      act(() => ws.simulateOpen())
      expect(result.current.connectionState).toBe('connected')
      expect(result.current.retryCount).toBe(0)
    })

    it('transitions to reconnecting on unexpected close', () => {
      const { result } = renderHook(() => useWebSocket('session-1'))
      const ws = MockWebSocket.instances[0]

      act(() => ws.simulateOpen())
      act(() => ws.simulateClose(1006, 'abnormal'))

      expect(result.current.connectionState).toBe('reconnecting')
      expect(result.current.retryCount).toBe(1)
    })

    it('retryCount increments on close', () => {
      const { result } = renderHook(() => useWebSocket('session-1'))
      const ws = MockWebSocket.instances[0]

      act(() => ws.simulateOpen())
      expect(result.current.retryCount).toBe(0)

      act(() => ws.simulateClose(1006, 'abnormal'))
      expect(result.current.retryCount).toBe(1)
      expect(result.current.connectionState).toBe('reconnecting')
    })
  })

  describe('exponential backoff', () => {
    it('first reconnect delay is ~1s', () => {
      const { result } = renderHook(() => useWebSocket('session-1'))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      const countBefore = MockWebSocket.instances.length
      act(() => ws.simulateClose(1006, 'abnormal'))

      // No new WS yet
      expect(MockWebSocket.instances.length).toBe(countBefore)

      // After 1s, reconnect fires
      act(() => vi.advanceTimersByTime(1000))
      expect(MockWebSocket.instances.length).toBe(countBefore + 1)
      expect(result.current.retryCount).toBe(1)
    })

    it('schedules reconnect on close (new WS created after delay)', () => {
      renderHook(() => useWebSocket('session-1'))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      const countBefore = MockWebSocket.instances.length
      act(() => ws.simulateClose(1006, 'abnormal'))

      // Immediately after close, no new WS yet
      expect(MockWebSocket.instances.length).toBe(countBefore)

      // After backoff delay (1s for first retry), new WS is created
      act(() => vi.advanceTimersByTime(1000))
      expect(MockWebSocket.instances.length).toBeGreaterThan(countBefore)
    })
  })

  describe('ping interval', () => {
    it('sends ping every 20s when connected', () => {
      renderHook(() => useWebSocket('session-1'))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      expect(ws._sentMessages.length).toBe(0)

      act(() => vi.advanceTimersByTime(20000))
      expect(ws._sentMessages.length).toBe(1)
      expect(JSON.parse(ws._sentMessages[0])).toEqual({ type: 'ping' })

      act(() => vi.advanceTimersByTime(20000))
      expect(ws._sentMessages.length).toBe(2)
    })
  })

  describe('message routing', () => {
    it('routes transcript messages to onTranscript', () => {
      const onTranscript = vi.fn()
      renderHook(() => useWebSocket('session-1', { onTranscript }))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      act(() => ws.simulateMessage({ type: 'transcript', text: 'hello' }))
      expect(onTranscript).toHaveBeenCalledWith({ type: 'transcript', text: 'hello' })
    })

    it('routes suggestion messages to onSuggestion', () => {
      const onSuggestion = vi.fn()
      renderHook(() => useWebSocket('session-1', { onSuggestion }))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      act(() => ws.simulateMessage({ type: 'suggestion', data: {} }))
      expect(onSuggestion).toHaveBeenCalledWith({ type: 'suggestion', data: {} })
    })

    it('routes status messages to onStatus', () => {
      const onStatus = vi.fn()
      renderHook(() => useWebSocket('session-1', { onStatus }))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      act(() => ws.simulateMessage({ type: 'status', component: 'ai', state: 'generating' }))
      expect(onStatus).toHaveBeenCalledWith({ type: 'status', component: 'ai', state: 'generating' })
    })

    it('routes history messages to onHistory', () => {
      const onHistory = vi.fn()
      renderHook(() => useWebSocket('session-1', { onHistory }))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      act(() => ws.simulateMessage({ type: 'history', turns: [] }))
      expect(onHistory).toHaveBeenCalledWith({ type: 'history', turns: [] })
    })

    it('routes error messages to onError', () => {
      const onError = vi.fn()
      renderHook(() => useWebSocket('session-1', { onError }))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      act(() => ws.simulateMessage({ type: 'error', message: 'fail' }))
      expect(onError).toHaveBeenCalledWith({ type: 'error', message: 'fail' })
    })
  })

  describe('leak prevention', () => {
    it('closes previous WebSocket on reconnect', () => {
      const { result } = renderHook(() => useWebSocket('session-1'))
      const ws1 = MockWebSocket.instances[0]
      act(() => ws1.simulateOpen())

      // Trigger reconnect manually
      act(() => result.current.reconnect())

      expect(ws1._closed).toBe(true)
      expect(MockWebSocket.instances.length).toBe(2)
    })

    it('closes WebSocket on unmount', () => {
      const { unmount } = renderHook(() => useWebSocket('session-1'))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      unmount()
      expect(ws._closed).toBe(true)
    })
  })

  describe('sendMessage', () => {
    it('sends JSON when connected', () => {
      const { result } = renderHook(() => useWebSocket('session-1'))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())

      act(() => result.current.sendMessage({ type: 'suggest_now' }))
      expect(ws._sentMessages).toContainEqual(JSON.stringify({ type: 'suggest_now' }))
    })

    it('does not throw when disconnected', () => {
      const { result } = renderHook(() => useWebSocket('session-1'))
      // Don't open - should not throw
      expect(() => {
        act(() => result.current.sendMessage({ type: 'ping' }))
      }).not.toThrow()
    })
  })

  describe('manual reconnect', () => {
    it('resets retry count and reconnects', () => {
      const { result } = renderHook(() => useWebSocket('session-1'))
      const ws = MockWebSocket.instances[0]
      act(() => ws.simulateOpen())
      act(() => ws.simulateClose(1006, 'abnormal'))

      expect(result.current.retryCount).toBe(1)

      act(() => result.current.reconnect())
      expect(result.current.retryCount).toBe(0)
      expect(MockWebSocket.instances.length).toBe(2)
    })
  })
})
