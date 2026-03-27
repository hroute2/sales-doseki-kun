# Implementation Plan

- [x] 1. Backend — SessionManager拡張
- [x] 1.1 セッションライフサイクル管理の追加
  - セッション作成メソッドを追加し、フロントエンドからの `zoom-{meeting_uuid}` 形式のセッションID指定に対応する（冪等: 既存セッションがあればそのまま返す）
  - セッション終了メソッドを追加し、終了時刻（ended_at）を記録する。データは即座に削除せず、TTL経過後に削除される
  - セッション終了時に、同一session_idの全WebSocketクライアントに `status` メッセージ（`{component: "session", state: "ended"}`）をブロードキャストし、複数クライアント接続時に全員がセッション終了を認識できるようにする
  - セッション作成用のHTTPエンドポイント（`POST /session`）と終了用エンドポイント（`POST /session/{id}/end`）を追加する
  - AI提案履歴を保持するリストフィールドをセッションに追加し、提案生成完了時に記録できるようにする
  - RTMS最終受信時刻を記録するフィールドをセッションに追加する（RTMS未接続検知用）
  - _Requirements: 6.1, 6.2, 6.4, 6.5_

- [x] 1.2 TTL自動削除とAutoSuggestionTriggerクリーンアップの実装
  - アプリケーション起動時に定期実行タスク（60秒間隔）を起動し、TTL超過セッションを自動削除する
  - TTL判定はセッション終了時刻（ended_at）基準で行い、進行中セッション（ended_atが未設定）は削除対象外とする
  - TTLのデフォルト値は30分とし、環境変数 `SESSION_TTL_MINUTES` で変更可能にする
  - 履歴取得メソッドの返却件数を環境変数 `WS_HISTORY_LIMIT`（デフォルト50）で制御可能にする
  - セッション終了時（end_session呼び出し時）に、AutoSuggestionTriggerの `cleanup_session()` を呼び出し、当該セッションのトリガー状態（顧客発言カウンタ、二重トリガーフラグ、レート制限状態、時間間隔モードのバックグラウンドタスク）を破棄する
  - TTL削除時にも同様に、残存するトリガー状態を確実にクリーンアップし、終了済みセッションに紐づくinterval taskが動き続けることを防止する
  - _Requirements: 6.6, 2.5_

- [x] 2. Backend — ConnectionManager
- [x] 2.1 WebSocket接続管理とブロードキャスト機能の実装
  - session_idをキーとしたWebSocket接続のグルーピング管理を実装する
  - 同一セッションの全接続クライアントへのJSONメッセージ一斉配信（ブロードキャスト）を実装する
  - ブロードキャスト時は接続リストのコピーでイテレーションし、送信失敗したクライアントは自動的に切断処理する
  - 送信メッセージに共通フィールド（type, timestamp ISO 8601）が含まれることを保証する
  - セッション単位および全体のWebSocket接続数を取得するメソッドを提供する
  - _Requirements: 1.1, 1.3, 1.6_

- [x] 2.2 接続数制限とメッセージフィルタリング
  - 同一session_idへの同時接続数を最大10に制限し、超過時は接続を拒否する
  - 送信メッセージからメールアドレス等の個人情報を除外し、話者識別は表示名とUUIDのみとする
  - _Requirements: 9.3, 9.6_

- [x] 3. Backend — WSEndpoint
- [x] 3.1 WebSocketハンドラの基本実装
  - `/ws/{session_id}` パスでWebSocket接続を受け付けるエンドポイントを実装する
  - 接続時に session_id の存在を検証し、存在しない場合は WebSocket accept 前に HTTP 404 でアップグレードを拒否する
  - 同時接続数超過の場合は HTTP 503 でアップグレードを拒否する
  - 接続確立後、セッションの直近会話履歴を `history` メッセージとして送信する（件数は環境変数制御）
  - ConnectionManagerへの接続追加・削除を確実に行い、切断時のリソースリークを防止する
  - _Requirements: 1.1, 1.2, 2.5, 3.4, 9.1_

