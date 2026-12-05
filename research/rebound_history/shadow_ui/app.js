"use strict";
const data = JSON.parse(document.getElementById("shadow-data").textContent);
const byId = id => document.getElementById(id);
const days = Object.keys(data.dates);
const displayState = {TRUE: "TRUE · 觸發", FALSE: "FALSE · 未觸發", UNKNOWN: "UNKNOWN · 未知"};
const reason = {
  NOT_PUBLISHED_OR_NO_DATA: "未發布或官方回覆無資料",
  MISSING_SOURCE: "來源缺漏",
  MISSING_REQUIRED_WINDOW: "計算窗口資料缺漏",
  NO_APPROVED_SOURCE: "缺經核准的同口徑來源",
  ACCOUNTING_MISMATCH: "融資金額等式不合",
  QUARANTINED: "審查隔離",
  TIMEOUT: "收件逾時",
  HTTP_307: "HTTP 307 · 人工審查",
  SOURCE_RESTRICTION_MANUAL_REVIEW: "HTTP 307 · 人工審查",
  AVAILABLE: "有資料",
  ADOPTED_FILL: "採用新版本補齊",
  ADOPTED_REVISION: "採用新版本修訂",
  REVIEW_REQUIRED_QUARANTINE: "基準已隔離，待人工審查",
  REVIEW_REQUIRED_BASELINE_TIME: "基準時間未核對，待人工審查",
  SUPERSEDED: "有更新版本",
  BASELINE_OR_OLDER: "等於或早於基準收件",
  BASELINE_CONFIRMED: "數值與基準一致",
  UNAVAILABLE: "候選資料無法採用",
};
const sourceLabels = {calendar: "TWSE 休市年曆", ohlc: "指數 OHLC", turnover: "成交金額", futures: "TXF 外資淨空", margin: "融資", cash: "外資現貨"};
const fieldLabels = {
  open: "開盤", high: "最高", low: "最低", close: "收盤", turnover: "成交金額（元）",
  margin_100m: "融資餘額（億元）", margin_status: "融資狀態",
  foreign_net_100m: "外資現貨（億元）", foreign_futures_net_short: "TXF 外資淨空（口）",
};
const inputLabels = {
  seasonal_touch: ["最低", "最高", "MA60", "MA120"],
  margin_drop_2: ["當日融資", "前 1 日融資"],
  margin_drop5_5: ["當日融資", "前 5 日融資"],
  high_turnover_fall: ["昨收", "收盤", "當日成交額", "前 20 日均額"],
  lower_wick: ["開盤", "收盤", "最低", "昨收"],
  futures_short_high: {current: "當日（口）", prior60_max: "前 60 日最高（口）", excess: "差額（口）"},
  drawdown10: "回檔（%）", drawdown7: "回檔（%）", day_drop3: "漲跌（%）",
  kd_k20: "K 值", down4: "連跌日數",
};
const statuses = {
  PENDING: "未到期", BLOCKED_CALENDAR: "交易日曆待核對", BLOCKED_CLOSE: "雙源收盤待核對",
  MATURED_SHADOW_ONLY: "已到期 · 私人觀察",
};
const taipei = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const formatNumber = new Intl.NumberFormat("zh-TW", {maximumFractionDigits: 2});
let selectedFilter = "ALL";

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function row(label, value) {
  const group = node("div");
  group.append(node("dt", label), node("dd", value));
  return group;
}

function clock(value) {
  return value ? taipei.format(new Date(value)) : "—";
}

function raw(value) {
  if (value === undefined || value === null) return "—";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function statusLabel(value) {
  return reason[value] || value || "—";
}

function number(value, suffix = "", signed = false) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  return (signed && Number(value) > 0 ? "+" : "") + formatNumber.format(Number(value)) + suffix;
}

function selectedVersion() {
  return data.versions[byId("version").value];
}

