# PR13 Daily Runtime 私人離線候選

入口全程讀本機。官方回應在一般許可下另行取得，或匯入已合法保存的原件。所有輸入、控制計畫與本機輸出均放在 Git 工作樹外。

```sh
python3 research/rebound_history/daily_runtime.py \
  "$PRIVATE_EVIDENCE" "$PINNED_PLAN" "$PLAN_SHA256" "$PRIVATE_RUNTIME"
```

以獨立管道保存 `PLAN_SHA256`。計畫 JSON 的 `schema_version` 是 1。必填欄位為 `mode`、`date`、`as_of_utc`、`decision_cutoff_utc`、`previous_release`、`calendar`、`imports`。第一版 `previous_release` 為 null，後續回合填入預期的 `CURRENT` 摘要。

- `ISOLATED_ONLY` 保存原件，驗證資格與資料日期，輸出診斷及已有資料的私人 UI。新轉接的資料列永遠只有候選資格。
- `REHEARSE_APPROVED_ENGINE` 另外需要 `engine` 的 `evidence_root`、`manifest`、`manifest_sha256`。沿用核准引擎原有的本機封存格式。晚到同日版本填 `previous_decision_sha256` 並沿用該日原截止。產出只屬私人演練。
- 可選的 `seed` 含 `directory` 與 `manifest_sha256`，載入已有的私人版本供畫面或演練使用。摘要來自相對檔名對逐檔 SHA256 的 canonical JSON。略過隱藏鎖檔與最外層 `manifest.json`。種子唯讀。
- `calendar` 指定同一個 ISO 交易日及狀態。附 `review` 與 `review_sha256` 綁定結構化覆核檔。舊式 `evidence` 與 `evidence_sha256` 僅供隔離診斷查閱。已封存的年度來源限制在該年維持人工審查。週末、休市、過期及未知日都會封鎖候選更新。

年度及單日覆核 JSON 均填 `schema_version: 1`、`reviewer`、`reviewed_at_utc`、`source`（原件相對路徑）、`source_sha256`、`source_url`、`acquired_at_utc`、`conclusion`。

- `kind: ANNUAL_CALENDAR` 用於已確認交易日和休市，`conclusion` 為 `CALENDAR_REVIEWED`。另填 `year`、`edition`、`valid_until_utc`。年度、查詢日、有效期限及休市列與固定 TWSE 年曆格式核對。年曆有效期限最晚為台北下一年元旦。
- `kind: SINGLE_SESSION` 的 `conclusion` 為 `TRADED`。另填確切 `date`、`dataset`、`format`。只接受 11755 或 11672 可解析的官方報表原件，原件須含當日市場資料，且收件與覆核在收盤後。單日覆核可另附 `annual_review` 與 `annual_review_sha256` 供成交額向量使用。年度限制仍保留人工審查。

## 來源格式

| 資料集 | JSON | CSV | 產製者及單位 |
|---|---|---|---|
| 11755 | OpenAPI `indicesReport/MI_5MINS_HIST` | `/indicesReport/MI_5MINS_HIST?response=open_data` | TWSE，發行量加權股價指數，點 |
| 11672 | OpenAPI `exchangeReport/FMTQIK` | `/exchangeReport/FMTQIK?response=open_data` | TWSE，集中市場股、元、筆、指數點 |
| 11555 | OpenAPI `exchangeReport/MI_INDEX` | `/exchangeReport/MI_INDEX?response=open_data` | TWSE，僅核對指定價格指數收盤 |
| 11680 | OpenAPI `exchangeReport/MI_MARGN` | `/exchangeReport/MI_MARGN?response=open_data&selectType=ALL` | TWSE，逐證券信用資料，僅供參照 |

歷史月份另接受 `MONTHLY_JSON`，來源限已核對的兩個 TWSE RWD 路徑：

- `https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?date=YYYYMMDD&response=json`
- `https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date=YYYYMMDD&response=json`