- [x] 3.2 サーバー側keepalive（pingフレーム）の実装
  - dual-taskパターンで、receiveタスクとサーバーpingタスクを並行実行する
  - 30秒間隔でWebSocket pingフレームを送信する
  - 最後のpong受信から60秒超過した場合に接続をcloseする（close code 1008）
  - _Requirements: 1.5_

- [x] 3.3 クライアントメッセージ処理と文字起こし配信統合
  - クライアントからの `suggest_now`（即時AI提案リクエスト）メッセージを処理し、AutoSuggestionTriggerに転送する
  - クライアントからの `ping` メッセージを処理する（キープアライブ応答）
  - クライアントからの `set_trigger_mode` メッセージを処理し、トリガーモード変更をAutoSuggestionTriggerに反映する
  - 未知のメッセージtypeは無視し、ログ出力のみ行う
  - RTMS Relayからの文字起こしHTTP POST受信時に、ConnectionManagerを経由して同一セッションの全WSクライアントに `transcript` メッセージをブロードキャストする
  - RTMS HTTP POST受信からWS配信完了まで3秒SLOを監視し、超過時はWARNINGログを出力する
  - _Requirements: 1.4, 2.1, 2.3_

- [x] 4. Backend — AutoSuggestionTrigger
- [x] 4.1 (P) 顧客発言カウントによる自動提案トリガー
  - セッションごとの顧客発言カウンタを管理し、新しい顧客発言の通知でインクリメントする
  - カウンタが閾値（デフォルト3件）に到達した時、非同期タスクでAI提案生成を開始する
  - 生成開始時に `status`（generating）メッセージをブロードキャストし、完了時に `suggestion` メッセージを配信する
  - 提案生成完了時にカウンタをリセットし、生成結果をセッションのAI提案履歴に記録する
  - 二重トリガー防止フラグにより、生成中の再トリガーを抑止する
  - _Requirements: 5.1, 5.2, 5.5_

- [x] 4.2 (P) トリガーモード切替と手動・時間間隔モード
  - 3つのトリガーモード（手動 / 顧客発言N件 / 時間間隔）の管理と切替を実装する
  - 手動モード: `suggest_now` メッセージ受信時のみAI提案を生成する
  - 顧客発言N件モード: 閾値を1〜10件の範囲で設定可能にする
  - 時間間隔モード: 1分/5分/10分の間隔でバックグラウンドタスクとして定期的にAI提案を生成する
  - モード切替時に既存のバックグラウンドタスク（時間間隔モード用）を適切にキャンセルする
  - _Requirements: 5.6_

- [x] 4.3 (P) Claude APIタイムアウト・レート制限ハンドリング
  - Claude API呼び出しに30秒のタイムアウトを設定し、超過時はタイムアウトエラーをWSで通知する
  - Claude APIが429（レート制限）を返した場合、60秒間の提案生成を抑止し、フロントエンドに `status`（rate_limited, retry_after: 60）を送信する
  - Claude API 5xxエラー時は `error` メッセージをブロードキャストし、次のトリガーで再試行可能とする
  - _Requirements: 5.7, 5.8, 10.2_

- [x] 5. Backend — 話者識別強化・RTMS状態監視・ヘルスチェック
- [x] 5.1 (P) 参加者登録テーブルの実装と話者役割解決API
  - 既存の `POST /session/{id}/participants` エンドポイントを拡張し、participant_uuid・表示名・役割のマッピングをセッションの参加者テーブルに保存する（Source of Truth）。既に登録済みの participant_uuid は上書き更新する
  - participant_uuidで個別参加者を検索するAPIエンドポイント（`GET /session/{id}/participants/{participant_uuid}`）を追加する。未登録の場合は404を返す
  - participant_uuid基盤のマッピングにより、セッション途中で表示名が変更されても役割判定に影響しないことを保証する
  - _Requirements: 4.2, 4.7_