function options(parent, records) {
  parent.replaceChildren(...records.map(([value, label]) => {
    const option = node("option", label);
    option.value = value;
    return option;
  }));
}

function populateVersions() {
  const keys = data.dates[byId("trading-day").value];
  options(byId("version"), keys.map(key => {
    const v = data.versions[key];
    const label = v.previous_decision_sha256 === null ? "原決策" : (v.late_revision ? "晚到修訂" : "修訂");
    return [key, label + " · " + clock(v.as_of_utc).slice(5, 10).replace("-", "/")];
  }));
}

function signal(v, key) {
  return v.signals.find(item => item.key === key);
}

function metrics(v) {
  const move = signal(v, "day_drop3").observed;
  const drop = signal(v, "drawdown10").observed;
  const specs = [
    ["加權指數", number(v.close), "收盤點數", v.close],
    ["日漲跌", number(move, "%", true), "相對前一交易日", move],
    ["20 日回檔", number(drop, "%", true), "相對近 20 日最高點", drop],
    ["成交金額", number(v.session.turnover), "新台幣元 · 保存值", v.session.turnover],
  ];
  byId("market-metrics").replaceChildren(...specs.map(([title, val, label, actual], i) => {
    const card = node("dl", undefined, "metric");
    const display = node("dd", val, i === 1 || i === 2 ? (actual < 0 ? "fall" : actual > 0 ? "rise" : "") : "");
    display.title = raw(actual);
    display.dataset.value = raw(actual);
    card.append(node("dt", title), display, node("small", label));
    return card;
  }));
}

function pageRestrictions() {
  const at = new Date(data.reference_at || new Date().toISOString());
  return data.blocked_receipts.filter(entry => new Date(entry.completed_at_utc) <= at);
}

function quality(v, parent) {
  const now = clock(data.reference_at || new Date().toISOString());
  const today = now.slice(0, 10);
  const older = v.date !== days[0];
  const latestFirst = data.dates[days[0]].slice().reverse().map(key => data.versions[key]);
  const latest = data.versions[data.dates[days[0]].at(-1)];
  const calendarState = latestFirst.find(item => item.calendar[today])?.calendar[today];
  let state, label, explanation;
  if (calendarState === "CLOSED" || (today > latest.date && today < latest.next_session)) {
    [state, label, explanation] = ["CLOSED", "休市", "休市日保留最近已存的交易日觀察。"];
  } else if (today > latest.next_session || (today === latest.next_session && now.slice(11, 19) >= "13:30:00")) {
    [state, label, explanation] = ["STALE", "資料過期", "後續交易日缺已核對的收盤觀察，等待更新。"];
  } else if (today >= latest.next_session) {
    [state, label, explanation] = ["WAITING", "等待更新", "等待下一交易日的雙來源收盤。"];
  } else {
    [state, label, explanation] = ["FRESH", "已存觀察", "顯示保存的交易日資料。"];
  }
  byId("market-state").dataset.state = state;
  byId("market-state").textContent = label;
  byId("freshness").textContent = (older ? "正在查看歷史交易日。 " : "") + explanation;
  byId("timing").replaceChildren(
    row("交易日", v.date), row("原決策截止", clock(v.decision_cutoff_utc)),
    row("補證時間", parent ? clock(v.as_of_utc) : "—"), row("最近收件", clock(v.latest_receipt_utc)),
    row("本版觀察時間", clock(v.as_of_utc)),
  );

  const alerts = [];
  let scopeDetails;
  const limited = v.restrictions.filter(r => r.scope === v.date);
  if (limited.length || ["HTTP_307", "SOURCE_RESTRICTION_MANUAL_REVIEW"].includes(v.margin_status)) {
    alerts.push("融資來源受阻。HTTP 307 維持人工審查。");
  } else if (v.margin_status !== "AVAILABLE") {
    alerts.push("融資來源狀態：" + statusLabel(v.margin_status) + "。");
  }
  if (pageRestrictions().length) alerts.push("TWSE 年曆更新受阻。HTTP 307 待人工審查，目前使用已存年曆。");
  if (v.cash_status !== "AVAILABLE") alerts.push("外資現貨：" + statusLabel(v.cash_status) + "。");
  if (parent) alerts.push(v.late_revision ? "晚到修訂只適用本版，原決策與交易日計數仍保留。" : "此版只更新私人觀察，原決策與交易日計數仍保留。");

  const prior = parent?.observed_sources.turnover;
  const current = v.observed_sources.turnover;
  if (prior && current && (prior.receipt_sha256 !== current.receipt_sha256 || v.session.turnover !== parent.session.turnover)) {
    const before = data.turnover_scopes[prior.receipt_sha256] || [];
    const after = data.turnover_scopes[current.receipt_sha256] || [];
    if (before.length && after.length) {
      const a = before.join(" "), b = after.join(" ");
      // Only label a confirmed difference where the original wording identifies
      // explicit inclusion and exclusion. Other editions remain unverified.
      const contrast = (exclude, include) =>
        (exclude.test(a) && include.test(b)) || (exclude.test(b) && include.test(a));
      const different = contrast(/不含鉅額/, /及鉅額交易/) ||
        contrast(/不加計外幣/, /換算後加入成交金額/);
      scopeDetails = node("details", undefined, "alert");
      scopeDetails.append(node("summary", different ? "成交額口徑不同 · 查看原始備註" :
        "成交額口徑待核對 · 查看原始備註"),
        node("p", "原版：" + before.join(" ")), node("p", "修訂版：" + after.join(" ")));
    } else {
      alerts.push("成交額口徑尚未確認一致。兩版來源及數值列於版本與來源。");
    }
  }
  byId("quality-alerts").replaceChildren(...alerts.map(value => node("p", value, "alert")));
  if (scopeDetails) byId("quality-alerts").append(scopeDetails);
}

