import 'dotenv/config'
import express from 'express'
import rtms from '@zoom/rtms'

const PORT = Number(process.env.PORT || 8081)
const HOST = process.env.HOST || '127.0.0.1'
const RTMS_WEBHOOK_PATH = process.env.RTMS_WEBHOOK_PATH || '/zoom/webhook/rtms'
const BACKEND_BASE_URL = (process.env.BACKEND_BASE_URL || 'http://localhost:8000').replace(/\/$/, '')
const BACKEND_TIMEOUT_MS = Number(process.env.BACKEND_TIMEOUT_MS || 8000)
const RTMS_INGEST_TOKEN = process.env.RTMS_INGEST_TOKEN || ''
const FORWARD_PARTIALS = String(process.env.RTMS_FORWARD_PARTIALS || 'false').toLowerCase() === 'true'

const salespersonNames = parseNameList(process.env.RTMS_SALESPERSON_NAMES)
const customerNames = parseNameList(process.env.RTMS_CUSTOMER_NAMES)
const clients = new Map()
const recentTranscriptKeys = new Map()

// Participant cache: key = "sessionId:participantUUID", value = { role, display_name, fetchedAt }
const participantCache = new Map()
const PARTICIPANT_CACHE_TTL_MS = 60_000

const app = express()
app.disable('x-powered-by')
app.use(express.json({ limit: '1mb' }))

app.get('/health', (_req, res) => {
  res.json({
    status: 'ok',
    active_streams: clients.size,
    backend_base_url: BACKEND_BASE_URL,
    webhook_path: RTMS_WEBHOOK_PATH,
  })
})

const webhookHandler = rtms.createWebhookHandler(async (eventEnvelope) => {
  const eventName = eventEnvelope?.event
  if (!isRtmsStartedEvent(eventName)) {
    console.info('[rtms-relay] ignoring webhook event', eventName)
    return
  }

  const stream = eventEnvelope?.payload || {}
  const streamId = stream.rtms_stream_id
  if (!streamId) {
    console.warn('[rtms-relay] webhook payload missing rtms_stream_id')
    return
  }

  if (clients.has(streamId)) {
    console.info('[rtms-relay] replacing existing client for stream', streamId)
    safeLeave(clients.get(streamId))
    clients.delete(streamId)
  }

  const client = new rtms.Client()
  clients.set(streamId, client)

  client.onJoinConfirm((reason) => {
    console.info('[rtms-relay] joined stream', { streamId, reason })
  })

  client.onLeave((reason) => {
    console.info('[rtms-relay] left stream', { streamId, reason })
    clients.delete(streamId)
  })

  client.onTranscriptData(async (data, size, timestamp, metadata = {}) => {
    try {
      const text = decodeTranscript(data, size)
      if (!text) return

      const isPartial = Boolean(metadata.isPartial || metadata.partial)
      if (isPartial && !FORWARD_PARTIALS) return

      const sessionId = toSessionId(stream.meeting_uuid)
      const displayName = metadata.userName || metadata.displayName || 'Unknown'
      const dedupeKey = `${sessionId}:${displayName}:${timestamp}:${text}`
      if (isDuplicate(dedupeKey)) return

      const participantUUID = metadata.participantUUID || metadata.userUUID || metadata.userId || null
      const { speaker, roleSource } = await resolveSpeakerWithSource(
        sessionId,
        participantUUID,
        displayName,
        metadata,
      )

      await postTranscript({
        sessionId,
        text,
        displayName,
        speaker,
        participantUUID,
        timestamp,
        isFinal: !isPartial,
        roleSource,
      })

      console.info('[rtms-relay] forwarded transcript', {
        sessionId,
        displayName,
        speaker,
        roleSource,
        timestamp,
        text,
      })
    } catch (error) {
      console.error('[rtms-relay] transcript forward failed', error)
    }
  })

  console.info('[rtms-relay] joining stream', {
    meeting_uuid: stream.meeting_uuid,
    rtms_stream_id: stream.rtms_stream_id,
    server_urls: stream.server_urls,
  })

  client.join(stream)
})

app.post(RTMS_WEBHOOK_PATH, webhookHandler)

const server = app.listen(PORT, HOST, () => {
  console.info(`[rtms-relay] listening on http://${HOST}:${PORT}${RTMS_WEBHOOK_PATH}`)
})

function parseNameList(value) {
  return new Set(
    String(value || '')
      .split(',')
      .map((item) => item.trim().toLowerCase())
      .filter(Boolean),
  )
}

function isRtmsStartedEvent(eventName) {
  return eventName === 'meeting.rtms_started' || eventName === 'meeting.rtms.started'
}

