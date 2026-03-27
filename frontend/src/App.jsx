import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import zoomSdk from '@zoom/appssdk'
import useWebSocket from './hooks/useWebSocket'
import './App.css'

const API_BASE = import.meta.env.VITE_API_BASE || '/api'
const ZOOM_CAPABILITIES = [
  'getMeetingContext',
  'getMeetingUUID',
  'getUserContext',
  'getSupportedJsApis',
  'onActiveSpeakerChange',
  'startRTMS',
  'stopRTMS',
  'pauseRTMS',
  'resumeRTMS',
  'getRTMSStatus',
  'onRTMSStatusChange',
]

// ─── Zoom Session Hook ───
function useZoomSession() {
  const [sessionId, setSessionId] = useState(null)
  const [myParticipantUUID, setMyParticipantUUID] = useState(null)
  const [myScreenName, setMyScreenName] = useState(null)
  const [zoomDiagnostics, setZoomDiagnostics] = useState({
    runningContext: null,
    clientVersion: null,
    unsupportedApis: [],
    supportedApis: [],
    initError: null,
  })
  const isZoomEnv = useRef(false)

  useEffect(() => {
    async function init() {
      try {
        const configResponse = await zoomSdk.config({
          capabilities: ZOOM_CAPABILITIES,
          version: '0.16',
        })

        const supported = await zoomSdk.getSupportedJsApis().catch(() => ({ supportedApis: [] }))
        const [ctx, meetingUuid] = await Promise.all([
          zoomSdk.getMeetingContext(),
          zoomSdk.getMeetingUUID().catch(() => null),
        ])
        const stableMeetingId = meetingUuid?.parentUUID || meetingUuid?.meetingUUID || ctx.meetingID
        setSessionId(`zoom-${stableMeetingId}`)
        isZoomEnv.current = true

        setZoomDiagnostics({
          runningContext: configResponse.runningContext,
          clientVersion: configResponse.clientVersion,
          unsupportedApis: configResponse.unsupportedApis ?? [],
          supportedApis: supported.supportedApis ?? [],
          initError: null,
        })

        try {
          const me = await zoomSdk.getUserContext()
          setMyParticipantUUID(me.participantUUID ?? null)
          setMyScreenName(me.screenName ?? null)
        } catch {
          setMyParticipantUUID(null)
          setMyScreenName(null)
        }
      } catch (e) {
        const devId = `dev-${Date.now()}`
        setSessionId(devId)
        setZoomDiagnostics({
          runningContext: null,
          clientVersion: null,
          unsupportedApis: [],
          supportedApis: [],
          initError: e instanceof Error ? e.message : 'Zoom SDK unavailable',
        })
        console.info('[アポ同席くん] Dev mode. Session:', devId)
      }
    }
    init()
  }, [])

  return { sessionId, isZoomEnv, myParticipantUUID, myScreenName, zoomDiagnostics }
}

// ─── Session Lifecycle Hook ───
function useSessionLifecycle(sessionId, isZoomEnv) {
  const [sessionReady, setSessionReady] = useState(false)

  useEffect(() => {
    if (!sessionId) return
    let cancelled = false

    async function createSession() {
      try {
        const res = await fetch(`${API_BASE}/session`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ session_id: sessionId }),
        })
        if (res.ok && !cancelled) {
          setSessionReady(true)
        }
      } catch {
        // Retry once after 2s
        await new Promise(r => setTimeout(r, 2000))
        if (cancelled) return
        try {
          const res = await fetch(`${API_BASE}/session`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: sessionId }),
          })
          if (res.ok && !cancelled) setSessionReady(true)
        } catch { /* give up */ }
      }
    }

    createSession()
    return () => { cancelled = true }
  }, [sessionId])

  // End session on unmount (Zoom meeting end)
  useEffect(() => {
    if (!sessionId || !sessionReady) return
    return () => {
      fetch(`${API_BASE}/session/${sessionId}/end`, { method: 'POST' }).catch(() => {})
    }
  }, [sessionId, sessionReady])

  return sessionReady
}

// ─── Type config ───
const TYPE_CONFIG = {
  question: { label: '次に聞く・言う', color: '#2563eb' },
  appeal:   { label: '訴求ポイント',   color: '#059669' },
  warning:  { label: '地雷注意',       color: '#dc2626' },
}