function renderSignals(v) {
  const filtered = v.signals.filter(item => selectedFilter === "ALL" || item.state === selectedFilter);
  for (const button of byId("signal-filters").querySelectorAll("button")) {
    const state = button.dataset.filter;
    button.setAttribute("aria-pressed", String(state === selectedFilter));
    button.querySelector("b").textContent = state === "ALL" ? v.signals.length : v.counts[state];
  }
  byId("filter-summary").textContent = "顯示 " + filtered.length + " 項訊號";
  byId("signal-list").replaceChildren(...filtered.map(item => {
    const entry = node("article", undefined, "signal");
    entry.dataset.key = item.key;
    entry.dataset.state = item.state;
    entry.dataset.observed = JSON.stringify(item.observed);
    const head = node("div", undefined, "signal-head");
    const badge = node("span", displayState[item.state], "badge");
    badge.dataset.state = item.state;
    head.append(node("h3", item.label), badge);
    const observed = node("p", undefined, "observed");
    const labels = inputLabels[item.key];
    if (item.observed !== null && typeof item.observed === "object") {
      for (const [key, value] of Object.entries(item.observed)) {
        observed.append(node("span", (labels?.[key] || "輸入 " + (Number(key) + 1)) + " " + raw(value)));
      }
    } else {
      observed.append(node("span", (labels || "實際值") + " " + raw(item.observed)));
    }
    entry.append(head, node("p", "門檻 " + item.threshold, "subtle"), observed);
    if (item.reason) entry.append(node("p", statusLabel(item.reason), "subtle"));
    return entry;
  }));
}

