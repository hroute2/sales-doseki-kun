# Requirements Document

## Introduction
アポ同席くん（sales-doseki-kun）は、Zoom商談中の営業担当者にリアルタイムでAI提案を提供するツールである。現行アーキテクチャでは、RTMS Relayからバックエンドに文字起こしは届くが、フロントエンドへのリアルタイム配信手段がなく、手動ボタンまたはタイマーポーリングに依存している。本仕様は、文字起こしパイプライン全体を再設計し、エンドツーエンドのリアルタイム体験を実現することを目的とする。

### 前提・スコープ
- **対象言語**: 日本語商談のみ（英語商談は将来スコープ）
- **デプロイ先**: Render（単一インスタンス）。水平スケールアウトは現時点で対象外
- **データ永続化方針**: インメモリのみ。プロセス再起動時のデータ消失は許容する。将来的にRedis等の導入は別仕様とする
- **モバイル対応**: Zoom Appsデスクトップクライアントのみ。モバイルZoomアプリは対象外
- **既存HTTP APIとの共存**: 既存のHTTP API（`/session/{id}/transcript`, `/session/{id}/analyze`, `/session/{id}/suggest`）はWebSocket導入後も維持する。RTMS Relay→バックエンド間の通信は引き続きHTTP POSTを使用する。WebSocketはバックエンド→フロントエンド間のプッシュ配信専用とする

## Requirements

### Requirement 1: WebSocketプロトコル仕様
**Objective:** 全コンポーネントの開発者として、バックエンド→フロントエンド間のWebSocket通信プロトコルが明確に定義されていることで、一貫性のある実装を行いたい

#### Acceptance Criteria
1. The バックエンド shall WebSocketエンドポイント `ws(s)://{host}/ws/{session_id}` を提供する
2. The WebSocketメッセージ shall JSON形式とし、共通フィールドとして `type`（イベント種別）と `timestamp`（ISO 8601）を含む
3. The バックエンド shall 以下のメッセージタイプを送信する:
   - `transcript`: 文字起こしデータ（フィールド: `speaker`, `role`, `text`, `is_final`）
   - `suggestion`: AI提案データ（フィールド: `detected_attributes`, `current_phase`, `signal_detected`, `suggestions`）
   - `status`: システム状態変更（フィールド: `component`, `state`, `message`）
   - `history`: 接続時の会話履歴（フィールド: `turns[]`）
   - `error`: エラー通知（フィールド: `code`, `message`）
4. The フロントエンド shall 以下のメッセージタイプをバックエンドに送信できる:
   - `suggest_now`: 即時AI提案リクエスト
   - `ping`: キープアライブ
5. The バックエンド shall 30秒ごとにpingフレームを送信し、クライアントからの応答がない場合は60秒後に接続をクローズする
6. The WebSocket接続 shall セッション単位でスコープされ、同一session_idの接続クライアント全員に同一メッセージをブロードキャストする

### Requirement 2: リアルタイム文字起こし配信
**Objective:** 営業担当者として、Zoom商談中の発言がリアルタイムでフロントエンドに表示されることで、会話の流れを視覚的に確認しながら商談を進めたい

#### Acceptance Criteria
1. When RTMS Relayが文字起こしデータをHTTP POSTでバックエンドに送信した, the バックエンド shall 同一session_idのWebSocket接続クライアント全員に`transcript`メッセージをプッシュ配信する
2. When `transcript`メッセージがフロントエンドに到着した, the フロントエンド shall 発言者名・役割（営業/顧客）・テキストを会話ログにリアルタイム追加表示する
3. The バックエンド shall RTMS Relayからの文字起こしHTTP POST受信からWebSocket配信完了まで3秒以内に処理する（計測方法: バックエンド内部ログのタイムスタンプ差分。SLO違反時はログにWARNINGを出力）
4. While WebSocket接続が確立されている間, the フロントエンド shall 新しい文字起こしを自動的に画面に反映し、手動操作を不要とする
5. When フロントエンドがWebSocket接続を確立した, the バックエンド shall 当該セッションの直近50件の会話履歴を`history`メッセージとして送信する（50件は環境変数で変更可能）

### Requirement 3: WebSocket接続管理
**Objective:** システム管理者として、フロントエンドとバックエンド間のWebSocket接続が安定的に維持されることで、リアルタイム配信の信頼性を確保したい

#### Acceptance Criteria
1. When フロントエンドがセッションに参加した, the フロントエンド shall session_idを用いてWebSocket接続を確立する
2. If WebSocket接続が切断された, the フロントエンド shall 自動的に再接続を試行する（最大5回、指数バックオフ: 1秒→2秒→4秒→8秒→16秒）
3. While WebSocket再接続中, the フロントエンド shall 接続状態を画面上部のステータスバーに表示する（状態: 🟢接続中 / 🟡再接続中 / 🔴切断）
4. When 再接続が成功した, the バックエンド shall 接続時の`history`メッセージにより切断中の発言を補完する（Req 2 AC5と同じメカニズム）
5. If 全ての再接続試行が失敗した, the フロントエンド shall エラーメッセージと手動再接続ボタンを表示する
6. The フロントエンド shall 20秒ごとにpingメッセージを送信して接続を維持する

