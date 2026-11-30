# tic 工程00：元動画前処理・品質ゲート (2026-11-30)

## 適用範囲
新しい主動画（複数可）の受領時、既存工程01の内部ロード・工程02の前に実行。既存工程01の人気Shorts原則を上書きしない。工程00内の修正・再検査はユーザー承認不要。既存工程02以降の承認、字幕ロック、08G、A/B、BGM、13A→13Bは維持する。
この仕様はユーザーが編集・表示除去する権限を持つ素材に適用。必要な帰属情報は別途保管し、許諾条件を守る。

## 確定仕様
- 元動画を全編確認し、音声・中国語画面文字を別々に原文、日本語訳、開始終了時刻付きで保存。聞取不能は明記し、捏造しない。無音／発話なしも明示する。
- 中国語字幕、タイトル、テロップ、抖音/TikTokロゴ、投稿者ID、移動透かし等は自然に除去。重要な安全注意は日本語に置換する。映像を破損するクロップ・黒塗り・大きなモザイクは禁止。
- 宣伝・誘導・不要黒画面を実測で切る。固定秒数で末尾を切らない。複数はアップロード順、明確な連番なら連番順。
- 原則元音声維持。長く連続する中国語ナレーションが主体なら、書き起こし後に音声トラックを削除する。短い会話、ASMR、調理音は残す。個別指定優先。
- 1080x1920、H.264/yuv420p、MP4、音声ありはAAC。9:16は構図保持。非9:16は横方向70–80%程度を保持し、被写体保護優先で調整。足りない領域は除去後の映像によるぼかし背景で補う。引き伸ばし禁止。
- 不要末尾を除去した連結本編が120秒以上、冒頭に完成品なし、末尾に完成品あり、のすべてを満たす場合のみ末尾15秒を冒頭に移動（コピーではない）。音声も移動。
- 175秒超は全体の必要最小限の倍速で175秒以下にする。音程維持、尺不足や不自然な高速化は検査で検出。元→加工後タイムスタンプ対応表を保存。後工程で構図・速度・順番を変えない。

## 品質ゲート
OCR・ロゴ検出・別方式の映像検査を全フレームで行い、実際のフレームIDとSHAを記録。ロゴ残存、字幕残存、ぼかし背景内の複製、警告欠落、修復跡、音声同期、構図、タイムライン、書き起こしの未完了を不合格とする。検出0件は検出精度100%を意味しない。
不合格→原因/座標/時刻を記録→別手法による修正→再出力→全編再検査。合格まで自動で再試行する。各実行の試行数・時間・費用は有限とし、継続不能ならBLOCKEDで保存し、同じ案件で再開する。未検査・エラー・判定不能はPASS禁止。最終出力も再検査する。
工程00合格したMP4のみMAIN_SOURCEとして登録し、工程02/09は同一SHAを使う。オリジナルは別保管。工程09は前処理後の元動画から字幕・音声を追加し、前処理を取り消さない。

## 現在の実装（このブランチ）
- `foodvideocreator/preprocess_gate.py`: 実際のフレーム数、全デコード、寸法、形式、尺、音声、SHA、独立アダプターの報告、再修正、再開。
- `foodvideocreator/preprocess_render.py`: タイムライン・15秒移動・速度・中央クロップ/ぼかし背景・音声・連結。実際の字幕/ロゴ除去はcleanerが担当。
- `fvc preprocess-import`: PASSのマスターのみ既存MAIN_SOURCEに登録。 `FVC_REQUIRE_PREPROCESS=1` でCLIの直接MAIN_SOURCE登録を禁止。
- 本番アダプター、アップロード起点の起動、全経路の強制ゲート、最終動画の独立意味検査、被写体追跡、実映像回帰テストは未完成。Mockを本番合格に使用しない。

## アダプターのJSON契約
標準入力JSON→標準出力JSON（ログはstderr）。失敗時は非ゼロ終了。
- FVC_PREPROCESS_ANALYZE: sources(path, sha256)から source_sha256（同順）、audio_expected(bool)、screen_text/list、speech/list、transcript_status、timeline/list、clips(list: start,end,retain_width,keep_audio)、opening_product、ending_product、fps を返す。字幕/発話の時刻・翻訳・判定証拠を含む。確認不能ならPASSを返さない。
- FVC_PREPROCESS_CLEAN: sources, analysis, history, work_dirを入力とし、除去済みの同一フレーム数・同一寸法・同一尺のクリップのパス clips と source_sha256 を返す。安全警告は日本語化。歴史的失敗を考慮し修正方法を変える。
- FVC_PREPROCESS_RENDER: python -m foodvideocreator.preprocess_render を指定できる（cleaner必須）。
- FVC_PREPROCESS_INSPECT: video、sha256、media（実測frames等）、sources、analysisから、sha256、coverage（ocr/logo/visualそれぞれ全実フレームID）、checks（preprocess_gate.CHECKS各PASS/FAIL）、findings（座標・時刻・問題・証拠）を返す。編集報告の転記は禁止。
- 実行例: `FVC_REQUIRE_PREPROCESS=1 fvc --db jobs/new/job.db --project new preprocess-import --job-dir jobs/new/preprocess --attempts 8 source.mp4`。先に案件初期化・本番アダプター設定が必要。失敗の場合同じjob-dirから再開可能。通常の工程02以降は既存の承認制。
- このブランチは本番完成ではない。実素材やAPIキーは公開リポジトリへ置かない。
