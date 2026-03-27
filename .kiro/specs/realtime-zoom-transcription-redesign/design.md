# Design Document

## Overview

**Purpose**: 本機能は、RTMS Relayからバックエンドに届く文字起こしデータをWebSocket経由でフロントエンドにリアルタイム配信し、顧客発言の蓄積に応じてAI提案を自動生成・プッシュ配信する仕組みを提供する。

**Users**: Zoom商談中の営業担当者が、会話ログのリアルタイム表示とAI提案の自動受信により、手動操作なしで商談支援を受けられるようになる。

**Impact**: 現行のHTTPポーリング＋手動トリガー方式から、WebSocketプッシュ＋自動トリガー方式へ移行。RTMS Relay→バックエンド間のHTTP通信は維持し、バックエンド→フロントエンド間のみWebSocketを追加する。

### Goals
- RTMS Relayからの文字起こしを3秒以内にフロントエンドに配信する
- 顧客発言N件蓄積で自動的にAI提案を生成・配信する
- WebSocket切断時の自動再接続と会話履歴復元を実現する
- Zoom Appsサイドパネルに最適化した2ペインUIを提供する

### Non-Goals
- RTMS Relay→バックエンド間のWebSocket化（引き続きHTTP POST）
- マルチインスタンス/水平スケール対応（単一Renderインスタンス前提）
- セッションデータの永続化（インメモリのみ、再起動時消失許容）
- モバイルZoomアプリ対応

## Architecture

### Existing Architecture Analysis

現行アーキテクチャの3コンポーネント構成（RTMS Relay → Backend → Frontend）は維持する。

- **RTMS Relay** (Node.js/Express): Zoom RTMS webhook受信 → 文字起こしデコード → 重複排除 → HTTP POSTでバックエンドに転送。**変更なし**
- **Backend** (Python/FastAPI): HTTP APIでセッション管理・文字起こし受信・AI提案生成。**WebSocketエンドポイント追加、ConnectionManager追加、自動トリガー追加**
- **Frontend** (React/Vite): Zoom Apps SDK統合。**WebSocketクライアント追加、2ペインUI再設計、ポーリング廃止**

### Architecture Pattern & Boundary Map

```mermaid
graph TB
    subgraph Zoom
        ZoomRTMS[Zoom RTMS]
    end

    subgraph RTMSRelay[RTMS Relay - Node.js]
        Webhook[Webhook Handler]
        Dedup[Deduplication]
        SpeakerResolver[Speaker Resolver]
    end

    subgraph Backend[Backend - FastAPI]
        HTTPAPI[HTTP API Endpoints]
        WSEndpoint[WebSocket Endpoint]
        ConnMgr[ConnectionManager]
        SessionMgr[SessionManager]
        AutoTrigger[AutoSuggestionTrigger]
        ClaudeClient[Claude API Client]
    end

    subgraph Frontend[Frontend - React]
        WSClient[WebSocket Client]
        TranscriptPane[Transcript Pane]
        SuggestionPane[Suggestion Pane]
        StatusBar[Status Bar]
    end

    ZoomRTMS -->|RTMS Stream| Webhook
    Webhook --> Dedup
    Dedup --> SpeakerResolver
    SpeakerResolver -->|HTTP POST| HTTPAPI

    HTTPAPI -->|add turn| SessionMgr
    HTTPAPI -->|notify| ConnMgr
    ConnMgr -->|broadcast| WSEndpoint
    WSEndpoint <-->|WebSocket| WSClient

    SessionMgr -->|turn count| AutoTrigger
    AutoTrigger -->|generate| ClaudeClient
    ClaudeClient -->|suggestion| ConnMgr

    WSClient --> TranscriptPane
    WSClient --> SuggestionPane
    WSClient --> StatusBar
```

**Architecture Integration**:
- Selected pattern: ConnectionManager + Roomパターン（session_idをroomキー）。FastAPI公式パターンに準拠
- Domain boundaries: RTMS Relay（変更なし）、Backend（WS配信層追加）、Frontend（WS受信＋UI再設計）
- Existing patterns preserved: HTTP API全エンドポイント維持、SessionManager拡張、RTMS Relay無変更
- New components rationale: ConnectionManager（WS接続管理・ブロードキャスト）、AutoSuggestionTrigger（自動提案制御）、WSClient（フロントエンドWS管理）

### Technology Stack

| Layer | Choice / Version | Role in Feature | Notes |
|-------|------------------|-----------------|-------|
| Frontend | React 19 + Vite 8 | WebSocketクライアント、2ペインUI | 既存スタック維持 |
| Backend | FastAPI + Uvicorn | WebSocketエンドポイント、ConnectionManager | Starlette WebSocket使用 |
| AI | Anthropic SDK + claude-sonnet-4-6 | AI提案生成 | 既存維持、max_tokens=1024 |
| Messaging | WebSocket (native) | バックエンド→フロントエンド双方向通信 | ブラウザ標準API使用 |
| Infrastructure | Render (単一インスタンス) | ホスティング | wss必須、20秒ping必要 |

## System Flows

### Flow 1: 文字起こしリアルタイム配信