// ─── Sub-components ───
function SuggestionCard({ suggestion }) {
  const cfg = TYPE_CONFIG[suggestion.type] || TYPE_CONFIG.question
  return (
    <div className="suggestion-card" style={{ borderLeftColor: cfg.color }}>
      <div className="suggestion-label" style={{ color: cfg.color }}>{cfg.label}</div>
      <div className="suggestion-content">{suggestion.content}</div>
    </div>
  )
}

function AttributeBadge({ label, value }) {
  if (!value || value === '不明') return null
  return <span className="badge">{label}: {value}</span>
}

function StatusBar({ wsState, rtmsState, retryCount, onReconnect, rtmsGuidance }) {
  const wsIndicator = wsState === 'connected' ? '🟢' : wsState === 'reconnecting' ? '🟡' : '🔴'
  const rtmsIndicator = rtmsState === 'streaming' ? '🟢' : rtmsState === 'disconnected' ? '🔴' : '⚪'

  return (
    <div className="status-bar">
      <div className="status-bar-items">
        <span className="status-item">
          WS: {wsIndicator}{wsState === 'connected' ? '接続中' : wsState === 'reconnecting' ? `再接続中(${retryCount})` : '切断'}
        </span>
        <span className="status-divider">|</span>
        <span className="status-item">
          RTMS: {rtmsIndicator}{rtmsState === 'streaming' ? '配信中' : rtmsState === 'disconnected' ? '未接続' : '待機中'}
        </span>
      </div>
      {wsState === 'disconnected' && (
        <div className="status-bar-error">
          <span>WebSocket接続が切れました</span>
          <button className="reconnect-btn" onClick={onReconnect}>再接続</button>
        </div>
      )}
      {rtmsState === 'disconnected' && rtmsGuidance && (
        <div className="status-bar-guidance">{rtmsGuidance}</div>
      )}
    </div>
  )
}

function TriggerModeSelector({ mode, threshold, intervalMin, onChange }) {
  return (
    <div className="trigger-mode-selector">
      <div className="trigger-mode-buttons">
        <button
          className={`trigger-btn ${mode === 'manual' ? 'active' : ''}`}
          onClick={() => onChange('manual')}
        >手動</button>
        <button
          className={`trigger-btn ${mode === 'count' ? 'active' : ''}`}
          onClick={() => onChange('count', threshold)}
        >発言N件</button>
        <button
          className={`trigger-btn ${mode === 'interval' ? 'active' : ''}`}
          onClick={() => onChange('interval', intervalMin)}
        >時間間隔</button>
      </div>
      {mode === 'count' && (
        <div className="trigger-sub-control">
          <input
            type="range"
            min="1" max="10"
            value={threshold}
            onChange={(e) => onChange('count', Number(e.target.value))}
          />
          <span>{threshold}件</span>
        </div>
      )}
      {mode === 'interval' && (
        <div className="trigger-sub-control">
          {[1, 5, 10].map(m => (
            <button
              key={m}
              className={`interval-radio ${intervalMin === m ? 'active' : ''}`}
              onClick={() => onChange('interval', m)}
            >{m}分</button>
          ))}
        </div>
      )}
    </div>
  )
}

function TranscriptPane({ turns, transcriptRef, showScrollBtn, onScrollToBottom, onScroll }) {
  return (
    <div className="transcript-pane" ref={transcriptRef} onScroll={onScroll}>
      {turns.map((t, i) => (
        <div
          key={`${t.timestamp}-${i}`}
          className={`transcript-item ${t.speaker} ${t.role_source === 'default' ? 'uncertain' : ''}`}
        >
          <span className="transcript-speaker">
            {t.speaker === 'customer' ? 'お客様' : '営業'}
            {t.display_name ? ` (${t.display_name})` : ''}
          </span>
          {t.role_source === 'default' && <span className="uncertain-badge">未確定</span>}
          <span className="transcript-text">{t.text}</span>
        </div>
      ))}
      {showScrollBtn && (
        <button className="scroll-to-bottom-btn" onClick={onScrollToBottom}>
          ↓ 最新へ
        </button>
      )}
    </div>
  )
}