### Requirement 4: 話者識別と役割判定
**Objective:** 営業担当者として、発言者が「営業」か「顧客」か正確に判別されることで、AI提案の精度を高め、会話ログの可読性を向上させたい

#### Acceptance Criteria
1. When RTMS Relayが文字起こしを受信した, the RTMS Relay shall 以下の優先順位で話者の役割を判定する: ①参加者登録APIで登録済みのUUIDマッピング → ②環境変数の話者名リスト（RTMS_SALESPERSON_NAMES / RTMS_CUSTOMER_NAMES、大文字小文字不問）→ ③RTMSメタデータのroleフィールド（host/salesを営業と判定）→ ④デフォルト「顧客」
2. When 参加者登録API（`POST /session/{id}/participants`）が呼ばれた, the バックエンド shall 参加者UUID・表示名・役割のマッピングをセッションに保存する（Source of Truth: バックエンドの参加者登録テーブル。RTMS Relay側のマッピングはフォールバック用）
3. If 話者の役割が登録情報から特定できずデフォルト判定された, the フロントエンド shall 当該発言に「未確定」ラベルを付与して表示する
4. When フロントエンドに会話ログが表示される, the フロントエンド shall 営業の発言を青系、顧客の発言を緑系で色分けして表示する
5. The RTMS Relay shall 環境変数（RTMS_SALESPERSON_NAMES, RTMS_CUSTOMER_NAMES）による話者名マッチングをサポートする（カンマ区切り、大文字小文字不問）
6. When 商談に複数の営業担当者が参加する, the システム shall 各営業担当者を個別に識別し、表示名付きで会話ログに表示する（役割は全員「営業」）
7. When セッション途中で参加者の表示名が変更された, the バックエンド shall participantUUIDベースのマッピングを維持し、表示名変更の影響を受けないようにする

### Requirement 5: リアルタイムAI提案生成・配信
**Objective:** 営業担当者として、顧客の発言に対するAI提案がリアルタイムで届くことで、商談中に即座に最適な対応を取りたい

#### Acceptance Criteria
1. When 新しい顧客発言がバックエンドに蓄積され、前回のAI提案生成から顧客発言が3件以上蓄積された（デフォルト）, the バックエンド shall 自動的にClaude APIを呼び出してAI提案を生成する（カウンタは提案生成完了時にリセット）
2. When AI提案が生成された, the バックエンド shall WebSocket経由で`suggestion`メッセージをフロントエンドにリアルタイム配信する
3. The AI提案 shall 検出属性（年齢層・性別・職業・モード）、現在フェーズ、心理シグナル、具体的アクション（質問・訴求・注意）を含む
4. When フロントエンドがAI提案を受信した, the フロントエンド shall 提案内容を即座にUIの提案エリアに反映し、最新の提案をハイライト表示する
5. While AI提案を生成中, the バックエンド shall WebSocketで`status`メッセージ（`{component: "ai", state: "generating"}`）を送信し、フロントエンドはローディング表示する
6. The AI提案生成トリガー shall 以下の3モードをサポートし、フロントエンドUIのドロップダウンからセッション中に切り替え可能とする: ①手動（`suggest_now`メッセージ）②顧客発言N件ごと（デフォルト3件、UI上で1〜10件の範囲で変更可能）③時間間隔（1分/5分/10分、UI上で選択）
7. The バックエンド shall AI提案生成のタイムアウトを30秒とし、超過した場合はタイムアウトエラーをWebSocketで通知する
8. If Claude APIがレート制限（429）を返した, the バックエンド shall 60秒間の提案生成を抑止し、フロントエンドに`status`メッセージ（`{component: "ai", state: "rate_limited", retry_after: 60}`）を送信する

### Requirement 6: セッション管理
**Objective:** 営業担当者として、Zoom会議ごとにセッションが自動管理されることで、会議の開始から終了まで一貫した体験を得たい

#### Acceptance Criteria
1. When Zoomミーティングに参加した, the フロントエンド shall ミーティングUUIDに基づくセッションID（`zoom-{meeting_uuid}`）を自動生成し、バックエンドにセッションを作成する
2. When セッションが作成された, the バックエンド shall 会話履歴・参加者情報・AI提案履歴を保持するセッションオブジェクトをインメモリに初期化する
3. When RTMSストリームが開始された, the RTMS Relay shall ミーティングUUIDから対応するセッションID（`zoom-{meeting_uuid}`）を解決し、文字起こしを正しいセッションに送信する
4. When Zoomミーティングが終了した, the フロントエンド shall セッション終了をバックエンドに通知し、WebSocket接続をクローズする
5. The バックエンド shall セッションデータをインメモリで保持する。プロセス再起動時のデータ消失は許容する（前提セクション参照）
6. The バックエンド shall セッション終了後30分（デフォルト、環境変数`SESSION_TTL_MINUTES`で変更可能）経過したセッションをメモリから自動削除する