```mermaid
sequenceDiagram
    participant RTMS as RTMS Relay
    participant API as HTTP API
    participant SM as SessionManager
    participant CM as ConnectionManager
    participant AT as AutoTrigger
    participant WS as Frontend WS

    RTMS->>API: POST /session/{id}/rtms/transcript
    API->>SM: add_turn(speaker, text)
    SM-->>API: turn added
    API->>CM: broadcast_transcript(session_id, turn)
    CM->>WS: {"type":"transcript", "speaker":..., "text":...}
    API->>AT: notify_turn(session_id, speaker)
    AT-->>AT: increment customer count if speaker=customer
```

- HTTP POST受信からWS配信までは同期処理（3秒SLO内に収まる）
- AutoTriggerへの通知は非同期（配信遅延に影響しない）

### Flow 2: 自動AI提案生成・配信

```mermaid
sequenceDiagram
    participant AT as AutoTrigger
    participant CM as ConnectionManager
    participant WS as Frontend WS
    participant Claude as Claude API

    AT->>AT: customer_count >= threshold
    AT->>CM: broadcast_status(session_id, "ai", "generating")
    CM->>WS: {"type":"status", "component":"ai", "state":"generating"}
    AT->>Claude: get_suggestion(conversation)
    Claude-->>AT: suggestion response
    AT->>CM: broadcast_suggestion(session_id, suggestion)
    CM->>WS: {"type":"suggestion", ...}
    AT->>AT: reset customer_count
```

### Flow 3: セッション作成とWebSocket接続確立

```mermaid
sequenceDiagram
    participant FE as Frontend
    participant API as HTTP API
    participant SM as SessionManager
    participant WS as WS Endpoint
    participant CM as ConnectionManager

    Note over FE: Zoomミーティング参加検出
    FE->>API: POST /session (body: {"session_id": "zoom-{meeting_uuid}"})
    API->>SM: create_session(session_id)
    SM-->>API: session created (or existing)
    API-->>FE: 200 OK / 201 Created

    FE->>WS: HTTP Upgrade /ws/{session_id}
    WS->>SM: session_exists(session_id)
    alt session not found
        WS-->>FE: HTTP 404 (WebSocketアップグレード拒否)
    else connection limit exceeded
        WS-->>FE: HTTP 503 (WebSocketアップグレード拒否、同時接続数超過)
    else session exists
        WS->>CM: add_connection(session_id, ws)
        WS->>SM: get_recent_turns(WS_HISTORY_LIMIT)
        Note over WS,SM: WS_HISTORY_LIMIT: 環境変数(デフォルト50, Req 2.5)
        SM-->>WS: turns list
        WS->>FE: {"type":"history", "turns":[...]}
        par Client Ping (Req 3.6)
            loop every 20s
                FE->>WS: {"type":"ping"}
            end
        and Server Ping (Req 1.5)
            loop every 30s
                WS->>FE: WebSocket ping frame
            end
            Note over WS: 60秒間pong応答なしで接続close
        end
    end
```

### Flow 3b: セッション終了

```mermaid
sequenceDiagram
    participant FE as Frontend
    participant API as HTTP API
    participant SM as SessionManager
    participant CM as ConnectionManager

    Note over FE: Zoomミーティング終了検出
    FE->>API: POST /session/{session_id}/end
    API->>SM: end_session(session_id)
    SM-->>SM: set ended_at = now()
    API->>CM: broadcast_status(session_id, "session", "ended")
    CM->>FE: {"type":"status", "component":"session", "state":"ended"}
    FE->>FE: WebSocket接続をclose

    Note over SM: ended_at + SESSION_TTL_MINUTES 経過後に自動削除
```

### Flow 4: 再接続とトリガーモード変更

```mermaid
stateDiagram-v2
    [*] --> Connected: WS open
    Connected --> Reconnecting: connection lost
    Reconnecting --> Connected: reconnect success + history
    Reconnecting --> Reconnecting: retry with backoff
    Reconnecting --> Disconnected: max retries exceeded
    Disconnected --> Connected: manual reconnect
    Connected --> [*]: session end
```

## Requirements Traceability