function coverageAndOutcomes(v) {
  const titles = {prices: "價量", futures: "TXF", margin: "融資", cash: "外資現貨"};
  byId("coverage").replaceChildren(...Object.entries(titles).map(([key, label]) => {
    const count = v.warmup_coverage[key];
    const entry = node("li");
    const caption = node("div", undefined, "coverage-label");
    caption.append(node("span", label), node("b", count + " / 120"));
    const bar = node("progress");
    bar.max = 120;
    bar.value = count;
    bar.setAttribute("aria-label", label);
    entry.append(caption, bar);
    return entry;
  }));
  byId("outcome-asof").textContent = v.outcome_as_of_utc ? "核對至 " + clock(v.outcome_as_of_utc) : "本版尚無已核對的追蹤更新";
  byId("outcomes").replaceChildren(...v.outcomes.map(item => {
    const value = item.percent ?? item.value;
    const entry = node("li");
    const itemBody = node("span", statuses[item.status] || item.status);
    if (item.exit_session || value !== null && value !== undefined) {
      itemBody.append(node("small", (item.exit_session || "") + (value !== null && value !== undefined ? " · " + raw(value) + "%" : "")));
    }
    entry.append(node("b", "T+" + item.h), itemBody);
    return entry;
  }));
}

function comparison(v, parent) {
  if (!parent) return node("p", "原決策保存版", "subtle");
  const detail = node("details", undefined, "trace-detail");
  const rows = [];
  const fieldAudit = new Map(v.historical_revisions.map(x => [x.date + "/" + x.kind, x]));
  const originalRows = new Map(parent.warmup_rows.map(x => [x.date, x]));
  const kinds = {turnover: "turnover", open: "ohlc", high: "ohlc", low: "ohlc", close: "ohlc",
    margin_100m: "margin", margin_status: "margin", foreign_futures_net_short: "futures", foreign_net_100m: "cash"};
  for (const current of v.warmup_rows) {
    const prior = originalRows.get(current.date);
    if (!prior) continue;
    for (const [key, name] of Object.entries(fieldLabels)) {
      if (raw(prior[key]) === raw(current[key])) continue;
      const audit = fieldAudit.get(current.date + "/" + kinds[key]);
      rows.push([current.date + " " + name, raw(prior[key]), raw(current[key]),
        audit ? statusLabel(audit.status) + " · " + clock(audit.candidate_completed_at_utc) :
          key === "turnover" ? "同一交易日報表版本更新，請讀取統計備註" :
          key === "margin_100m" && prior[key] === null ? "收件後補齊原缺值" : "來源版本更新"]);
    }
  }
  for (const current of v.signals) {
    const prior = signal(parent, current.key);
    if (prior.state !== current.state || raw(prior.observed) !== raw(current.observed) || prior.reason !== current.reason) {
      const format = item => [displayState[item.state], raw(item.observed), item.reason ? statusLabel(item.reason) : null].filter(x => x).join(" · ");
      rows.push([current.label, format(prior), format(current), "依兩版原始判定比較"]);
    }
  }
  for (const key of Object.keys({...parent.observed_sources, ...v.observed_sources})) {
    const before = parent.observed_sources[key];
    const after = v.observed_sources[key];
    if (before?.receipt_sha256 === after?.receipt_sha256) continue;
    const describe = entry => entry ? clock(entry.completed_at_utc) + " · " + entry.receipt_sha256 : "—";
    rows.push([(sourceLabels[key] || key) + "來源版本", describe(before), describe(after),
      statusLabel(after?.status)]);
  }
  detail.open = true;
  detail.append(node("summary", "逐欄修訂比較 · " + rows.length + " 筆"));
  for (const [field, before, after, why] of rows) {
    const change = node("div", undefined, "diff-row");
    const values = node("dl", undefined, "diff-comparison");
    values.append(row("修訂前", before), row("修訂後", after));
    const rationale = node("dl");
    rationale.append(row("修訂原因", why));
    change.append(node("strong", field), values, rationale);
    detail.append(change);
  }
  return detail;
}