### Requirement 7: 文字起こし重複排除と品質管理
**Objective:** システムとして、RTMS Relayから送られる文字起こしの重複や部分データを適切に処理し、正確な会話ログを維持したい

#### Acceptance Criteria
1. The RTMS Relay shall 同一発言の重複送信を排除する（キー: `sessionId:displayName:timestamp:text`、2秒ウィンドウ内の同一キーを無視）
2. When 部分的な文字起こし（is_final=false）を受信した, the RTMS Relay shall 環境変数`RTMS_FORWARD_PARTIALS`（デフォルト: false）に基づいて転送するか保留するかを判断する
3. When 確定済みの文字起こし（is_final=true）を受信した, the RTMS Relay shall 即座にバックエンドにHTTP POSTで転送する
4. The RTMS Relay shall 重複判定履歴を30秒間保持し、古いエントリを自動的にクリーンアップする
5. If バックエンドへの転送がタイムアウトした（デフォルト8秒、環境変数`BACKEND_TIMEOUT_MS`で変更可能）, the RTMS Relay shall エラーをログに記録し、次の文字起こしの処理を継続する（リトライなし）

### Requirement 8: フロントエンドUI/UX
**Objective:** 営業担当者として、Zoom商談中に直感的なUIで会話ログとAI提案を確認できることで、商談に集中しながらAIサポートを活用したい

#### Acceptance Criteria
1. The フロントエンド shall 画面を上部：会話ログエリア（スクロール可能）、下部：AI提案エリア（固定）の2ペインレイアウトで構成する
2. When 新しい発言が追加された, the フロントエンド shall 会話ログを自動スクロールして最新の発言を表示する。ただし、ユーザーが手動で上方向にスクロールしている場合は自動スクロールを停止し、「最新へ移動」ボタンを表示する
3. The フロントエンド shall RTMS制御ボタン（開始/停止/一時停止/再開）を提供する
4. The フロントエンド shall 画面上部のステータスバーにWebSocket接続状態とRTMSストリーム状態を並列表示する（例: 「WS: 🟢接続中 | RTMS: 🟢配信中」）
5. While Zoom環境外（開発モード）, the フロントエンド shall 手動入力フォームによるテスト機能を提供する
6. The フロントエンド shall Zoom Appsのサイドパネル（幅: 固定約340px）に最適化したレスポンシブレイアウトを提供する
7. The フロントエンド shall 会話ログの表示を直近200件に制限し、超過分はDOMから除去してパフォーマンスを維持する（データ自体はバックエンドに保持）
8. The フロントエンド shall AI提案トリガーモードの切り替えUI（ドロップダウン: 手動/発言N件/時間間隔）を提案エリア上部に配置する

### Requirement 9: セキュリティと認証
**Objective:** システム管理者として、WebSocket通信とAPI通信が適切に保護されることで、商談内容の機密性を確保したい

#### Acceptance Criteria
1. The WebSocketエンドポイント shall 接続時にsession_idの存在検証を行い、存在しないsession_idへの接続を拒否する（HTTP 404でアップグレード拒否）。WebSocket接続の認証はsession_id検証のみとする（理由: Zoom Apps SDKのiframe内でのみアクセス可能であり、session_idはミーティングUUIDベースで推測困難なため、追加のトークン認証は不要と判断）
2. Where RTMS_INGEST_TOKENが設定されている, the バックエンド shall RTMS Relayからの全HTTP POSTリクエストにBearerトークン認証を要求する
3. The バックエンド shall WebSocketメッセージにユーザーの個人情報（メールアドレス等）を含めない。話者識別は表示名とUUIDのみとする
4. The 全コンポーネント shall 本番環境ではHTTPS/WSSのみで通信する
5. The バックエンド shall OWASPセキュリティヘッダー（既存実装を維持: X-Content-Type-Options, X-Frame-Options, Content-Security-Policy等）を全HTTPレスポンスに付与する
6. The WebSocketエンドポイント shall 同一session_idへの同時接続数を10に制限し、超過分の接続を拒否する

### Requirement 10: エラーハンドリングとレジリエンス
**Objective:** システム管理者として、各コンポーネント間の通信障害が適切にハンドリングされることで、一部障害時でもサービスを継続したい

#### Acceptance Criteria
1. If RTMS Relayがバックエンドに接続できない, the RTMS Relay shall エラーをログに記録し、次の文字起こし処理を継続する（バッファリング・再送は行わない。データ消失許容）
2. If バックエンドがClaude APIの呼び出しに失敗した, the バックエンド shall エラーをWebSocketの`error`メッセージで通知し、文字起こし配信は独立して継続する
3. When RTMS Webhookがバックエンドに到達しない, the フロントエンド shall RTMSストリーム状態を「未接続」と表示し、「RTMSが開始されていません。Webhook URLとZoomアプリ設定を確認してください」のガイダンスを表示する
4. The バックエンド shall ヘルスチェックエンドポイント（`GET /health`）を提供し、アクティブセッション数・WebSocket接続数を含むステータスを返す
5. If セッションのWebSocket接続が全て切断された, the バックエンド shall セッションデータを保持し続け、再接続時に`history`メッセージで状態を復元する