| Requirement | Summary | Components | Interfaces | Flows |
|-------------|---------|------------|------------|-------|
| 1.1 | WSエンドポイント提供 | WSEndpoint | WebSocket API | Flow 3 |
| 1.2 | JSONメッセージ共通フィールド | WSEndpoint, WSClient | WebSocket Messages | All |
| 1.3 | サーバー→クライアントメッセージタイプ | ConnectionManager | broadcast methods | Flow 1,2,3 |
| 1.4 | クライアント→サーバーメッセージタイプ | WSEndpoint, WSClient | suggest_now, ping | Flow 2 |
| 1.5 | サーバーpingフレーム（30秒間隔）＋60秒タイムアウト | WSEndpoint | server ping task | Flow 3 |
| 1.6 | セッション単位ブロードキャスト | ConnectionManager | broadcast_to_session | Flow 1,2 |
| 2.1 | RTMS→WS配信 | HTTP API, ConnectionManager | broadcast_transcript | Flow 1 |
| 2.2 | フロントエンド表示 | TranscriptPane | WSClient callback | Flow 1 |
| 2.3 | 3秒SLO | HTTP API, ConnectionManager | - | Flow 1 |
| 2.4 | 自動反映 | TranscriptPane, WSClient | onmessage handler | Flow 1 |
| 2.5 | 接続時履歴送信 | WSEndpoint, SessionManager | get_recent_turns | Flow 3 |
| 3.1 | WS接続確立 | WSClient | connect() | Flow 3 |
| 3.2 | 自動再接続（指数バックオフ） | WSClient | reconnect() | Flow 4 |
| 3.3 | 接続状態表示 | StatusBar | connectionState | Flow 4 |
| 3.4 | 再接続時履歴補完 | WSEndpoint | history on connect | Flow 3 |
| 3.5 | 再接続失敗時UI | StatusBar, WSClient | error display | Flow 4 |
| 3.6 | クライアントping | WSClient | 20秒間隔 | Flow 3 |
| 4.1 | 話者役割判定（優先順位付き） | RTMS Relay, SessionManager | participant lookup → env fallback → RTMS metadata → default | Flow 1 |
| 4.2 | 参加者登録API（Source of Truth） | HTTP API, SessionManager | POST /session/{id}/participants | Flow 3 |
| 4.3 | 未確定ラベル | TranscriptPane | role display | Flow 1 |
| 4.4 | 色分け表示 | TranscriptPane | CSS styling | - |
| 4.5 | 環境変数マッチング | RTMS Relay (既存) | - | - |
| 4.6 | 複数営業識別 | TranscriptPane | speaker display | Flow 1 |
| 4.7 | UUID基盤マッピング（表示名変更耐性） | SessionManager | participant_uuid key | Flow 1 |
| 5.1 | 顧客発言N件トリガー | AutoSuggestionTrigger | check_and_trigger | Flow 2 |
| 5.2 | WS経由提案配信 | ConnectionManager | broadcast_suggestion | Flow 2 |
| 5.3 | 提案内容構造 | ClaudeClient (既存) | SuggestionResponse | - |
| 5.4 | 提案UI反映 | SuggestionPane | onSuggestion | Flow 2 |
| 5.5 | 生成中ステータス | ConnectionManager, StatusBar | status message | Flow 2 |
| 5.6 | トリガーモード切替 | TriggerModeSelector, AutoTrigger | set_trigger_mode | - |
| 5.7 | タイムアウト30秒 | AutoSuggestionTrigger | asyncio.timeout | Flow 2 |
| 5.8 | レート制限対応 | AutoSuggestionTrigger | rate_limit_until | Flow 2 |
| 6.1 | セッション自動作成 | Frontend, HTTP API, SessionManager | POST /session | Flow 3 |
| 6.2 | セッション初期化 | SessionManager (既存) | - | - |
| 6.3 | RTMS→セッションID解決 | RTMS Relay (既存) | - | - |
| 6.4 | セッション終了通知 | Frontend, HTTP API, SessionManager | POST /session/{id}/end | Flow 3b |
| 6.5 | インメモリ保持 | SessionManager (既存) | - | - |
| 6.6 | TTL自動削除（ended_at基準） | SessionManager | cleanup_expired | Flow 3b |
| 7.1-7.5 | 重複排除・品質管理 | RTMS Relay (既存) | - | - |
| 8.1 | 2ペインレイアウト | TranscriptPane, SuggestionPane | CSS layout | - |
| 8.2 | 自動スクロール | TranscriptPane | scroll behavior | - |
| 8.3 | RTMS制御ボタン | RTMSControls (既存) | - | - |
| 8.4 | ステータスバー | StatusBar | WS + RTMS state | Flow 4 |
| 8.5 | 開発モード | DevInputForm (既存) | - | - |
| 8.6 | 340pxサイドパネル最適化 | CSS layout | responsive | - |
| 8.7 | 200件表示制限 | TranscriptPane | DOM virtualization | - |
| 8.8 | トリガーモードUI | TriggerModeSelector | dropdown | - |
| 9.1 | session_id検証（HTTP 404拒否） | WSEndpoint | HTTP upgrade rejection | Flow 3 |
| 9.2 | Bearerトークン認証 | HTTP API (既存) | - | - |
| 9.3 | 個人情報除外 | ConnectionManager | message filtering | - |
| 9.4 | HTTPS/WSS | Render config | - | - |
| 9.5 | OWASPヘッダー | HTTP middleware (既存) | - | - |
| 9.6 | 同時接続数制限 | ConnectionManager | max 10 per session | Flow 3 |
| 10.1 | RTMS障害継続 | RTMS Relay (既存) | - | - |
| 10.2 | Claude API障害通知 | AutoSuggestionTrigger | error message | Flow 2 |
| 10.3 | RTMS未接続検知・ガイダンス | Backend(RTMSStatusMonitor), StatusBar | status message + guidance | Flow 1 |
| 10.4 | ヘルスチェック拡張 | HTTP API | /health response | - |
| 10.5 | 全WS切断時セッション保持 | SessionManager, ConnectionManager | - | - |

## Components and Interfaces