function sourceTrace(v, parent) {
  const signature = v.sha256;
  byId("version-summary").textContent = "共 " + days.length + " 個交易日，本日 " + data.dates[v.date].length + " 個版本。";
  byId("version-identifiers").replaceChildren(
    row("決策 SHA256", signature), row("前版 SHA256", v.previous_decision_sha256 || "—"),
    row("暖機 SHA256", v.warmup_sha256), row("到期追蹤 SHA256", v.outcome_sha256 || "—"),
  );
  byId("revision-fields").replaceChildren(comparison(v, parent));
  byId("source-list").replaceChildren(...Object.entries(v.observed_sources).map(([kind, item]) => {
    const entry = node("dl", undefined, "source-card");
    entry.append(row("來源", sourceLabels[kind] || kind), row("取得時間", clock(item.completed_at_utc)),
      row("HTTP 狀態", raw(item.http_status) + " · " + statusLabel(item.status)),
      row("保存 URL", item.url || "—"), row("有效 URL", item.effective_url || "—"),
      row("收據 SHA256", item.receipt_sha256 || "—"), row("原始內容 SHA256", item.body_sha256 || "—"));
    return entry;
  }));
  const restrictions = [...pageRestrictions(), ...v.restrictions];
  byId("restriction-count").textContent = "(" + restrictions.length + ")";
  byId("restriction-list").replaceChildren(...(restrictions.length ? restrictions.map(item => {
    const entry = node("dl", undefined, "source-card");
    entry.append(row("適用範圍", raw(item.scope)), row("狀態", "SOURCE_RESTRICTION_MANUAL_REVIEW"),
      row("取得時間", clock(item.completed_at_utc)), row("收據 SHA256", item.receipt_sha256));
    return entry;
  }) : [node("p", "本版無保存的 HTTP 307 收據。", "subtle")]));
}

function dailyContext() {
  const ctx = data.runtime_context;
  if (!ctx) return;
  byId("runtime-context").hidden = false;
  byId("runtime-timing").replaceChildren(
    row("市場資料核對日", ctx.target_date), row("最新完整研究觀察", ctx.research_date || "—"),
    row("本機核對時間", clock(ctx.as_of_utc)), row("交易日資格", ctx.calendar_status)
  );
  const warning = ctx.turnover_quality?.quality || "UNVERIFIED";
  const labels = {MATCH: "成交額口徑核對一致", MISMATCH: "成交額口徑不同",
    UNVERIFIED: "成交額口徑尚未確認一致"};
  const reasons = ctx.reasons.map(value => value === "NEW_DISTRIBUTIONS_NOT_ADMITTED"
    ? "新來源仍待核准，隔離數值未進入研究帳本" : value);
  byId("runtime-warnings").replaceChildren(...[...reasons, labels[warning]].map(
    value => node("p", value, "alert")));
  byId("runtime-sources").replaceChildren(...ctx.sources.map(entry => {
    const item = node("dl", undefined, "source-card");
    item.append(row("資料集", entry.dataset || "—"), row("報表最新日期", entry.last_data_date || "—"),
      row("取得時間", clock(entry.received_at)), row("狀態", statusLabel(entry.status)));
    return item;
  }));
}

function render() {
  const v = selectedVersion();
  const parent = v.previous_decision_sha256 ? data.versions[v.previous_decision_sha256] : null;
  byId("session-summary").textContent = v.date + " 收盤 · " +
    (parent ? (v.late_revision ? "晚到修訂" : "修訂版") : "原決策") + " · 正式樣本 0";
  metrics(v);
  quality(v, parent);
  renderSignals(v);
  coverageAndOutcomes(v);
  sourceTrace(v, parent);
}

options(byId("trading-day"), days.map(day => [day, day]));
populateVersions();
byId("trading-day").addEventListener("change", () => { populateVersions(); render(); });
byId("version").addEventListener("change", render);
byId("signal-filters").addEventListener("click", event => {
  const button = event.target.closest("button[data-filter]");
  if (button) {
    selectedFilter = button.dataset.filter;
    renderSignals(selectedVersion());
  }
});
render();
dailyContext();
