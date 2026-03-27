# Research & Design Decisions

## Summary
- **Feature**: `realtime-zoom-transcription-redesign`
- **Discovery Scope**: Complex Integration（既存HTTPアーキテクチャへのWebSocket追加）
- **Key Findings**:
  - FastAPI/StarletteのWebSocket disconnect検出にはdual-taskパターンが必須
  - Render.comのプロキシは約30秒でアイドル接続を切断するため、20秒間隔のpingが必要
  - ConnectionManagerパターン（session_idをroomキーとしたブロードキャスト）が最適

## Research Log

### FastAPI WebSocket実装パターン
- **Context**: バックエンド→フロントエンド間のリアルタイム配信手段の調査
- **Sources Consulted**: FastAPI公式ドキュメント、Starlette WebSocketソース、greeden.meブログ（2026-01）、oneuptime.comガイド（2026-02）
- **Findings**:
  - FastAPIの`WebSocket`クラスはStarletteそのもの。パスパラメータ・DI対応
  - `HTTPException`はWSハンドラ内でクラッシュを引き起こすため使用不可。カスタムcloseコードで対処
  - `websocket.client_state`はdisconnect後も`CONNECTED`のままになる既知問題あり
  - ブロードキャスト時は`list(...)`コピーでイテレーションが必須（mutation防止）
- **Implications**:
  - receive/sendを別タスクで並行実行するdual-taskパターンを採用
  - エラーハンドリングはWebSocket close codeベースで設計

### Render.com WebSocket制約
- **Context**: デプロイ先プラットフォームのWebSocketサポート状況
- **Sources Consulted**: Render公式ドキュメント、Render Community Forum（30-second connection limit #12016、websocket-disconnection #36492）
- **Findings**:
  - 公式にはWebSocket接続時間制限なしだが、プロキシ層が約30秒でアイドル接続を切断する報告多数
  - `wss://`必須（`ws://`は301リダイレクトでWS接続が破壊される）
  - 単一ポート（10000）でHTTP/WS共有
  - デプロイ時に全WS接続が切断される（インスタンス入れ替え）
  - sticky sessionなし（ただし現時点では単一インスタンス前提なので影響なし）
- **Implications**:
  - アプリケーションレベルのping間隔は20秒に設定
  - クライアント側の自動再接続は必須（デプロイ時の切断対策）
  - SIGTERM受信時にclose frameを送信するgraceful shutdown実装

### Starlette WebSocket Disconnect検出
- **Context**: サーバーサイドでのクライアント切断の確実な検出方法
- **Sources Consulted**: FastAPI GitHub Discussion #9031、Starlette WebSocketソース
- **Findings**:
  - `receive()`を呼ばない限りdisconnectは検出されない
  - send-onlyのストリーミングでは、次の`send()`失敗まで切断に気付けない
  - dual-taskパターン: `asyncio.create_task`でreceiveタスクとsendタスクを並行実行し、一方が完了したら他方をキャンセル
- **Implications**: WebSocketハンドラはreceiveループとsendループを`asyncio.gather`またはTaskGroupで並行実行する設計とする

### 自動提案トリガーの実装方式
- **Context**: 顧客発言N件蓄積で自動的にClaude APIを呼び出す仕組み
- **Sources Consulted**: 既存コードベース（backend/main.py, claude_client.py）
- **Findings**:
  - 現行は手動ボタンまたはフロントエンドタイマーでHTTP POSTを送信
  - Claude APIは`claude-sonnet-4-6`モデル、max_tokens=1024
  - 提案生成は同期的（レスポンス待ち）で2-5秒程度
  - レート制限（429）時のリトライ処理は未実装
- **Implications**:
  - バックエンド側でcustomer発言カウンタを管理し、閾値到達時に非同期タスクでClaude APIを呼び出す
  - 生成中は`status`メッセージでフロントエンドに通知
  - レート制限時は60秒間の抑止期間を設ける