| Component | Domain/Layer | Intent | Req Coverage | Key Dependencies | Contracts |
|-----------|-------------|--------|--------------|-----------------|-----------|
| ConnectionManager | Backend/Messaging | WS接続管理・ブロードキャスト | 1.1-1.6, 2.1, 9.6 | SessionManager (P0) | Service, State |
| WSEndpoint | Backend/API | WebSocketハンドラ | 1.1-1.5, 2.5, 3.4, 9.1 | ConnectionManager (P0), SessionManager (P0) | API |
| AutoSuggestionTrigger | Backend/Logic | 自動提案トリガー制御 | 5.1, 5.5-5.8, 10.2 | ConnectionManager (P0), ClaudeClient (P0), SessionManager (P1) | Service, State |
| SessionManager拡張 | Backend/Data | TTL・カウンタ追加 | 6.6, 5.1 | - | Service |
| HealthCheck拡張 | Backend/API | WS接続数追加 | 10.4 | ConnectionManager (P1) | API |
| WSClient | Frontend/Infra | WebSocket接続管理 | 3.1-3.6 | - | State |
| TranscriptPane | Frontend/UI | 会話ログ表示 | 2.2, 2.4, 4.3-4.4, 4.6, 8.1-8.2, 8.7 | WSClient (P0) | State |
| SuggestionPane | Frontend/UI | AI提案表示 | 5.4, 8.1 | WSClient (P0) | State |
| StatusBar | Frontend/UI | 接続・RTMS状態表示 | 3.3, 3.5, 8.4, 10.3 | WSClient (P0) | State |
| TriggerModeSelector | Frontend/UI | トリガーモード切替 | 5.6, 8.8 | WSClient (P0) | State |

### Backend / Messaging Layer

#### ConnectionManager

| Field | Detail |
|-------|--------|
| Intent | session_id単位のWebSocket接続管理とメッセージブロードキャスト |
| Requirements | 1.1, 1.3, 1.6, 2.1, 5.2, 5.5, 9.3, 9.6 |

**Responsibilities & Constraints**
- session_idをキーとしたWebSocket接続のグルーピング管理
- 同一sessionの全クライアントへのメッセージブロードキャスト
- 同時接続数制限（session当たり最大10）の強制
- 送信メッセージからの個人情報除外

**Dependencies**
- Inbound: WSEndpoint — 接続追加/削除 (P0)
- Inbound: HTTP API — transcriptブロードキャスト通知 (P0)
- Inbound: AutoSuggestionTrigger — suggestion/statusブロードキャスト (P0)
- Outbound: WebSocket clients — メッセージ送信 (P0)

**Contracts**: Service [x] / State [x]

##### Service Interface
```python
class ConnectionManager:
    async def connect(self, session_id: str, websocket: WebSocket) -> bool:
        """接続を追加。同時接続数超過時はFalseを返す"""
        ...

    def disconnect(self, session_id: str, websocket: WebSocket) -> None:
        """接続を削除"""
        ...

    async def broadcast_to_session(self, session_id: str, message: dict) -> None:
        """session_idの全クライアントにJSONメッセージを送信。
        送信失敗クライアントは自動的にdisconnect処理"""
        ...

    def get_connection_count(self, session_id: str | None = None) -> int:
        """接続数を返す。session_id指定時はそのセッションのみ"""
        ...
```

##### State Management
- `_connections: dict[str, set[WebSocket]]` — session_id → WebSocket集合
- 接続追加時にset上限チェック（max 10）
- ブロードキャスト時は`list()`コピーでイテレーション（concurrent mutation防止）
- 送信失敗時は`try/except`で個別処理、失敗クライアントをdiscard

**Implementation Notes**
- Integration: FastAPIのapp起動時にシングルトンとして生成し、DI経由で各エンドポイントに注入
- Validation: メッセージに`type`と`timestamp`(ISO 8601)フィールドが含まれることを送信前に保証
- Risks: 大量同時ブロードキャスト時のI/O待ち。`asyncio.gather`で並列送信を検討

#### WSEndpoint

| Field | Detail |
|-------|--------|
| Intent | WebSocket接続のライフサイクル管理（accept/receive/close） |
| Requirements | 1.1, 1.2, 1.4, 1.5, 2.5, 3.4, 9.1 |

**Responsibilities & Constraints**
- `/ws/{session_id}`パスでWebSocket接続を受け付け
- 接続時のsession_id存在検証（HTTP 404でアップグレード拒否、Req 9.1準拠）
- dual-taskパターンでreceive/send並行処理
- クライアントからの`suggest_now`/`ping`メッセージ処理
- 接続時の会話履歴(`history`メッセージ)送信
- サーバー側keepalive: 30秒ごとにWebSocket pingフレーム送信、60秒間pong応答なしで接続close（Req 1.5準拠）

**Dependencies**
- Outbound: ConnectionManager — 接続管理 (P0)
- Outbound: SessionManager — セッション検証・履歴取得 (P0)
- Outbound: AutoSuggestionTrigger — suggest_nowリクエスト転送 (P1)

**Contracts**: API [x]

##### API Contract

| Protocol | Endpoint | Auth | Connection |
|----------|----------|------|------------|
| WebSocket | `/ws/{session_id}` | session_id存在検証 | 永続接続 |

**接続拒否条件**（HTTPアップグレード前に検証、WebSocket acceptせずに拒否）:
- session_idが存在しない → HTTP 404でアップグレード拒否（Req 9.1準拠）
- session_idの同時接続数が10超過 → HTTP 503でアップグレード拒否

**受信メッセージスキーマ**:
```python
# Client → Server
{"type": "suggest_now"}                    # 即時AI提案リクエスト
{"type": "ping"}                           # キープアライブ
{"type": "set_trigger_mode",               # トリガーモード変更
 "mode": "manual" | "utterance_count" | "time_interval",
 "value": int | None}                      # utterance_count: 1-10, time_interval: 1/5/10 (分)
```