- [x] 5.2 (P) RTMS Relay側の優先順位付き話者判定と不確実性フラグ
  - RTMS Relay側に、文字起こし受信時にバックエンドの参加者API（`GET /session/{id}/participants/{participant_uuid}`）を参照するロジックを追加する（ローカルキャッシュ: セッション内1回取得後60秒TTL）
  - 判定優先順位を遵守する: ①バックエンド参加者登録 → ②環境変数マッチング → ③RTMSメタデータ → ④デフォルト「customer」
  - バックエンドへの転送データに `role_source` フィールドを追加する（値: `"registered"` / `"env_match"` / `"rtms_metadata"` / `"default"`）。フロントエンドはこのフィールドが `"default"` の場合に「未確定」ラベルを表示する
  - _Requirements: 4.1, 4.5_

- [x] 5.3 (P) RTMS未接続状態の検知と通知
  - RTMS Relayからの文字起こしHTTP POST受信時に、セッションの最終RTMS受信時刻を更新する
  - 定期チェックタスク（30秒間隔）で、アクティブセッションのRTMS接続状態を監視する
  - セッション作成後60秒経過してもRTMSデータを一度も受信していない場合、または最後の受信から120秒以上経過した場合に「未接続」と判定する
  - 未接続検知時は `status` メッセージ（component: rtms, state: disconnected）とガイダンスをブロードキャストする
  - RTMSデータ受信再開時は `status` メッセージ（component: rtms, state: streaming）をブロードキャストする
  - _Requirements: 10.3_

- [x] 5.4 (P) ヘルスチェックエンドポイントの拡張
  - 既存の `GET /health` レスポンスにアクティブセッション数とWebSocket接続数を追加する
  - 全WebSocket接続が切断されたセッションでもセッションデータを保持し続け、再接続時に履歴メッセージで状態復元可能にする
  - _Requirements: 10.4, 10.5_

- [x] 6. Frontend — WSClient（useWebSocketフック）
- [x] 6.1 (P) WebSocket接続管理フックの実装
  - session_idを引数とするReactカスタムフック `useWebSocket` を実装する
  - WebSocket接続の確立、メッセージ受信時のtype別コールバックルーティングを実装する
  - 切断時の自動再接続を実装する（最大5回、指数バックオフ: 1秒→2秒→4秒→8秒→16秒）
  - 20秒間隔でpingメッセージを送信して接続を維持する
  - 接続状態（connected / reconnecting / disconnected）と再接続試行回数を公開する
  - 全再接続失敗時はdisconnected状態に遷移し、手動再接続メソッドを提供する
  - 再接続時に前のWebSocketインスタンスを確実にcloseしてリーク防止する
  - _Requirements: 3.1, 3.2, 3.5, 3.6_

- [x] 7. Frontend — UIコンポーネント群
- [x] 7.1 2ペインレイアウトと会話ログ表示（TranscriptPane）
  - 画面を上部（会話ログ、スクロール可能）と下部（AI提案、固定）の2ペインレイアウトに再構成する
  - Zoom Appsサイドパネル（幅約340px）に最適化したレスポンシブレイアウトを実装する
  - WSClientの `onTranscript` / `onHistory` コールバックで発言を受信し、リアルタイムで会話ログに追加表示する
  - 営業の発言を青系、顧客の発言を緑系で色分けする。`role_source` が `"default"` の発言にはグレー系で「未確定」ラベルを付与して表示する（role自体はcustomerだが判定根拠が不確実であることを示す）
  - 複数営業担当者を個別に識別し、表示名付きで表示する
  - 新しい発言追加時に自動スクロールし、ユーザーが手動で上方向にスクロールした場合は自動スクロールを停止して「最新へ移動」ボタンを表示する
  - DOM表示を直近200件に制限し、超過分はDOMから除去してパフォーマンスを維持する
  - 既存のRTMS制御ボタン（開始/停止/一時停止/再開）を新しい2ペインレイアウト内に配置し、動作が維持されることを検証する
  - 開発モード（Zoom環境外）の手動入力フォーム（DevInputForm）を新レイアウトに統合し、WebSocket経由の配信パスでも正常に動作することを検証する
  - _Requirements: 2.2, 2.4, 4.3, 4.4, 4.6, 8.1, 8.2, 8.3, 8.5, 8.6, 8.7_

