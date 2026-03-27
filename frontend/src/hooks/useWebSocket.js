import { useState, useEffect, useRef, useCallback } from 'react'

const MAX_RETRIES = 5
const PING_INTERVAL_MS = 20_000
const BASE_BACKOFF_MS = 1000

/**
 * useWebSocket — session-based WebSocket connection hook.
 *
 * @param {string|null} sessionId
 * @param {object} callbacks — { onTranscript, onSuggestion, onStatus, onHistory, onError }
 * @returns {{ connectionState, retryCount, reconnect, sendMessage }}
 */
export default function useWebSocket(sessionId, callbacks = {}) {
  const [connectionState, setConnectionState] = useState('disconnected')
  const [retryCount, setRetryCount] = useState(0)

  const wsRef = useRef(null)
  const pingIntervalRef = useRef(null)
  const reconnectTimeoutRef = useRef(null)
  const intentionalCloseRef = useRef(false)
  const callbacksRef = useRef(callbacks)
  const retryCountRef = useRef(0)

  // Keep callbacks ref current without re-triggering effects
  useEffect(() => {
    callbacksRef.current = callbacks
  })

  const clearTimers = useCallback(() => {
    if (pingIntervalRef.current) {
      clearInterval(pingIntervalRef.current)
      pingIntervalRef.current = null
    }
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current)
      reconnectTimeoutRef.current = null
    }
  }, [])

  const closeExisting = useCallback(() => {
    if (wsRef.current) {
      try {
        wsRef.current.onclose = null
        wsRef.current.onerror = null
        wsRef.current.onmessage = null
        wsRef.current.close()
      } catch { /* ignore */ }
      wsRef.current = null
    }
  }, [])

  const connect = useCallback(() => {
    if (!sessionId) return

    closeExisting()
    clearTimers()

    const apiBase = import.meta.env.VITE_API_BASE || ''
    let url
    if (apiBase.startsWith('http://') || apiBase.startsWith('https://')) {
      // Full URL (e.g. Render) — convert http(s) → ws(s)
      const wsBase = apiBase.replace(/^http/, 'ws').replace(/\/$/, '')
      url = `${wsBase}/ws/${sessionId}`
    } else {
      // Relative path or empty — proxy via current host (local Vite dev)
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      url = `${protocol}//${window.location.host}/ws/${sessionId}`
    }

    let ws
    try {
      ws = new WebSocket(url)
    } catch {
      setConnectionState('disconnected')
      return
    }
    wsRef.current = ws

    ws.onopen = () => {
      setConnectionState('connected')
      retryCountRef.current = 0
      setRetryCount(0)

      // Start ping interval
      pingIntervalRef.current = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'ping' }))
        }
      }, PING_INTERVAL_MS)
    }

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data)
        const cb = callbacksRef.current
        switch (data.type) {
          case 'transcript':
            cb.onTranscript?.(data)
            break
          case 'suggestion':
            cb.onSuggestion?.(data)
            break
          case 'status':
            cb.onStatus?.(data)
            break
          case 'history':
            cb.onHistory?.(data)
            break
          case 'error':
            cb.onError?.(data)
            break
          case 'pong':
            break
          default:
            break
        }
      } catch { /* ignore malformed JSON */ }
    }

    ws.onclose = () => {
      clearTimers()
      if (intentionalCloseRef.current) {
        setConnectionState('disconnected')
        return
      }

      const currentRetry = retryCountRef.current
      if (currentRetry < MAX_RETRIES) {
        setConnectionState('reconnecting')
        const delay = BASE_BACKOFF_MS * Math.pow(2, currentRetry)
        retryCountRef.current = currentRetry + 1
        setRetryCount(currentRetry + 1)
        reconnectTimeoutRef.current = setTimeout(() => {
          connect()
        }, delay)
      } else {
        setConnectionState('disconnected')
      }
    }

    ws.onerror = () => {
      // onclose will fire after onerror
    }
  }, [sessionId, closeExisting, clearTimers])

  const reconnect = useCallback(() => {
    intentionalCloseRef.current = false
    retryCountRef.current = 0
    setRetryCount(0)
    connect()
  }, [connect])

  const sendMessage = useCallback((message) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(message))
    } else {
      console.warn('[useWebSocket] Cannot send — not connected')
    }
  }, [])

  // Connect on mount / sessionId change
  useEffect(() => {
    if (!sessionId) return

    intentionalCloseRef.current = false
    connect()

    return () => {
      intentionalCloseRef.current = true
      clearTimers()
      closeExisting()
    }
  }, [sessionId, connect, clearTimers, closeExisting])

  return {
    connectionState,
    retryCount,
    reconnect,
    sendMessage,
  }
}