**送信メッセージスキーマ**:
```python
# Server → Client (共通フィールド)
{"type": str, "timestamp": str}            # timestamp: ISO 8601

# transcript
{"type": "transcript", "timestamp": str,
 "speaker": str, "role": "salesperson" | "customer",
 "role_source": "registered" | "env_match" | "rtms_metadata" | "default",
 "text": str, "is_final": bool}

# suggestion
{"type": "suggestion", "timestamp": str,
 "detected_attributes": {
   "age_group": str, "gender": str, "occupation": str, "mode": str
 },
 "current_phase": str,
 "signal_detected": str,
 "suggestions": [{"type": "question"|"appeal"|"warning", "label": str, "content": str}]}

# status
{"type": "status", "timestamp": str,
 "component": "ai" | "rtms" | "ws" | "session",
 "state": str, "message": str | None,
 "retry_after": int | None}

# history
{"type": "history", "timestamp": str,
 "turns": [{"speaker": str, "role": str, "role_source": str, "text": str, "timestamp": float}]}

# error
{"type": "error", "timestamp": str,
 "code": str, "message": str}
```

**Implementation Notes**
- Integration: `@app.websocket("/ws/{session_id}")`デコレータで登録。ただし`websocket.accept()`前にsession_id検証を行い、不在時は`WebSocketClose(code=status.WS_1008_POLICY_VIOLATION)`ではなくHTTPResponse(404)を返す（FastAPIのWebSocket handlerで`accept()`を呼ばずにHTTPレスポンスを返す方式。Starlette `WebSocketDeny`対応が必要な場合は`websocket.close()`前にHTTPExceptionを送出）
- Server Ping: dual-taskパターンの一環として、30秒間隔で`websocket.send_bytes(ping_frame)`を送信するタスクを起動。最後のpong受信から60秒超過で`websocket.close(code=1008)`を実行（Req 1.5準拠）
- Validation: 受信メッセージの`type`フィールドを検証し、未知のtypeは無視（ログ出力のみ）
- Risks: Starletteのdisconnect検出問題 → dual-taskパターン（receiveタスク＋サーバーpingタスク＋バックグラウンド処理タスク）で対処。詳細は`research.md`参照

#### AutoSuggestionTrigger

| Field | Detail |
|-------|--------|
| Intent | 顧客発言カウントに基づく自動AI提案生成の制御 |
| Requirements | 5.1, 5.5, 5.6, 5.7, 5.8, 10.2 |

**Responsibilities & Constraints**
- セッションごとの顧客発言カウンタ管理
- 閾値到達時の非同期AI提案生成
- トリガーモード管理（手動/発言N件/時間間隔）
- Claude API タイムアウト（30秒）とレート制限（429→60秒抑止）の処理
- 提案生成中の二重トリガー防止

**Dependencies**
- Inbound: HTTP API — 新規turn通知 (P0)
- Inbound: WSEndpoint — suggest_now / set_trigger_mode (P1)
- Outbound: ClaudeClient — AI提案生成 (P0)
- Outbound: ConnectionManager — status/suggestion/errorブロードキャスト (P0)
- Outbound: SessionManager — 会話履歴取得 (P0)

**Contracts**: Service [x] / State [x]

##### Service Interface
```python
class AutoSuggestionTrigger:
    def notify_turn(self, session_id: str, speaker: str) -> None:
        """新しいturn追加を通知。speaker='customer'ならカウンタインクリメント。
        閾値到達時はasyncioタスクで提案生成を開始"""
        ...

    async def trigger_suggestion(self, session_id: str) -> None:
        """即時AI提案生成。生成中ステータス→Claude API呼出→結果ブロードキャスト"""
        ...

    def set_trigger_mode(self, session_id: str, mode: str, value: int | None) -> None:
        """トリガーモード変更。mode: manual/utterance_count/time_interval"""
        ...

    def cleanup_session(self, session_id: str) -> None:
        """セッション関連のトリガー状態をクリーンアップ"""
        ...
```

##### State Management
- `_session_state: dict[str, TriggerState]`
  - `customer_turn_count: int` — 前回提案生成後の顧客発言数
  - `trigger_mode: str` — "manual" | "utterance_count" | "time_interval"
  - `trigger_value: int | None` — 発言件数(1-10) or 分数(1/5/10)
  - `is_generating: bool` — 二重トリガー防止フラグ
  - `rate_limited_until: float | None` — レート制限解除時刻(unix timestamp)
  - `interval_task: asyncio.Task | None` — 時間間隔モードのバックグラウンドタスク

**Implementation Notes**
- Integration: HTTP API の `/rtms/transcript` エンドポイント内で `notify_turn()` を呼び出す
- Validation: レート制限中 or 生成中の場合はトリガーをスキップ
- Risks: Claude APIタイムアウト → `asyncio.wait_for(timeout=30)` で制御、errorメッセージをブロードキャスト

#### SessionManager拡張

| Field | Detail |
|-------|--------|
| Intent | TTL自動削除機能の追加 |
| Requirements | 6.6 |

**Contracts**: Service [x]

