# 台股反彈地圖 Product R1

## 操作

使用私人交付頁下載 `REBOUND-MAP-PRODUCT-R1.html` 後，以支援本機檔案的瀏覽器開啟。單一 HTML 包含圖表、封存資料及驗證頁，無外部 CDN 或網路資料連線。檔案內含私人資料，請留在授權的私人目錄。

- 市場總覽分列已封存的最新市場資訊、完整研究原決策／晚到修訂，以及隔離驗算。
- 歷史地圖提供全期、一年、近三月和自訂交易日範圍。拖動圖表、雙指縮放或用方向及縮放按鈕調整範圍。點按圖面、拖曳日期滑桿或選擇回檔區間查詢。多選訊號的圓點採聯集，同日只畫一點。
- 歷史績效可選訊號及持有期，也可點熱力圖儲存格後展開事件清單。點選日期開啟同一筆歷史交易日詳情。
- 「資料與研究驗證」內嵌驗收包原有 Shadow UI 及 Daily Runtime 診斷頁。版本、收據、暖機及研究資格可在該區查閱。每日運行入口仍依 [Daily Runtime 操作說明](../DAILY_RUNTIME.md) 手動執行。

## 離線重建

使用 Python 3.12、標準函式庫與 Linux POSIX 環境，指定已核准 Daily Runtime 私人 ZIP、外部保存的 SHA256 及新的私人輸出路徑。所有輸入與輸出均置於 Git 工作樹外。

```sh
python3 -B research/rebound_history/product/render.py \
  "$PRODUCT_ORIGINAL" "$PRODUCT_ORIGINAL_SHA256" "$PRIVATE_HTML" --audit "$PRIVATE_AUDIT"
PRODUCT_ORIGINAL="$PRODUCT_ORIGINAL" PRODUCT_ORIGINAL_SHA256="$PRODUCT_ORIGINAL_SHA256" \
  python3 -B -W error -m unittest discover -s research/rebound_history/product -p 'test_product.py' -v
```

## 日期與統計定義

五年地圖採用 `results/input_series.csv` 的已核對交易日，暖機資料只供延續凍結指標。程式交叉核對封存原始 OHLC 和成交額，執行凍結 `indicators`、`signals`，沿用既有 `study.evaluate` 的缺口規則與既有 `study.excursion`。15 項訊號與 7 個持有期的既有比較欄位重算後逐欄比對 `results/comparison.csv`。收盤倍率、日內最高及最低都使用事件日收盤為分母。歷史期末不足的窗口標為未到期，跨資料缺口的窗口標為資料中斷。

回檔陰影是描述性分段。當日及前 19 個交易日的最高價為參照，收盤回檔達 7% 的第一天開啟區間，下一個回檔不足 7% 或中斷日前結束。每一天是否屬於區間只依當日或更早數值。區間最終截止日、報酬與最大有利／不利變動是事後結果，未回填為事件日的觀察資訊。

額外顯示的可比基準取相同研究期間、相同持有期、窗口有效且該訊號非 UNKNOWN 的所有日期，含觸發與未觸發日期。上漲為報酬嚴格大於 0，超額平均為事件平均減可比基準平均，單位百分點。封存的全市場基準另列。既有區塊檢定和 Holm 結果原樣核對，檢定對照使用未觸發日期。報酬分布以小於 −10、−10、−5、−2、0、2、5、10 為百分比級距界線，區間下限含、上限不含。重疊樣本保留原貌，並列不重疊窗口數。

市場資訊來自已保存 TWSE 11672 與 11555 報表的相同日期收盤，日報酬由實際變動點數與反算前收計算。完整研究觀察使用原始版本與其已驗收晚到修訂，市場資訊和隔離補證均具自己的資料日期及取得標示。