- [x] 7.2 (P) AI提案表示・エラー通知・トリガーモード切替（SuggestionPane + TriggerModeSelector）
  - WSClientの `onSuggestion` コールバックで提案データを受信し、提案エリアに即座に反映する
  - 最新の提案をハイライト表示し、検出属性（バッジ）、現在フェーズ、心理シグナル、具体的アクション（カード形式）を表示する
  - AI生成中は `status` メッセージ（component: ai, state: generating）からローディングインジケータを表示する
  - Claude APIエラー時は `error` メッセージを提案エリア内にインラインで通知表示する（タイムアウト、5xxエラー等の種別をユーザーに分かる形で表示）
  - レート制限時は `status` メッセージ（component: ai, state: rate_limited, retry_after）から残り秒数付きの抑止中表示を行い、解除後に自動的に通常表示に戻す
  - 提案エリア上部にトリガーモード切替ドロップダウンを配置する（手動 / 発言N件（1-10スライダー）/ 時間間隔（1/5/10分ラジオ））
  - 選択変更時にWebSocket経由で即座に `set_trigger_mode` メッセージをバックエンドに送信する
  - _Requirements: 5.4, 5.5, 5.6, 5.8, 8.1, 8.8, 10.2_

- [x] 7.3 (P) ステータスバー（StatusBar）
  - 画面上部にWebSocket接続状態とRTMSストリーム状態を並列表示する（例: 「WS: 🟢接続中 | RTMS: 🟢配信中」）
  - WebSocket切断時にエラーメッセージと手動再接続ボタンを表示する
  - RTMS未接続時にガイダンステキスト（「RTMSが開始されていません。Webhook URLとZoomアプリ設定を確認してください」）を表示する
  - WSClientの `onStatus` コールバックでRTMS状態更新を受信し、表示を更新する
  - _Requirements: 3.3, 3.5, 8.4, 10.3_

- [x] 7.4 セッションライフサイクルのフロントエンド統合
  - Zoomミーティング参加検出時に、ミーティングUUIDから `zoom-{meeting_uuid}` 形式のsession_idを生成し、バックエンドにセッション作成リクエスト（`POST /session`）を送信する
  - セッション作成成功後にWebSocket接続を確立する
  - WebSocket初回接続時にHTTP 404（セッション未存在）を受けた場合、セッション作成をリトライしてから再接続する。HTTP 503（同時接続数超過）を受けた場合、「同時接続数の上限に達しました」のエラーメッセージを表示し、手動リトライボタンを提供する
  - バックエンドから `status`（`{component: "session", state: "ended"}`）メッセージを受信した場合、セッション終了UIに遷移し、WebSocket接続をcloseする（他クライアントからの終了通知への対応）
  - Zoomミーティング終了検出時にバックエンドにセッション終了通知（`POST /session/{id}/end`）を送信し、WebSocket接続をcloseする
  - 既存のポーリングベースの分析トリガーをWebSocketベースの自動トリガーに置き換える
  - _Requirements: 6.1, 6.4, 9.1, 9.6_

- [x] 8. Backend ユニット・結合テスト
- [x] 8.1 (P) ConnectionManagerのユニットテスト
  - 接続追加・削除が正しくグルーピングされること、ブロードキャストが全クライアントに届くことを検証する
  - 同時接続数10超過時に接続が拒否されることを検証する
  - 送信失敗クライアントが自動的にdisconnectされることを検証する
  - _Requirements: 1.1, 1.6, 9.6_