##### Service Interface（追加メソッドのみ）
```python
class SessionManager:
    # 既存メソッドは維持

    def create_session(self, session_id: str) -> bool:
        """セッションを作成。既存の場合はFalseを返す（冪等）。
        フロントエンドがZoomミーティング参加時にHTTP API経由で呼び出す（Req 6.1）"""
        ...

    def end_session(self, session_id: str) -> None:
        """セッションを終了済みとしてマーク（ended_at = now()）。
        フロントエンドがZoomミーティング終了時にHTTP API経由で呼び出す（Req 6.4）。
        セッションデータは即座には削除せず、TTL経過後に削除される"""
        ...

    def cleanup_expired(self) -> list[str]:
        """TTL超過セッションを削除し、削除したsession_idリストを返す。
        TTL: 環境変数SESSION_TTL_MINUTES (デフォルト30分)。
        **判定基準**: ended_at（セッション終了時刻）からの経過時間で判定（Req 6.6準拠）。
        ended_atが未設定（進行中セッション）は削除対象外"""
        ...
```

**Implementation Notes**
- Integration: FastAPIの`@app.on_event("startup")`で定期実行タスク（60秒間隔）を起動。RTMS未接続チェックタスクも同様に30秒間隔で起動
- Sessionに`ended_at: float | None`フィールドを追加。`None`=進行中、値あり=終了済み
- Sessionに`last_rtms_received_at: float | None`フィールドを追加（Req 10.3）。RTMS Relay からの HTTP POST 受信時に更新
- Sessionに`suggestion_history: list[SuggestionRecord]`フィールドを追加（Req 6.2）。AI提案履歴の保持先
- `last_activity: float`フィールドも維持（ヘルスチェック・デバッグ用）。ただしTTL判定には使用しない
- TTL削除は `ended_at is not None and (now - ended_at) > TTL` の条件で実行。進行中セッションを誤削除しない
- 環境変数: `WS_HISTORY_LIMIT`（デフォルト50）で `get_recent_turns` の返却件数を制御（Req 2.5）

#### Speaker Role Resolution (話者識別設計) — Req 4.1 / 4.2 / 4.7

| Field | Detail |
|-------|--------|
| Intent | 話者の役割判定を優先順位付きで解決し、UUID基盤で表示名変更に耐える |
| Requirements | 4.1, 4.2, 4.5, 4.7 |

**責務分担**

| 責務 | 担当コンポーネント | 説明 |
|------|---------------------|------|
| Source of Truth（参加者登録テーブル） | **Backend SessionManager** | `POST /session/{id}/participants` で登録された UUID→role マッピングが最優先 |
| フォールバック判定 | **RTMS Relay SpeakerResolver** | Backend に問い合わせた結果が無い場合に、環境変数・RTMSメタデータ・デフォルトの順で判定 |
| 登録API提供 | **Backend HTTP API** | `POST /session/{id}/participants` エンドポイント |

**判定優先順位（Req 4.1）**

RTMS Relay が文字起こしを受信した時の判定フロー:

1. **Backend参加者登録テーブル参照**: RTMS Relay → `GET /session/{id}/participants/{participant_uuid}` で Backend に問い合わせ。登録済みならその role を使用
2. **環境変数マッチング**: `RTMS_SALESPERSON_NAMES` / `RTMS_CUSTOMER_NAMES`（カンマ区切り、大文字小文字不問）で表示名マッチ
3. **RTMSメタデータ**: RTMS の role フィールド（host/sales → 営業）
4. **デフォルト**: 「customer」（unknown ラベル付きでフロントエンドに送信）

**同期方法**

- RTMS Relay は文字起こし受信時に、participant_uuid をキーとして Backend にHTTPで問い合わせる（キャッシュ: セッション内で1回取得後はローカルキャッシュ、60秒TTL）
- Backend の参加者テーブルは `POST /session/{id}/participants` で更新される
- participant_uuid ベースのため、Zoom上の表示名変更（Req 4.7）の影響を受けない

**API契約**

```
# 参加者登録 (フロントエンドまたは管理者が呼び出し)
POST /session/{id}/participants
Body: {"participant_uuid": str, "display_name": str, "role": "salesperson"|"customer"}

# 参加者ルックアップ (RTMS Relayが呼び出し)
GET /session/{id}/participants/{participant_uuid}
Response: {"participant_uuid": str, "display_name": str, "role": str} | 404
```

#### RTMS Status Monitor (RTMS未接続検知) — Req 10.3

| Field | Detail |
|-------|--------|
| Intent | RTMS Webhook が届かない状態を検知し、フロントエンドにガイダンスを表示する |
| Requirements | 10.3 |

**検知ロジック**

- Backend はセッションごとに `last_rtms_received_at: float | None` を保持（RTMS Relay からの HTTP POST 受信時に更新）
- 定期チェックタスク（30秒間隔）が、アクティブセッション（`ended_at is None`）で `last_rtms_received_at` が以下の条件を満たす場合に未接続と判定:
  - `last_rtms_received_at is None`（セッション作成後、一度も RTMS データを受信していない）かつセッション作成から60秒以上経過
  - `last_rtms_received_at is not None` かつ最後の受信から120秒以上経過
- 未接続検知時: `status` メッセージ `{"component": "rtms", "state": "disconnected", "message": "RTMSが開始されていません。Webhook URLとZoomアプリ設定を確認してください"}` をブロードキャスト
- RTMS データ受信再開時: `status` メッセージ `{"component": "rtms", "state": "streaming"}` をブロードキャスト