function decodeTranscript(data, size) {
  if (!data) return ''
  if (Buffer.isBuffer(data)) {
    return data.subarray(0, size || data.length).toString('utf8').trim()
  }
  if (typeof data === 'string') {
    return data.trim()
  }
  return Buffer.from(data).toString('utf8').trim()
}

function toSessionId(meetingUuid) {
  return `zoom-${meetingUuid}`
}

function normalizeName(name) {
  return String(name || '').trim().toLowerCase()
}

/**
 * Resolve speaker with priority-based lookup and role_source tracking.
 * Priority: 1) Backend participant registration → 2) Env name matching →
 *           3) RTMS metadata → 4) Default "customer"
 */
async function resolveSpeakerWithSource(sessionId, participantUUID, displayName, metadata) {
  // 1. Backend participant registration (cached)
  if (participantUUID) {
    const registered = await fetchParticipant(sessionId, participantUUID)
    if (registered) {
      return { speaker: registered.role, roleSource: 'registered' }
    }
  }

  // 2. Environment variable name matching
  const normalizedName = normalizeName(displayName)
  if (salespersonNames.has(normalizedName)) {
    return { speaker: 'salesperson', roleSource: 'env_match' }
  }
  if (customerNames.has(normalizedName)) {
    return { speaker: 'customer', roleSource: 'env_match' }
  }

  // 3. RTMS metadata (host/role hints)
  const normalizedRole = normalizeName(metadata.role)
  if (normalizedRole.includes('host') || normalizedRole.includes('sales')) {
    return { speaker: 'salesperson', roleSource: 'rtms_metadata' }
  }

  // 4. Default
  return { speaker: 'customer', roleSource: 'default' }
}

/**
 * Fetch participant from backend with per-session 60s TTL cache.
 */
async function fetchParticipant(sessionId, participantUUID) {
  const cacheKey = `${sessionId}:${participantUUID}`
  const cached = participantCache.get(cacheKey)
  if (cached && (Date.now() - cached.fetchedAt) < PARTICIPANT_CACHE_TTL_MS) {
    return cached.data
  }

  try {
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 3000)
    const response = await fetch(
      `${BACKEND_BASE_URL}/session/${sessionId}/participants/${participantUUID}`,
      {
        headers: RTMS_INGEST_TOKEN ? { Authorization: `Bearer ${RTMS_INGEST_TOKEN}` } : {},
        signal: controller.signal,
      },
    )
    clearTimeout(timeout)

    if (response.ok) {
      const data = await response.json()
      participantCache.set(cacheKey, { data, fetchedAt: Date.now() })
      return data
    }

    // 404 = not registered, cache null to avoid repeated lookups
    if (response.status === 404) {
      participantCache.set(cacheKey, { data: null, fetchedAt: Date.now() })
      return null
    }
  } catch (error) {
    console.warn('[rtms-relay] participant lookup failed', { sessionId, participantUUID, error: error.message })
  }

  return null
}

function isDuplicate(key) {
  const now = Date.now()
  const existing = recentTranscriptKeys.get(key)
  recentTranscriptKeys.set(key, now)

  for (const [entryKey, seenAt] of recentTranscriptKeys.entries()) {
    if (now - seenAt > 30_000) {
      recentTranscriptKeys.delete(entryKey)
    }
  }

  return existing && now - existing < 2_000
}

async function postTranscript({
  sessionId,
  text,
  displayName,
  speaker,
  participantUUID,
  timestamp,
  isFinal,
  roleSource,
}) {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), BACKEND_TIMEOUT_MS)

  try {
    const response = await fetch(`${BACKEND_BASE_URL}/session/${sessionId}/rtms/transcript`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(RTMS_INGEST_TOKEN ? { Authorization: `Bearer ${RTMS_INGEST_TOKEN}` } : {}),
      },
      body: JSON.stringify({
        text,
        participant_uuid: participantUUID ? String(participantUUID) : null,
        display_name: displayName,
        speaker,
        is_final: isFinal,
        source: 'rtms-relay',
        timestamp,
        role_source: roleSource,
      }),
      signal: controller.signal,
    })

    if (!response.ok) {
      const message = await response.text()
      throw new Error(`backend responded ${response.status}: ${message}`)
    }
  } finally {
    clearTimeout(timeout)
  }
}

function safeLeave(client) {
  try {
    client?.leave?.()
  } catch (error) {
    console.warn('[rtms-relay] leave failed', error)
  }
}

function shutdown() {
  console.info('[rtms-relay] shutting down...')
  for (const client of clients.values()) {
    safeLeave(client)
  }
  clients.clear()
  server.close(() => process.exit(0))
}

process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)