- [x] 8.2 (P) AutoSuggestionTriggerのユニットテスト
  - 顧客発言カウンタのインクリメント・閾値到達・リセットの動作を検証する
  - トリガーモード切替時に前モードのバックグラウンドタスクがキャンセルされることを検証する
  - レート制限中のトリガースキップと60秒後の自動解除を検証する
  - 二重トリガー防止フラグが生成中の再トリガーを正しく抑止することを検証する
  - cleanup_session()が全状態（カウンタ、フラグ、interval task）を確実に破棄することを検証する
  - _Requirements: 5.1, 5.6, 5.7, 5.8_

- [x] 8.3 (P) SessionManager拡張のユニットテスト
  - create_session の冪等性（既存セッションの再作成が安全に処理されること）を検証する
  - end_session で ended_at が設定され、cleanup_expired で ended_at 基準で正しく削除されることを検証する
  - 進行中セッション（ended_at未設定）がTTL削除対象外であることを検証する
  - last_rtms_received_at の更新と参照が正しく動作することを検証する
  - _Requirements: 6.1, 6.4, 6.6_

- [x] 8.4 Backend結合テスト
  - RTMS HTTP POST受信 → SessionManager turn追加 → ConnectionManager WebSocket transcript配信の一連フローを検証する
  - WebSocket接続確立 → history送信 → transcript受信 → suggest_now → suggestion受信のフローを検証する
  - Claude API 429レスポンス → rate_limited status → 60秒後解除のフローを検証する
  - セッション終了 → AutoSuggestionTrigger cleanup → TTL経過 → 自動削除のフローを検証する
  - _Requirements: 1.1, 2.1, 2.3, 2.5, 5.1, 5.8, 6.6_

- [x]* 8.5 (P) WSClient（useWebSocketフック）のユニットテスト
  - 接続状態遷移（connected → reconnecting → disconnected）が正しく管理されることを検証する
  - 指数バックオフ（1s→2s→4s→8s→16s）のタイミングが正しいことを検証する
  - 20秒間隔のping送信が動作することを検証する
  - 再接続時に前のWebSocketインスタンスがcloseされリークしないことを検証する
  - _Requirements: 3.1, 3.2, 3.6_

- [x] 9. E2E統合検証
- [x] 9.1 リアルタイム配信フルフローの統合テスト
  - RTMS HTTP POST → バックエンドturn追加 → WebSocket transcript配信 → フロントエンド表示の一連フローを検証する
  - WebSocket接続 → history送信 → transcript受信 → suggest_now → suggestion受信のフローを検証する
  - トリガーモード切替（手動→発言N件→時間間隔）の動作を検証する
  - Claude API 429レスポンス → rate_limited status → フロントエンドでの抑止中表示 → 60秒後解除の動作を検証する
  - _Requirements: 1.1, 1.2, 1.3, 2.1, 2.3, 5.1, 5.6, 5.8, 10.2_

- [x] 9.2 再接続とエラーハンドリングの統合テスト
  - WebSocket切断 → 自動再接続（指数バックオフ）→ 履歴復元の一連フローを検証する
  - 全再接続失敗 → エラー表示 → 手動再接続ボタンの動作を検証する
  - セッション作成 → RTMS未接続検知 → ガイダンス表示 → RTMS受信開始 → 正常表示の遷移を検証する
  - セッション終了 → AutoSuggestionTrigger状態クリーンアップ → TTL経過 → 自動削除の動作を検証する
  - Claude APIタイムアウト・5xxエラー → フロントエンド提案エリアにエラー通知表示の動作を検証する
  - _Requirements: 3.2, 3.4, 3.5, 6.4, 6.6, 10.2, 10.3, 10.5_

## Requirements Coverage