## Architecture Pattern Evaluation

| Option | Description | Strengths | Risks / Limitations | Notes |
|--------|-------------|-----------|---------------------|-------|
| ConnectionManager + Room | session_idベースのroomでWebSocketクライアントをグルーピング | シンプル、FastAPI公式パターン準拠 | 単一プロセス前提（現時点で問題なし） | 採用 |
| Redis Pub/Sub | WebSocket間メッセージングにRedisを使用 | マルチインスタンス対応 | 追加インフラ必要、オーバーエンジニアリング | スコープ外として却下 |
| Server-Sent Events | 一方向のプッシュにSSEを使用 | HTTP/2互換、再接続組み込み | 双方向通信不可（suggest_now送信不可） | 却下 |

## Design Decisions

### Decision: WebSocketとHTTP APIの共存方式
- **Context**: RTMS RelayはHTTP POSTでバックエンドに文字起こしを送信。フロントエンドにはリアルタイム配信が必要
- **Alternatives Considered**:
  1. 全通信をWebSocket化 — RTMS RelayもWS接続
  2. HTTP維持 + WS追加（ハイブリッド）— RTMS→Backend=HTTP、Backend→Frontend=WS
- **Selected Approach**: ハイブリッド方式
- **Rationale**: RTMS Relayは既にHTTP POSTで安定動作。WS化するメリットが薄く、変更リスクが大きい
- **Trade-offs**: RTMS Relay側のコード変更なし（利点）、バックエンドでHTTP受信→WS配信の変換レイヤーが必要（許容可能）

### Decision: Pingメカニズムの二重化
- **Context**: Render.comのプロキシ層がアイドル接続を~30秒で切断する問題
- **Alternatives Considered**:
  1. Uvicornの`--ws-ping-interval`のみ（プロトコルレベル）
  2. アプリケーションレベルのJSON pingのみ
  3. 両方併用
- **Selected Approach**: Uvicornプロトコルレベルping（20秒） + アプリケーションレベルpingはクライアント→サーバー方向（20秒）
- **Rationale**: プロトコルレベルpingはプロキシで除去される可能性がある。クライアント側JSON pingで確実にサーバーが接続活性を検知
- **Trade-offs**: 若干のオーバーヘッド（20秒ごとの小さなJSON）vs 接続安定性の大幅向上

### Decision: 自動提案トリガーのバックエンド管理
- **Context**: 顧客発言N件ごとにAI提案を自動生成する要件
- **Alternatives Considered**:
  1. フロントエンドでカウント管理してsuggest_now送信
  2. バックエンドでカウント管理して自動トリガー
- **Selected Approach**: バックエンドでカウント管理
- **Rationale**: 複数クライアント接続時に一貫性を保てる。フロントエンドが切断中でもカウントが正確
- **Trade-offs**: トリガーモード変更のWS通知が追加で必要

## Risks & Mitigations
- **Render.comプロキシによるWS切断** → 20秒間隔のping + クライアント自動再接続（最大5回、指数バックオフ）
- **デプロイ時の全WS切断** → クライアント再接続 + history復元メカニズム
- **Claude API レート制限** → 60秒抑止 + statusメッセージでUI通知
- **concurrent broadcast中のdisconnect** → `list()`コピーでイテレーション + try/except per client
- **メモリリーク（未切断WS蓄積）** → 60秒pong未応答でサーバー側強制切断 + セッションTTL

## References
- [FastAPI WebSocket Docs](https://fastapi.tiangolo.com/advanced/websockets/)
- [Starlette WebSocket Docs](https://www.starlette.io/websockets/)
- [Render WebSocket Docs](https://render.com/docs/websocket)
- [FastAPI WebSocket Disconnect Issue #9031](https://github.com/fastapi/fastapi/discussions/9031)
- [Render 30-second Connection Limit Forum](https://community.render.com/t/30-second-connection-limit/12016)