**実装場所**: SessionManager 内のフィールド + FastAPI startup タスク（cleanup_expired と同様の定期実行パターン）

#### HealthCheck拡張

| Field | Detail |
|-------|--------|
| Intent | WebSocket接続数をヘルスチェックレスポンスに追加 |
| Requirements | 10.4 |

**Contracts**: API [x]

##### API Contract

| Method | Endpoint | Response | Notes |
|--------|----------|----------|-------|
| GET | /health | `{"status":"ok","active_sessions":int,"websocket_connections":int}` | 既存レスポンスにWS接続数追加 |

### Frontend / Infrastructure Layer

#### WSClient

| Field | Detail |
|-------|--------|
| Intent | WebSocket接続管理（接続・再接続・メッセージルーティング） |
| Requirements | 3.1, 3.2, 3.5, 3.6 |

**Responsibilities & Constraints**
- WebSocket接続の確立と維持
- 切断時の自動再接続（最大5回、指数バックオフ: 1s→2s→4s→8s→16s）
- 20秒間隔のpingメッセージ送信
- 受信メッセージのtype別コールバックルーティング
- 接続状態の管理と公開

**Dependencies**
- Outbound: WSEndpoint — WebSocket通信 (P0)

**Contracts**: State [x]

##### State Management

```typescript
// React custom hook: useWebSocket(sessionId: string)

interface UseWebSocketReturn {
  connectionState: "connected" | "reconnecting" | "disconnected";
  reconnectAttempt: number;      // 現在の再接続試行回数 (0-5)
  sendMessage: (msg: object) => void;
  reconnect: () => void;         // 手動再接続
}

// コールバック登録 (hook引数)
interface WebSocketCallbacks {
  onTranscript: (data: TranscriptMessage) => void;
  onSuggestion: (data: SuggestionMessage) => void;
  onHistory: (data: HistoryMessage) => void;
  onStatus: (data: StatusMessage) => void;
  onError: (data: ErrorMessage) => void;
}
```

**Implementation Notes**
- Integration: Reactカスタムフック`useWebSocket`として実装。`App.jsx`で呼び出し
- Validation: 再接続時に前のWebSocketインスタンスを確実にclose（リーク防止）
- Risks: Render.comデプロイ時の全接続切断 → 再接続で自動復旧（history込み）

### Frontend / UI Layer

#### TranscriptPane

| Field | Detail |
|-------|--------|
| Intent | 会話ログのリアルタイム表示（上部ペイン） |
| Requirements | 2.2, 2.4, 4.3, 4.4, 4.6, 8.1, 8.2, 8.7 |

**Summary-only component**. WSClientから`onTranscript`/`onHistory`コールバックで発言を受信し、リスト表示する。

- 営業=青系、顧客=緑系、未確定=グレー系で色分け
- 自動スクロール（ユーザー手動スクロール時は停止、「最新へ」ボタン表示）
- DOM表示は直近200件に制限（古い要素をDOMから除去）
- historyメッセージ受信時は既存表示をクリアして再描画

#### SuggestionPane

| Field | Detail |
|-------|--------|
| Intent | AI提案の表示（下部ペイン、固定） |
| Requirements | 5.4, 8.1 |

**Summary-only component**. WSClientから`onSuggestion`コールバックで提案データを受信し表示する。

- 最新提案をハイライト表示
- detected_attributes（バッジ表示）、current_phase、signal_detected、suggestions（カード形式）
- 生成中はステータスメッセージからローディングインジケータを表示

#### StatusBar

| Field | Detail |
|-------|--------|
| Intent | WebSocket接続状態とRTMS状態の並列表示 |
| Requirements | 3.3, 3.5, 8.4, 10.3 |

**Summary-only component**. `connectionState`とRTMSステータスを画面上部に表示。

- 表示形式: `WS: 🟢接続中 | RTMS: 🟢配信中`
- 切断時: エラーメッセージと手動再接続ボタン
- RTMS未接続時: ガイダンステキスト表示

#### TriggerModeSelector

| Field | Detail |
|-------|--------|
| Intent | AI提案トリガーモードの切替UI |
| Requirements | 5.6, 8.8 |

**Summary-only component**. ドロップダウンでトリガーモードを選択し、WSClient経由で`set_trigger_mode`メッセージを送信。

- モード: 手動 / 発言N件（1-10のスライダー） / 時間間隔（1/5/10分のラジオ）
- 選択変更時にWebSocketで即座にバックエンドに通知

## Data Models

### Domain Model

```mermaid
erDiagram
    Session ||--o{ Turn : contains
    Session ||--o{ Participant : has
    Session ||--o{ SuggestionRecord : stores
    Session ||--|| TriggerState : has
    Session {
        string session_id PK
        float created_at
        float last_activity
        float ended_at "nullable - TTL判定基準"
        float last_rtms_received_at "nullable - RTMS未接続検知(Req 10.3)"
        string detected_age_group
        string detected_gender
        string detected_occupation
        string current_phase
    }
    Turn {
        string speaker
        string role
        string role_source "registered/env_match/rtms_metadata/default"
        string text
        float timestamp
        bool is_final
    }
    Participant {
        string participant_uuid PK
        string display_name
        string role
    }
    SuggestionRecord {
        float generated_at
        string trigger_mode
        dict detected_attributes
        string current_phase
        string signal_detected
        list suggestions
    }
    TriggerState {
        string trigger_mode
        int trigger_value
        int customer_turn_count
        bool is_generating
        float rate_limited_until
    }
```