function SuggestionPane({
  result, loading, error, rateLimited, rateLimitRetry,
  triggerMode, triggerThreshold, triggerInterval,
  onTriggerChange, onSuggestNow,
}) {
  return (
    <div className="suggestion-pane">
      <div className="suggestion-pane-header">
        <TriggerModeSelector
          mode={triggerMode}
          threshold={triggerThreshold}
          intervalMin={triggerInterval}
          onChange={onTriggerChange}
        />
        <button
          className="suggest-now-btn"
          onClick={onSuggestNow}
          disabled={loading || rateLimited}
        >
          {loading ? '生成中...' : '今すぐ提案'}
        </button>
      </div>

      {rateLimited && (
        <div className="rate-limit-banner">
          レート制限中（残り{rateLimitRetry}秒）
        </div>
      )}

      {error && (
        <div className="suggestion-error">{error}</div>
      )}

      {loading && (
        <div className="generating-indicator">
          <div className="generating-spinner" />AI提案を生成中...
        </div>
      )}

      {result && !loading && (
        <>
          {result.detected_attributes && (
            <div className="suggestion-profile">
              <div className="badges">
                <AttributeBadge label="年齢層" value={result.detected_attributes.age_group} />
                <AttributeBadge label="性別" value={result.detected_attributes.gender} />
                <AttributeBadge label="職種" value={result.detected_attributes.occupation} />
              </div>
              {result.detected_attributes.mode && (
                <div className="mode-badge">{result.detected_attributes.mode}</div>
              )}
            </div>
          )}
          {result.current_phase && (
            <div className="suggestion-phase">{result.current_phase}</div>
          )}
          {result.signal_detected && (
            <div className="suggestion-signal">{result.signal_detected}</div>
          )}
          {result.suggestions?.map((s, i) => (
            <SuggestionCard key={i} suggestion={s} />
          ))}
        </>
      )}
    </div>
  )
}

function DevInputForm({ sessionId, onAddTranscript }) {
  const [devInput, setDevInput] = useState('')
  const [devSpeaker, setDevSpeaker] = useState('customer')

  function handleSubmit(e) {
    e.preventDefault()
    if (!devInput.trim()) return
    const text = devInput.trim()
    // POST to backend transcript endpoint
    fetch(`${API_BASE}/session/${sessionId}/rtms/transcript`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text,
        speaker: devSpeaker,
        source: 'dev-input',
        role_source: 'env_match',
      }),
    }).catch(() => {})
    setDevInput('')
  }

  return (
    <div className="dev-input-section">
      <div className="section-title">開発用テスト入力</div>
      <form onSubmit={handleSubmit} className="dev-form">
        <div className="dev-speaker-toggle">
          <button
            type="button"
            className={`speaker-btn ${devSpeaker === 'customer' ? 'active' : ''}`}
            onClick={() => setDevSpeaker('customer')}
          >お客様</button>
          <button
            type="button"
            className={`speaker-btn ${devSpeaker === 'salesperson' ? 'active' : ''}`}
            onClick={() => setDevSpeaker('salesperson')}
          >営業</button>
        </div>
        <input
          type="text"
          value={devInput}
          onChange={(e) => setDevInput(e.target.value)}
          placeholder="発言を入力..."
          className="dev-input"
        />
        <button type="submit" className="dev-submit">追加</button>
      </form>
    </div>
  )
}

// ─── Main App ───
const MAX_DOM_TURNS = 200

