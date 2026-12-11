# 私人 SHADOW 離線重播

此工具使用 `taiex-r36-private-shadow-v1`。每個交易日有固定觀察鍵，每次重播另存版本。正式樣本數維持零，PIT、OOS 與獨立保管維持 BLOCKED。

## 私人輸入

在 Git worktree 以外準備以下結構。保留原始檔與 SHA256，另存自己核對過的現有版次清單。

```text
evidence/
  base/history.zip
  base/frozen.zip
  raw/<version>.body
  raw/<version>.json
manifest.json
```

Manifest 的 `schema_version` 為 1，`mode` 為 `SHADOW_OBSERVATION_ONLY`，`study_id` 為上述識別碼。另有 `history_sha256`、`frozen_sha256` 與 `sources`。每一來源列保存 `kind`、`scope`、`member`（`raw/<version>`）及 `receipt_sha256`。從獨立留存的記錄提供 manifest、原研究歷史 ZIP 與原凍結規則 ZIP 的完整摘要。原始歷史 ZIP 必須保有凍結種子起點、原始月報、逐日交易日誌及暖機籌碼核對所需的原件。

| kind | scope | 輸入 |
|---|---|---|
| `ohlc`、`turnover` | ISO 查詢參照日期 | 核准 TWSE 路徑，受收件日期與月報參照日限制 |
| `margin` | ISO 交易日 | `MI_MARGN` 的 `selectType=MS` 市場彙總 |
| `futures` | 開始、結束 ISO 日期陣列 | TAIFEX 的單一年份 TXF CSV，採外資及陸資未平倉空減多 |
| `calendar` | 四位數年份字串 | TWSE 年度休市公告的 `date=YYYY0101` |
| `closure` | `date`、`url`、`body_sha256` | 經人工核對日期、內容與網址的 TWSE 臨時休市 PDF |

每份 HTTP 收據保留 `url`、`effective_url`、`status`、`started_at_utc`、`completed_at_utc`、`sha256` 與 `bytes`。接受既有臨時休市 PDF 取證格式。融資逾時記錄保留請求 URL 與兩個時間，`error` 為 `TIMEOUT`，`status`、`effective_url`、`sha256` 為 null，`bytes` 為 0。該版只有收據檔。HTTP 307 保留原始回應及收據。缺核准現貨來源時，四項訊號皆為 UNKNOWN。

## 操作

從 repo 執行以下指令。所有命令只讀本機來源資料。

```sh
python3 research/rebound_history/shadow.py \
  "$EVIDENCE" "$MANIFEST" "$MANIFEST_SHA256" \
  --as-of "$SESSION" --as-of-utc "$OBSERVATION_UTC" \
  --decision-cutoff-utc "$DECISION_CUTOFF_UTC" --out "$PRIVATE_OUT"

python3 research/rebound_history/shadow_retry.py \
  "$EVIDENCE" "$MANIFEST" "$MANIFEST_SHA256" \
  --session "$SESSION" --as-of-utc "$OBSERVATION_UTC"

python3 research/rebound_history/track.py \
  "$EVIDENCE" "$MANIFEST" "$MANIFEST_SHA256" "$SHADOW_JSON" "$SHADOW_SHA256" \
  --as-of "$OUTCOME_SESSION" --as-of-utc "$OUTCOME_UTC" --out "$PRIVATE_OUT"
```

首版輸出包括 `shadow.json`、可離線開啟的 `SHADOW.html`、`warmup.json`、`calendar.json`、已核對的 `evidence.json` 與逐檔 `SHA256SUMS`。KD 由原凍結程式從 2021-01-04 重播，120 日窗口起點前後的 K、D 皆保留供核對。

晚到或修訂使用新的 raw 檔名與 manifest。以 `--previous-decision-sha256` 指向前版，沿用原決策截止，提供較晚的觀察時間。輸出保留收件時間與逾截止旗標。舊版位元保留，以相同輸入重播會得到相同版本。報酬檔以決策摘要連結原觀察，按核對交易日與兩份收盤計算 1、3、5、10、20、40、60 個交易日結果。

暖機期間，融資與 TXF 的合格新收據可填補缺值或修訂既有值。程式以資料截止前、晚於基準收據的有效版本為候選，採用其中最新的值。人工隔離的融資日期與無法核對基準時間的資料需另行審查。若新舊值一致，保留基準來源。`warmup.json` 的 `historical_chip_revisions` 保留每筆候選的基準、候選及採用值、收件時間、收據摘要與採用或隔離原因。晚於原決策截止的收件，只能在之後的私人觀察版採用並標記。

人工補抓規劃最多三次（每日收盤後 19:30、21:00，以及次一核對交易日 08:30 的候選時段），單次建議逾時上限 12 秒。收到 HTTP 307 時，該交易日進入 `SOURCE_RESTRICTION_MANUAL_REVIEW`。重播或重啟時須保留原收據與完整追加清單。後續逾時、無資料或開盤截止均不會解除限制。開盤時間已過時另以 `window_expired` 標記。解除須另經人工核准，目前規劃器只讀取來源紀錄並回報候選時段。

## 總控驗收後的交付順序

1. 由總控重驗原包、候選 diff、逐檔摘要、離線回歸與資料隔離。
2. 若另行核准更新 Draft PR #13，僅將研究程式、文件與合成測試提交原分支，確認該 commit 的 GitHub Actions 全部通過。
3. 私人 HTML 留在既有私有資料夾，由獲授權人以本機瀏覽器開啟。若後續要擴大使用，由總控另外確認資料來源許可、執行環境與發布範圍。
