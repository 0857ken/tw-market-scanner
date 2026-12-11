# R4-B 本機每日產品

R4-B 只接受私人目錄中已保存的來源，不執行網路請求。現有來源適配器接受 R4-A 的原件索引、計畫、原始回應／收據、候選事件資料與保留的觀察。日後使用新日期時，需提供同一受控來源的合格擷取資料、相應年度日曆、涵蓋基準後各交易日的價量、已釘選日計畫及符合實際時段的夜盤／事件檔。缺少交易日或來源受限時保留先前可用頁。新端點或新來源格式需先另行准入。

## 操作

下面操作使用 Python 3.12、Node.js 與 POSIX 檔案鎖。全部資料路徑位於 Git 工作樹外。首次初始化使用拆分前的 R4-A 原始 ZIP 和總控 SHA256。初始化輸出的 baseline digest 應由交接方獨立保留。更新前須記錄 CURRENT，首次沒有 CURRENT 時省略 `--previous`。

```sh
python3 -B research/rebound_history/product/product_daily.py init "$STORE" "$R4A_ZIP" "$R4A_SHA256" "$CAPTURE"
python3 -B research/rebound_history/product/product_daily.py update "$STORE" "$BASELINE" "$CAPTURE" "$PLAN" "$PLAN_SHA256"
python3 -B research/rebound_history/product/product_daily.py update "$STORE" "$BASELINE" "$CAPTURE" "$LATE_PLAN" "$LATE_SHA256" --previous "$EARLY_RELEASE"
python3 -B research/rebound_history/product/product_daily.py stage-display "$STORE" "$LATE_RELEASE" "$PRIVATE_DISPLAY"
```

新批次須另附獨立保存的擷取清單 SHA256，使用 `--capture-manifest-sha256`，原始 R4-A 批次預設使用初始化綁定的清單。

私人儲存庫保留封存包、固定資料、暖機種子、原始收據、三版本 manifest、日更診斷與歷代頁面。原始資料與生成產品有各自的雜湊，`CURRENT` 只指向人可檢視的產品版本。相同計畫重跑不新增顯示代。生成物只有在檔案、完整 manifest 與 CAS 檢查通過後才切換。日更過程的來源或候選不會寫入核准決策。回退僅切換同一研究基底的顯示版：

```sh
python3 -B research/rebound_history/product/product_daily.py rollback "$STORE" "$CURRENT_RELEASE" "$PREVIOUS_RELEASE"
```

源頭原始收據含私有輸入，託管候選只能使用 `stage-display` 建立的索引 HTML 目錄。其他 manifest、CSV、ZIP、原始收據、擷取計畫、帳本、私人路徑留在本機。HTML 仍含私人衍生數據。

## 發布候選

`private-hosting/` 的 Worker 對所有請求先驗 Cloudflare Access 簽章、issuer、audience、時效及允許身分，只有受保護的單一 HTML 路由有內容。匿名、失效或無設定時回 403。入口關閉 workers.dev 及版本預覽。配置供本機驗收，雲端實際資料與金額閘門未開啟。驗收的合成金鑰僅在測試程序記憶體產生。執行 `node --test research/rebound_history/product/private-hosting/test_worker.mjs` 回測拒絕路徑。

R4-C 前置操作集中於私人 ZIP 的 `R4-C-CHECKLIST.md`。

## R4-B.1 事件與夜盤證據

具名事件的確認狀態來自官方原件的欄位比對。TWSE 使用年度休市表的日期及名稱。BLS 對照發布表的參考月份、日期及美東時刻，再核對台北時間。Nintendo 僅採認 IR 行事曆的財報名稱及日本日期。TAIFEX 結算 PDF 尚缺可重播的定位與覆核紀錄，維持 `UNVERIFIED`。限制回應只證明存取狀態。正式公布／更新時間缺可對照欄位時留空。

夜盤須核對 TAIFEX 報表標頭的商品、時段、開盤日及歸屬交易日，原表中的契約列，以及原始取得時間與當時可用的官方規則。已核對的年度日曆也必須與次一交易日歸屬相符。證據缺件或不一致時，只顯示 `UNVERIFIED`。R4-A 重播的早版缺時段規則原件，晚版可確認該段歷史夜盤。

R4-B.1 驗收使用新的私人暫存 store 自原件重播，保留 R4-B 的 store 與版本原樣。既有 `CURRENT` 上的同截止版本受原有過期版本規則保護。