export default function App() {
  const { sessionId, isZoomEnv, myParticipantUUID, myScreenName, zoomDiagnostics } = useZoomSession()
  const sessionReady = useSessionLifecycle(sessionId, isZoomEnv)
  const rtmsSupported = zoomDiagnostics.supportedApis.includes('startRTMS')

  // Transcript state
  const [turns, setTurns] = useState([])
  const [showScrollBtn, setShowScrollBtn] = useState(false)
  const transcriptRef = useRef(null)
  const autoScrollRef = useRef(true)

  // Suggestion state
  const [result, setResult] = useState(null)
  const [aiLoading, setAiLoading] = useState(false)
  const [aiError, setAiError] = useState(null)
  const [rateLimited, setRateLimited] = useState(false)
  const [rateLimitRetry, setRateLimitRetry] = useState(0)
  const [sessionEnded, setSessionEnded] = useState(false)

  // Trigger mode state
  const [triggerMode, setTriggerMode] = useState('count')
  const [triggerThreshold, setTriggerThreshold] = useState(3)
  const [triggerInterval, setTriggerInterval] = useState(5)

  // RTMS state
  const [rtmsState, setRtmsState] = useState('waiting')
  const [rtmsGuidance, setRtmsGuidance] = useState(null)
  const [rtmsStatus, setRtmsStatus] = useState([])
  const [rtmsBusy, setRtmsBusy] = useState(false)
  const currentRtmsState = rtmsStatus[0]?.status ?? 'stopped'

  // WebSocket callbacks
  const wsCallbacks = useMemo(() => ({
    onTranscript: (data) => {
      setTurns(prev => {
        const next = [...prev, {
          speaker: data.speaker,
          text: data.text,
          display_name: data.display_name || '',
          role_source: data.role_source || 'default',
          timestamp: data.timestamp || Date.now(),
        }]
        return next.length > MAX_DOM_TURNS ? next.slice(-MAX_DOM_TURNS) : next
      })
    },
    onHistory: (data) => {
      if (data.turns) {
        setTurns(data.turns.map(t => ({
          speaker: t.speaker,
          text: t.text,
          display_name: t.display_name || '',
          role_source: t.role_source || 'default',
          timestamp: t.timestamp || 0,
        })).slice(-MAX_DOM_TURNS))
      }
    },
    onSuggestion: (data) => {
      setResult(data.data)
      setAiLoading(false)
      setAiError(null)
    },
    onStatus: (data) => {
      if (data.component === 'ai') {
        if (data.state === 'generating') {
          setAiLoading(true)
          setAiError(null)
        } else if (data.state === 'rate_limited') {
          setRateLimited(true)
          setRateLimitRetry(data.retry_after || 60)
          setAiLoading(false)
        }
      } else if (data.component === 'rtms') {
        setRtmsState(data.state)
        if (data.state === 'disconnected' && data.message) {
          setRtmsGuidance(data.message)
        } else if (data.state === 'streaming') {
          setRtmsGuidance(null)
        }
      } else if (data.component === 'session') {
        if (data.state === 'ended') {
          setSessionEnded(true)
        }
      }
    },
    onError: (data) => {
      setAiError(data.message || 'エラーが発生しました')
      setAiLoading(false)
    },
  }), [])

  const { connectionState, retryCount, reconnect, sendMessage } = useWebSocket(
    sessionReady ? sessionId : null,
    wsCallbacks,
  )

  // Rate limit countdown
  useEffect(() => {
    if (!rateLimited) return
    if (rateLimitRetry <= 0) {
      setRateLimited(false)
      return
    }
    const t = setTimeout(() => setRateLimitRetry(r => r - 1), 1000)
    return () => clearTimeout(t)
  }, [rateLimited, rateLimitRetry])

  // Auto-scroll transcript
  useEffect(() => {
    if (autoScrollRef.current && transcriptRef.current) {
      transcriptRef.current.scrollTop = transcriptRef.current.scrollHeight
    }
  }, [turns])

  const handleTranscriptScroll = useCallback(() => {
    const el = transcriptRef.current
    if (!el) return
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80
    autoScrollRef.current = nearBottom
    setShowScrollBtn(!nearBottom && turns.length > 5)
  }, [turns.length])

  const scrollToBottom = useCallback(() => {
    if (transcriptRef.current) {
      transcriptRef.current.scrollTop = transcriptRef.current.scrollHeight
      autoScrollRef.current = true
      setShowScrollBtn(false)
    }
  }, [])

  // Trigger mode change → send to backend
  const handleTriggerChange = useCallback((mode, value) => {
    if (mode === 'count') {
      setTriggerMode('count')
      if (value != null) setTriggerThreshold(value)
      sendMessage({ type: 'set_trigger_mode', mode: 'count', value: value ?? triggerThreshold })
    } else if (mode === 'interval') {
      setTriggerMode('interval')
      if (value != null) setTriggerInterval(value)
      sendMessage({ type: 'set_trigger_mode', mode: 'interval', value: value ?? triggerInterval })
    } else {
      setTriggerMode('manual')
      sendMessage({ type: 'set_trigger_mode', mode: 'manual' })
    }
  }, [sendMessage, triggerThreshold, triggerInterval])

  const handleSuggestNow = useCallback(() => {
    sendMessage({ type: 'suggest_now' })
  }, [sendMessage])

  // Register self as salesperson participant
  useEffect(() => {
    if (!sessionId || !sessionReady || !isZoomEnv.current || !myParticipantUUID) return
    fetch(`${API_BASE}/session/${sessionId}/participants`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        participant_uuid: myParticipantUUID,
        role: 'salesperson',
        display_name: myScreenName || '営業',
      }),
    }).catch(() => {})
  }, [sessionId, sessionReady, myParticipantUUID, myScreenName, isZoomEnv])

  // RTMS SDK controls
  const syncRtmsStatus = useCallback(async () => {
    if (!isZoomEnv.current || !rtmsSupported) return
    try {
      const response = await zoomSdk.getRTMSStatus()
      setRtmsStatus(response.rtmsStatus ?? [])
    } catch { /* ignore */ }
  }, [rtmsSupported, isZoomEnv])

  useEffect(() => {
    if (!sessionId || !isZoomEnv.current || !rtmsSupported) return
    syncRtmsStatus()
    function handleRtmsStatusChange(event) {
      setRtmsStatus(prev => {
        const next = prev.filter(item => item.rtmsSessionId !== event.rtmsSessionId)
        return [{ rtmsSessionId: event.rtmsSessionId, displayName: event.displayName, status: event.status, timestamp: event.timestamp }, ...next]
      })
    }
    zoomSdk.addEventListener('onRTMSStatusChange', handleRtmsStatusChange)
    return () => { zoomSdk.removeEventListener('onRTMSStatusChange', handleRtmsStatusChange) }
  }, [sessionId, rtmsSupported, syncRtmsStatus, isZoomEnv])

  async function handleRtmsAction(action) {
    if (!rtmsSupported || rtmsBusy) return
    const actionMap = { start: () => zoomSdk.startRTMS(), pause: () => zoomSdk.pauseRTMS(), resume: () => zoomSdk.resumeRTMS(), stop: () => zoomSdk.stopRTMS() }
    const runner = actionMap[action]
    if (!runner) return
    setRtmsBusy(true)
    try {
      await runner()
      await syncRtmsStatus()
    } catch { /* ignore */ }
    finally { setRtmsBusy(false) }
  }

  // Warmup backend
  useEffect(() => { fetch(`${API_BASE}/health`).catch(() => {}) }, [])

  if (!sessionId) {
    return <div className="loading-screen">初期化中...</div>
  }

  if (sessionEnded) {
    return (
      <div className="ended-screen">
        <h2>セッション終了</h2>
        <p>この商談セッションは終了しました。</p>
      </div>
    )
  }

  return (
    <div className="app two-pane">
      <header className="app-header">
        <h1>アポ同席くん</h1>
      </header>

      <StatusBar
        wsState={connectionState}
        rtmsState={rtmsState}
        retryCount={retryCount}
        onReconnect={reconnect}
        rtmsGuidance={rtmsGuidance}
      />

      {/* RTMS Controls (Zoom only) */}
      {isZoomEnv.current && (
        <div className="rtms-controls">
          <div className="rtms-controls-row">
            <button className={`rtms-btn ${currentRtmsState === 'started' ? 'active' : ''}`} onClick={() => handleRtmsAction('start')} disabled={!rtmsSupported || rtmsBusy || currentRtmsState === 'started'}>RTMS開始</button>
            <button className={`rtms-btn ${currentRtmsState === 'paused' ? 'active' : ''}`} onClick={() => handleRtmsAction('pause')} disabled={!rtmsSupported || rtmsBusy || currentRtmsState !== 'started'}>一時停止</button>
            <button className="rtms-btn" onClick={() => handleRtmsAction('resume')} disabled={!rtmsSupported || rtmsBusy || currentRtmsState !== 'paused'}>再開</button>
            <button className="rtms-btn" onClick={() => handleRtmsAction('stop')} disabled={!rtmsSupported || rtmsBusy || currentRtmsState === 'stopped'}>停止</button>
          </div>
        </div>
      )}

      {/* Upper pane: Transcript */}
      <TranscriptPane
        turns={turns}
        transcriptRef={transcriptRef}
        showScrollBtn={showScrollBtn}
        onScrollToBottom={scrollToBottom}
        onScroll={handleTranscriptScroll}
      />

      {/* Lower pane: AI Suggestion */}
      <SuggestionPane
        result={result}
        loading={aiLoading}
        error={aiError}
        rateLimited={rateLimited}
        rateLimitRetry={rateLimitRetry}
        triggerMode={triggerMode}
        triggerThreshold={triggerThreshold}
        triggerInterval={triggerInterval}
        onTriggerChange={handleTriggerChange}
        onSuggestNow={handleSuggestNow}
      />

      {/* Dev mode input */}
      {!isZoomEnv.current && sessionReady && (
        <DevInputForm sessionId={sessionId} />
      )}
    </div>
  )
}