**既存のSession/Turn/Participantモデルに以下を追加**:
- `Session.last_activity: float` — ヘルスチェック・デバッグ用。turn追加・WS接続時に更新
- `Session.ended_at: float | None` — セッション終了時刻。TTL自動削除の判定基準（Req 6.6）。`None`=進行中
- `Session.last_rtms_received_at: float | None` — 最後のRTMSデータ受信時刻。RTMS未接続検知に使用（Req 10.3）
- `Session.suggestion_history: list[SuggestionRecord]` — AI提案履歴の保持先（Req 6.2）。AutoSuggestionTriggerが提案生成完了時に追加
- `SuggestionRecord` — 個々のAI提案の記録（generated_at、trigger_mode、提案内容）
- `TriggerState` — セッションごとのトリガー制御状態（AutoSuggestionTriggerが管理）

### Data Contracts & Integration

**WebSocketメッセージスキーマ**: WSEndpoint API Contractセクション参照

**RTMS Relay → Backend HTTP POST**: `POST /session/{id}/rtms/transcript`スキーマに`role_source`フィールドを追加（値: `"registered"` / `"env_match"` / `"rtms_metadata"` / `"default"`）。RTMS Relayが話者判定時にどのソースで解決したかをバックエンドに伝達し、バックエンドはそのままWebSocket transcriptメッセージに含めてフロントエンドに配信する

## Error Handling

### Error Strategy

| Error Category | Detection | Response | Recovery |
|----------------|-----------|----------|----------|
| WS接続切断 | WebSocketDisconnect例外 | ConnectionManagerから削除 | クライアント自動再接続 |
| session_id不在 | SessionManager検索（accept前） | HTTP 404でアップグレード拒否 | クライアントにエラー表示 |
| 同時接続超過 | ConnectionManager上限チェック（accept前） | HTTP 503でアップグレード拒否 | クライアントにエラー表示 |
| Claude APIタイムアウト | asyncio.wait_for(30s) | errorメッセージブロードキャスト | 次のトリガーで再試行 |
| Claude API 429 | レスポンスステータス | statusメッセージ(rate_limited) | 60秒後に自動解除 |
| Claude API 5xx | 例外キャッチ | errorメッセージブロードキャスト | 次のトリガーで再試行 |
| WS送信失敗 | send_json例外 | 該当クライアントをdisconnect | クライアント再接続 |

### WebSocket Close Codes

| Code | Meaning | 使用場面 |
|------|---------|---------|
| 1000 | Normal Closure | セッション正常終了 |
| 1001 | Going Away | サーバーシャットダウン（SIGTERM） |
| 1008 | Policy Violation | サーバー側pingタイムアウト（60秒pong応答なし） |

**注意**: session_id不在（HTTP 404）および同時接続超過（HTTP 503）はWebSocketアップグレード前にHTTPレベルで拒否するため、WebSocket close codeは使用しない（Req 9.1準拠）。

### Monitoring

- `GET /health`レスポンスにアクティブセッション数・WS接続数を含める
- Claude API呼び出しのレイテンシ・成功率をログ出力
- WS接続・切断イベントをINFOレベルでログ出力
- SLO違反（3秒超過）をWARNINGレベルでログ出力

## Testing Strategy

### Unit Tests
- ConnectionManager: 接続追加/削除、ブロードキャスト、同時接続制限
- AutoSuggestionTrigger: カウンタ管理、モード切替、レート制限
- SessionManager: TTLクリーンアップ、last_activity更新
- WSClient (hook): 接続状態遷移、再接続ロジック、ping送信

### Integration Tests
- RTMS HTTP POST → SessionManager turn追加 → WS transcript配信 の一連フロー
- WS接続 → history送信 → transcript受信 → suggest_now → suggestion受信
- Claude API 429レスポンス → rate_limited status → 60秒後解除

### E2E Tests
- WebSocket接続確立 → 文字起こし表示 → AI提案表示の一連フロー
- WS切断 → 再接続 → 履歴復元の検証
- トリガーモード切替（手動→自動→時間間隔）

## Security Considerations

- WebSocket接続認証: session_id存在検証のみ（HTTP 404でアップグレード拒否、Req 9.1準拠。Zoom Apps SDKのiframe内アクセス前提。`research.md`参照）
- 同一session_idへの同時接続数制限（10）でリソース枯渇を防止
- WSメッセージに個人情報（メールアドレス等）を含めない
- 本番環境ではwss://のみ（Render.comが自動的にTLS終端）

## Performance & Scalability

- **配信レイテンシ目標**: RTMS HTTP POST受信 → WS配信完了 < 3秒（SLO）
- **同時WS接続**: 単一インスタンスで数十セッション×数クライアント程度を想定（Render.comの無料/有料プランに依存）
- **Client Ping間隔**: 20秒（Render.comプロキシの~30秒アイドルタイムアウト対策、Req 3.6）
- **Server Ping間隔**: 30秒（WebSocket pingフレーム）、60秒pong未応答で接続close（Req 1.5）
- **DOM表示制限**: 直近200件でフロントエンドパフォーマンスを維持
- **AI提案生成**: Claude API呼び出しは非同期タスクで実行、transcript配信をブロックしない
