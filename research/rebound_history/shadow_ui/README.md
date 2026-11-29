# Shadow UI 私人離線觀察

在 Git 工作樹外保存已驗證的 SHADOW 輸入及輸出。單一 HTML 封裝樣式、互動程式與私人快照，使用支援 JavaScript 的本機瀏覽器開啟。輸出本身含私人行情與來源紀錄，保留在私有位置。

```sh
python3 research/rebound_history/shadow_ui/render.py \
  --decision "$ORIGINAL_VERSION_DIR" --decision "$LATE_VERSION_DIR" \
  --outcome "$ORIGINAL_OUTCOMES" --outcome "$LATE_OUTCOMES" \
  --turnover-receipt "$ORIGINAL_FMTQIK_RECEIPT_JSON" \
  --turnover-receipt "$LATE_FMTQIK_RECEIPT_JSON" \
  --blocked-receipt "$CALENDAR_307_RECEIPT_JSON" \
  --out "$PRIVATE_DIR/SHADOW.html"
```

每個決策目錄須有引擎的 `shadow.json`、`warmup.json`、`calendar.json`。兩份收據參數各自讀取同名 `.body` 檔。可以追加其他交易日、版本或結果。資料以交易日分組，以決策 SHA256 串接修訂與後續結果。當成交額的兩版收據有不同摘要、且原始備註無法核對時，介面會標示口徑待核對。介面時鐘使用台北時間。重現固定時間畫面時可加用 `--reference-at`。

```sh
python3 -W error -m unittest discover -s research/rebound_history/shadow_ui -v
SHADOW_PLAYWRIGHT=/path/to/playwright \
  SHADOW_CHROMIUM_PATH=/usr/bin/chromium \
  node research/rebound_history/shadow_ui/test_chromium.mjs "$PRIVATE_DIR/SHADOW.html" "$SCREENSHOT_DIR"
/usr/bin/python3 research/rebound_history/shadow_ui/check_webkit.py \
  "$PRIVATE_DIR/SHADOW.html" research/rebound_history/shadow_ui/browser-checks.js
```

Chromium 測試需 Playwright。WebKitGTK 測試需 Gtk 3、PyGObject、WebKit2 4.1 與 X 顯示環境。兩種測試皆檢查 320、375、390、430、768 和 1440 CSS px。WebKitGTK 的通過結果不代表 iPhone Safari 實機已驗證。