查詢日須與 JSON 報頭一致，每個交易日須位於該月。R1.1 已以保存的 2026 年 11 月 RWD HTTP 原件重驗；人工匯入用合成資料覆驗。歷史月份 CSV 尚無已核實的日期式路徑。已核准白名單內的普通 CSV 匯入規格沿用。

每列 `imports` 包含 `dataset`、`format`、`url`、`acquisition`、`recorded_at_utc` 及原件相對路徑 `body` 和 `body_sha256`。HTTP 收件另須 `receipt` 和 `receipt_sha256`。`CALENDAR_RESTRICTION` 採 `HTTP` 格式保存年度年曆限制回應。收件與匯入時間均帶時區。原本沒有的 HTTP 欄位由轉接報告標成 UNKNOWN。

`MANUAL_DOWNLOAD`、`TRANSCRIPTION`、`SCREENSHOT` 另記 `imported_by`，有實際下載時間時填 `downloaded_at_utc`。兩個轉錄類別只供隔離，`TRANSCRIPT` 與 `IMAGE` 格式僅接受已知的官方價量報表頁面。沒有 response 時用 `FAILED_REQUEST` 與 `error`，省略原件及收據。每次嘗試均保留。限制性回應維持待人工審查。相同 TWSE 的不同報表只計一個產製者。個股信用資料無市場融資金額映射。既有市場融資等式維持整數核對，差一仟元亦隔離。

## 成交額口徑與保存

可選的 `turnover_dates` 和 `turnover_vector` 明列前 20 個交易日及當日，依序保存每列的 `date`、`amount`、`receipt_sha256` 與 `scope`。Scope 包含 `market`、`block_trades`、`foreign_currency`、`unit`、`trade_types`。逐日可比須有 `edition`、`session_specific=true`、`scope_evidence` 與 `scope_evidence_sha256`。審查向量必須吻合從有效年度交易日曆導出的 21 日序列；跨年或缺少足夠年曆證據維持 UNVERIFIED。逐日原件及 HTTP 收據可透過 `imports` 提供，收據摘要連回實際封存檔。該列必須是日期式 11672 報表的最後一個交易日，且與查詢日一致。覆核 JSON 填 `schema_version: 1`、`kind: TURNOVER_SCOPE`、`conclusion: NOTES_APPLY_TO_SESSION`、`date`、`source_url`、`source_sha256`、`receipt_sha256`、`edition`、`scope`、`reviewer`、`reviewed_at_utc`。口徑值必須由原件明載的已驗證 TWSE 附註支持。無法核實的附註不構成 MATCH。轉錄記作 `evidence_kind=TRANSCRIPTION`，綁 `source` 與 `source_sha256`，其 HTTP 摘要為 null。MATCH、MISMATCH、UNVERIFIED 與凍結判定分欄。未填逐日口徑時，演練仍從原引擎暖機取出完整 21 列的金額及來源，口徑維持 UNVERIFIED。

`evidence` 保存原始位元與收據。`local-evidence` 依 SHA256 保存本機覆核及其綁定原件，供離線稽核。`diagnostics` 保存未入帳的結果，並可顯示上一份完整觀察。完整演練才會先寫研究版本、到期追蹤、HTML，再核對 manifest 並原子切換 `CURRENT`。待切換的同一代可安全重跑，舊版本及原決策保留，觀察日數按交易日去重。本機完整性及鎖定不具獨立保管或正式 PIT 資格。

## 驗證

```sh
python3 -W error -m unittest discover -s research/rebound_history -p 'test_*.py' -v
python3 -W error -m unittest discover -s research/rebound_history/shadow_ui -v
```

實際 Recovery 原件在私人驗收包重播。候選程式使用 Python 3.12 標準函式庫、IANA `Asia/Taipei` 時區與 POSIX 檔案鎖。正式 T0、PIT、OOS、獨立保管與新格式實際准入等待總控另行核准。