| Requirement | Task(s) | Status |
|-------------|---------|--------|
| 1.1 | 2.1, 3.1, 8.1, 9.1 | ✅ Covered |
| 1.2 | 2.1, 3.1, 9.1 | ✅ Covered |
| 1.3 | 2.1, 9.1 | ✅ Covered |
| 1.4 | 3.3 | ✅ Covered |
| 1.5 | 3.2 | ✅ Covered |
| 1.6 | 2.1, 8.1 | ✅ Covered |
| 2.1 | 3.3, 8.4, 9.1 | ✅ Covered |
| 2.2 | 7.1 | ✅ Covered |
| 2.3 | 3.3, 8.4, 9.1 | ✅ Covered |
| 2.4 | 7.1 | ✅ Covered |
| 2.5 | 1.2, 3.1, 8.4 | ✅ Covered |
| 3.1 | 6.1, 8.5 | ✅ Covered |
| 3.2 | 6.1, 8.5, 9.2 | ✅ Covered |
| 3.3 | 7.3 | ✅ Covered |
| 3.4 | 3.1, 9.2 | ✅ Covered |
| 3.5 | 6.1, 7.3, 9.2 | ✅ Covered |
| 3.6 | 6.1, 8.5 | ✅ Covered |
| 4.1 | 5.2 | ✅ Covered |
| 4.2 | 5.1 | ✅ Covered |
| 4.3 | 7.1 | ✅ Covered (role_source="default" → 未確定ラベル) |
| 4.4 | 7.1 | ✅ Covered |
| 4.5 | 5.2 | ✅ Covered (RTMS Relay判定優先順位②) |
| 4.6 | 7.1 | ✅ Covered |
| 4.7 | 5.1 | ✅ Covered |
| 5.1 | 4.1, 8.2, 8.4, 9.1 | ✅ Covered |
| 5.2 | 4.1 | ✅ Covered |
| 5.3 | — | ✅ Existing (ClaudeClient) |
| 5.4 | 7.2 | ✅ Covered |
| 5.5 | 4.1, 7.2 | ✅ Covered |
| 5.6 | 4.2, 7.2, 8.2, 9.1 | ✅ Covered |
| 5.7 | 4.3, 8.2 | ✅ Covered |
| 5.8 | 4.3, 7.2, 8.2, 9.1 | ✅ Covered |
| 6.1 | 1.1, 7.4, 8.3 | ✅ Covered |
| 6.2 | 1.1 | ✅ Covered |
| 6.3 | — | ✅ Existing (RTMS Relay) |
| 6.4 | 1.1, 1.2, 7.4, 8.3, 9.2 | ✅ Covered |
| 6.5 | 1.1 | ✅ Covered |
| 6.6 | 1.2, 8.3, 8.4, 9.2 | ✅ Covered |
| 7.1 | — | ✅ Existing (RTMS Relay) |
| 7.2 | — | ✅ Existing (RTMS Relay) |
| 7.3 | — | ✅ Existing (RTMS Relay) |
| 7.4 | — | ✅ Existing (RTMS Relay) |
| 7.5 | — | ✅ Existing (RTMS Relay) |
| 8.1 | 7.1 | ✅ Covered |
| 8.2 | 7.1 | ✅ Covered |
| 8.3 | 7.1 | ✅ Covered (新レイアウト統合検証) |
| 8.4 | 7.3 | ✅ Covered |
| 8.5 | 7.1 | ✅ Covered (新レイアウト統合検証) |
| 8.6 | 7.1 | ✅ Covered |
| 8.7 | 7.1 | ✅ Covered |
| 8.8 | 7.2 | ✅ Covered |
| 9.1 | 3.1, 7.4 | ✅ Covered (server拒否 + client UX) |
| 9.2 | — | ✅ Existing (HTTP API) |
| 9.3 | 2.2 | ✅ Covered |
| 9.4 | — | ✅ Existing (Render config) |
| 9.5 | — | ✅ Existing (HTTP middleware) |
| 9.6 | 2.2, 7.4, 8.1 | ✅ Covered (server制限 + client 503 UX) |
| 10.1 | — | ✅ Existing (RTMS Relay) |
| 10.2 | 4.3, 7.2, 9.1, 9.2 | ✅ Covered (Backend error送信 + Frontend通知表示) |
| 10.3 | 5.3, 7.3, 9.2 | ✅ Covered |
| 10.4 | 5.4 | ✅ Covered |
| 10.5 | 5.4, 9.2 | ✅ Covered |
