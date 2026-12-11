"use strict";

const data = JSON.parse(document.getElementById("product-data").textContent);
const rows = [...data.rows, ...data.extensions], keys = Object.keys(data.labels), days = data.horizons;
const $ = id => document.getElementById(id);
const num = (value, digits = 2) => value == null ? "—" :
  Number(value).toLocaleString("zh-TW", {maximumFractionDigits: digits});
const percentage = value => value == null ? "—" : (value > 0 ? "+" : "") + num(value) + "%";
const win = value => value == null ? "—" : num(value) + "%";
const ratio = value => percentage(value == null ? null : 100 * value);
const time = value => value == null ? "—" :
  new Intl.DateTimeFormat("zh-TW", {timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "medium"})
    .format(new Date(value)) + "（台北）";
const statusLabels = {TRUE:"觸發", FALSE:"未觸發", UNKNOWN:"資料不足"};
const trade = {MATURED:"已到期", PENDING:"期末未到期", MISSING:"資料中斷"};
const shortLabels = ["盤中觸季線", "融資單日降", "融資五日降", "回檔 10%", "回檔 7%", "KD 低檔",
  "單日重挫", "放量下跌", "長下影", "連四跌", "外資連賣五日", "外資連賣八日", "外資大賣", "外資轉買", "期貨淨空新高"];

function element(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function put(parent, ...items) { parent.replaceChildren(...items); }
function option(value, label) { const o = element("option", label); o.value = value; return o; }
function metrics(items) {
  const group = element("dl", null, "metrics");
  for (const [name, value] of items) {
    const card = element("div", null, "metric");
    card.append(element("dt", name), element("dd", value));
    group.append(card);
  }
  return group;
}
function summary(counts) {
  const row = element("p", null, "summary-line");
  for (const [state, cls] of [["TRUE", "up"], ["FALSE", ""], ["UNKNOWN", "unknown"]]) {
    row.append(element("span", statusLabels[state] + " " + counts[state], cls));
  }
  return row;
}
function valueText(value) {
  if (value == null) return "—";
  if (Array.isArray(value)) return value.map(valueText).join("／");
  if (typeof value === "object") {
    return [["current", "當日"], ["prior60_max", "前60日最高"], ["excess", "超過"]]
      .map(([key, label]) => label + " " + valueText(value[key])).join("、");
  }
  return num(value, 5);
}
function market() {
  const m = data.market;
  put($("market-status"), element("h2", "最新封存市場資訊 · " + m.date),
    element("div", num(m.close) + "  " + ratio(m.day_return), "market-number"),
    element("p", m.amount==null ? "成交額 UNKNOWN · 價格先到" : "成交金額 " + num(m.amount / 1e8) + " 億元 · TWSE 兩份報表收盤核對"),
    element("p", "取得時間 " + m.received.map(time).join("、") + " · 市場資訊"));
  const variants = data.observations;
  for (const [i, version] of variants.entries()) {
    $("observation").append(option(i, version.late_revision ? "晚到修訂" : "原決策"));
  }
  function observation() {
    const o = variants[Number($("observation").value)], q = o.quote;
    const ma = [20, 60, 120].map(n => {
      const value = q["ma" + n];
      return ["MA" + n, value == null ? "—" : num(value) + " · 指數" + (q.close > value ? "在上" : q.close < value ? "在下" : "持平")];
    });
    const chip = (name, unit) => o.chips[name] == null ? "缺件" :
      num(o.chips[name].value) + unit + " · " + o.chips[name].date;
    $("observation-date").textContent = o.date + " · 最近取得 " + time(o.latest_receipt_utc) +
      " · 決策截止 " + time(o.decision_cutoff_utc);
    put($("metrics"), ...metrics([["指數", num(q.close)], ["日漲跌", ratio(q.day_return)],
      ["距 20 日高點", ratio(q.drawdown20)], ...ma, ["最近市場融資", chip("margin_100m", " 億元")],
      ["最近外資期貨淨空", chip("foreign_futures_net_short", " 口")]]).children);
    const list = element("ul", null, "rows");
    for (const s of o.signals.filter(s => s.state === "TRUE")) {
      list.append(element("li", s.label + " · " + s.threshold + " · 實際值 " + valueText(s.observed)));
    }
    if (!list.children.length) list.append(element("li", "當版沒有觸發訊號"));
    put($("current-signals"), summary(o.counts), list,
      element("p", "120 日暖機缺件：融資 " + (120 - o.warmup_coverage.margin) +
        " 日、外資現貨 " + (120 - o.warmup_coverage.cash) + " 日、期貨 " +
        (120 - o.warmup_coverage.futures) + " 日。", "muted"));
  }
  $("observation").addEventListener("change", observation);
  observation();
  const iso = data.isolated;
  put($("isolated"), element("p", iso.target_date + " · 隔離驗算 · 完整入帳 BLOCKED"),
    element("p", "隔離收盤 " + num(iso.ohlc[3]) + " · 覆核日 " + iso.received_review_date_taipei),
    summary(iso.counts), element("p", "該日缺合格價量原件，成交額口徑 " + iso.scope_full_20 + "。"));
}

const canvas = $("chart"), context = canvas.getContext("2d");
const layers = {close:["加權指數", "#173b49"], ma20:["MA20", "#258f73"], ma60:["MA60", "#8a6416"],
  ma120:["MA120", "#7053a1"], episodes:["回檔陰影", ""], signals:["訊號標記", ""]};
const visible = new Set(Object.keys(layers));
const active = new Set(keys.map((_, i) => i));
const bounds = {lo:0, hi:rows.length - 1};
let selected = data.rows.length-1, eventFrom = "交易日", hovered = null;
let chartScale;

function indexAt(day, direction) {
  let a = 0, b = rows.length;
  while (a < b) {
    const mid = Math.floor((a+b)/2);
    if (rows[mid].date < day || (direction < 0 && rows[mid].date === day)) a = mid + 1;
    else b = mid;
  }
  return direction < 0 ? a-1 : a;
}
function span(lo, hi, focus = selected) {
  const last = rows.length - 1, length = Math.min(last, Math.max(0, Math.round(hi - lo)));
  bounds.lo = Math.max(0, Math.min(last-length, Math.round(lo)));
  bounds.hi = bounds.lo + length;
  selected = Math.max(bounds.lo, Math.min(bounds.hi, focus));
  hovered = null;
  $("start").value = rows[bounds.lo].date;
  $("end").value = rows[bounds.hi].date;
  $("cursor").min = bounds.lo;
  $("cursor").max = bounds.hi;
  point(selected, true);
}
function zoom(factor, anchor = selected) {
  const width = bounds.hi - bounds.lo || 1;
  const next = Math.min(rows.length-1, Math.max(6, Math.round(width*factor)));
  const lo = anchor - (anchor-bounds.lo)*next/width;
  span(lo, lo+next);
}
function shift(amount) { span(bounds.lo + amount, bounds.hi + amount, selected + amount); }
const quoteLabels={LATE_ARCHIVE_OHLC:"已封存完整價量",RECOVERY_OHLC:"候選完整價量",
  RECOVERY_CLOSE_ONLY:"獨立收盤與成交額",CANDIDATE_OHLC:"候選完整價量",CANDIDATE_PRICE_ONLY:"候選價量缺件",MISSING:"價量缺口",UNCONFIRMED_CALENDAR:"交易日未核實"};
const observationLabels={COMPLETE_PRIVATE:"完整私人觀察",MARKET_ONLY:"市場行情",ISOLATED:"隔離驗算"};
function rowState(row,i) {
  if (row.states) return row.states[i];
  const state=row.observation_signals?.[keys[i]];
  return state==="TRUE" ? true : state==="FALSE" ? false : null;
}
function rowLabel(row) {
  return row.observation ? observationLabels[row.observation]+" · "+quoteLabels[row.price_status] : "五年凍結研究";
}
function point(index, commit = false) {
  if (commit) {
    selected = index;
    $("cursor").value = index;
    eventDetail();
    chipDetails(rows[index]);
  }
  const row = rows[index];
  const fields = ["收盤 " + num(row.close), "MA20 " + num(row.ma20), "MA60 " + num(row.ma60),
    "MA120 " + num(row.ma120), "回檔 " + ratio(row.drawdown20)];
  put($("point"), element("strong", row.date+" · "+rowLabel(row)), element("div", fields.join(" · "), "muted"));
  hovered = index;
  draw();
}
function plottedValues(row) {
  return Object.keys(layers).filter(key => (visible.has(key) ||
    (key==="close" && visible.has("signals") && active.size)) && Number.isFinite(row[key])).map(key => row[key]);
}
function draw() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  if (canvas.width !== Math.round(w*dpr) || canvas.height !== Math.round(h*dpr)) {
    canvas.width = Math.round(w*dpr); canvas.height = Math.round(h*dpr);
  }
  const c = context, left = w < 500 ? 49 : 63, right = w-12, top = 16, bottom = h-27;
  const samples = rows.slice(bounds.lo, bounds.hi+1);
  const hits=samples.filter(r=>keys.some((_,i)=>active.has(i)&&rowState(r,i)===true)).length;
  $("filter-title").textContent="篩選訊號 · "+active.size+"／"+keys.length+" · "+num(hits,0)+" 日觸發";
  const values = samples.flatMap(plottedValues);
  const fallback=samples.map(r=>r.close).filter(Number.isFinite);
  const scale=values.length ? values : fallback.length ? fallback : [0,1];
  const min=Math.min(...scale), max=Math.max(...scale);
  const pad = Math.max(1, (max-min)*.07);
  const x = i => left + (bounds.hi === bounds.lo ? .5 : (i-bounds.lo)/(bounds.hi-bounds.lo))*(right-left);
  const y = v => bottom-(v-min+pad)/(max-min+2*pad)*(bottom-top);
  chartScale = {left, right, x};
  c.setTransform(dpr,0,0,dpr,0,0); c.clearRect(0,0,w,h);
  c.font = "11px system-ui"; c.textBaseline = "middle";
  for (let i=0;i<=4;i++) {
    const level = min-pad+(max-min+2*pad)*i/4;
    c.strokeStyle="#e3eaea"; c.fillStyle="#45616b"; c.textAlign="right";
    c.beginPath(); c.moveTo(left,y(level)); c.lineTo(right,y(level)); c.stroke();
    c.fillText(num(level,0),left-6,y(level));
  }
  shadeExtension(c,x,left,right,top,bottom,samples);
  if (visible.has("episodes")) {
    c.fillStyle = "rgba(189,130,43,.17)";
    const half = (right-left)/(2*Math.max(1,bounds.hi-bounds.lo));
    for (const e of data.episodes.filter(e => e.end>=bounds.lo && e.start<=bounds.hi)) {
      const l = Math.max(left,x(e.start)-half), r = Math.min(right,x(e.end)+half);
      c.fillRect(l,top,Math.max(1,r-l),bottom-top);
    }
  }
  for (const key of ["close","ma20","ma60","ma120"].filter(key => visible.has(key))) {
    for (const extension of [false,true]) {
      c.strokeStyle = extension && key==="close" ? "#1d6da2" : layers[key][1];
      c.lineWidth = key==="close" ? 2 : 1.25;
      c.setLineDash(extension ? [4,3] : []);
      c.beginPath(); let previous = null;
      samples.forEach((r,j) => {
        if (r[key] == null || (r.price_status==="RECOVERY_CLOSE_ONLY" && key==="close")) { previous = null; return; }
        const p = [x(bounds.lo+j), y(r[key])];
        if (Boolean(r.observation)!==extension) {
          if (bounds.lo+j===data.rows.length-1 && extension) { c.moveTo(...p); previous=r.segment; }
          return;
        }
        if (previous !== r.segment) c.moveTo(...p); else c.lineTo(...p);
        previous = r.segment;
      });
      c.stroke(); c.setLineDash([]);
    }
    samples.forEach((r,j) => {
      if (r[key] == null || (samples.length!==1 && (key!=="close" ||
          (!r.price_status?.startsWith("RECOVERY"))))) return;
      c.beginPath(); c.arc(x(bounds.lo+j),y(r[key]),3.5,0,2*Math.PI);
      c.fillStyle="#fff";c.fill();c.strokeStyle=key==="close"?"#1d6da2":layers[key][1];c.stroke();
    });
  }
  if (visible.has("signals") && active.size) {
    c.fillStyle="#167c70"; c.beginPath();
    samples.forEach((r,j) => {
      if (r.close==null || !keys.some((_,i) => rowState(r,i) === true && active.has(i))) return;
      const px=x(bounds.lo+j), py=y(r.close);
      c.moveTo(px+2.4,py); c.arc(px,py,2.4,0,2*Math.PI);
    });
    c.fill();
  }
  if (hovered != null) {
    c.strokeStyle="#49616c"; c.lineWidth=1; c.setLineDash([4,4]); c.beginPath();
    c.moveTo(x(hovered),top); c.lineTo(x(hovered),bottom); c.stroke(); c.setLineDash([]);
  }
  drawChipPanels(samples);
  c.fillStyle="#45616b"; c.textAlign="left"; c.fillText(samples[0].date,left,bottom+15);
  if (samples.length>1) {
    c.textAlign="right"; c.fillText(samples.at(-1).date,right,bottom+15);
    if (w>420 && samples.length>4) {
      c.textAlign="center"; const mid=Math.floor((bounds.lo+bounds.hi)/2);
      c.fillText(rows[mid].date,x(mid),bottom+15);
    }
  }
}
function eventDetail() {
  const r = rows[selected];
  if (r.observation) {
    const trigger=keys.filter((_,i)=>rowState(r,i)===true).map(k=>data.labels[k]);
    put($("event"),element("strong",r.date+" · "+rowLabel(r)),
      metrics([["開盤",num(r.open)],["最高",num(r.high)],["最低",num(r.low)],["收盤",num(r.close)],
        ["距 20 日高點",ratio(r.drawdown20)],["成交金額",r.turnover==null?"—":num(r.turnover/1e8)+" 億元"]]),
      r.isolated_close!=null ? element("p","另有隔離轉錄收盤 "+num(r.isolated_close)+"，列於隔離驗算。","unknown") : "",
      element("p",r.observation_signals ? "完整觀察觸發："+(trigger.join("、")||"無") : "此日沒有核准完整觀察。"),
      element("p","五年研究持有期績效不適用於這筆後續行情。"));
    return;
  }
  const signals = element("ul", null, "rows");
  const stateLabel = state => statusLabels[state == null ? "UNKNOWN" : state ? "TRUE" : "FALSE"];
  keys.forEach((key,i) => signals.append(element("li", data.labels[key] + " · " + stateLabel(r.states[i]) + (r.states[i] === false ? "（該訊號績效不適用）" : ""),
    r.states[i] == null ? "unknown" : r.states[i] ? "up" : "")));
  const fold = element("details"); fold.append(element("summary", "全部 15 項訊號"), signals);
  const active = keys.filter((_,i) => r.states[i] === true).map(key => data.labels[key]);
  const exits = element("div", null, "outcomes");
  days.forEach((h,i) => {
    const e = r.ends[i], card = element("div", null, "metric");
    card.append(element("strong", h + " 日 · " + trade[e.state]), element("div", e.values ? e.date + " · " + percentage(e.values[0]) : "—"));
    if (e.values) card.append(element("small", "最大升跌 " + percentage(e.values[2]) + "／" + percentage(e.values[1])));
    exits.append(card);
  });
  const range = data.episodes.find(e => e.start <= selected && selected <= e.end);
  put($("event"), element("strong", r.date + " · " + eventFrom),
    range ? element("p", "回檔區間 " + rows[range.start].date + " 至 " + rows[range.end].date + " · " + range.status) : "",
    metrics([["開盤",num(r.open)],["最高",num(r.high)],["最低",num(r.low)],["收盤",num(r.close)],
      ["距 20 日高點",ratio(r.drawdown20)],["成交金額",num(r.turnover/1e8)+" 億元"]]),
    element("p", "觸發：" + (active.join("、") || "無")),
    fold, element("h3", "持有期結果"), exits,
    element("p", "指數日收盤至後續第 h 個已核對交易日收盤。最大升跌以事件次日起至退出日盤中高低價對事件收盤計算，升跌幅各以 0% 為界。歷史敘述／PIT 資格未驗證。", "muted"));
}

const pointers = new Map();
let gesture = null;
function eventIndex(client) {
  const px = client-canvas.getBoundingClientRect().left;
  const {left,right} = chartScale;
  return Math.round(bounds.lo + Math.min(1,Math.max(0,(px-left)/(right-left)))*(bounds.hi-bounds.lo));
}
function startGesture() {
  const pair = [...pointers.values()];
  gesture = {lo:bounds.lo, hi:bounds.hi, x:pair[0].x,
    distance:pair.length>1 ? Math.max(1,Math.hypot(pair[1].x-pair[0].x,pair[1].y-pair[0].y)) : null,
    moved:pair.length>1, selected};
}
canvas.addEventListener("pointerdown", e => {
  if (pointers.size>=2 || !chartScale) return;
  canvas.setPointerCapture(e.pointerId);
  pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  startGesture();
});
canvas.addEventListener("pointermove", e => {
  if (!chartScale) return;
  if (!pointers.has(e.pointerId)) {
    if (!gesture && e.pointerType === "mouse") point(eventIndex(e.clientX));
    return;
  }
  pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  const pair = [...pointers.values()];
  const width = chartScale.right-chartScale.left, length=gesture.hi-gesture.lo;
  if (pair.length===2) {
    const distance = Math.max(1,Math.hypot(pair[1].x-pair[0].x,pair[1].y-pair[0].y));
    const next = Math.max(6,Math.min(rows.length-1,length*gesture.distance/distance));
    const center = gesture.lo + length/2;
    span(center-next/2,center+next/2);
  } else if (Math.abs(pair[0].x-gesture.x)>5 || gesture.moved) {
    gesture.moved = true;
    const amount=Math.round((gesture.x-pair[0].x)*length/width);
    span(gesture.lo+amount,gesture.hi+amount,gesture.selected+amount);
  }
});
function release(e, allowSelect) {
  if (!pointers.has(e.pointerId)) return;
  if (allowSelect && !gesture.moved && pointers.size===1) {
    const index = eventIndex(e.clientX);
    eventFrom = keys.some((_,i)=>rowState(rows[index],i)===true && active.has(i)) && visible.has("signals") ? "歷史訊號" : "交易日";
    point(index,true);
  }
  pointers.delete(e.pointerId);
  if (pointers.size) {
    startGesture();
    gesture.moved = true;
  } else gesture = null;
}
canvas.addEventListener("pointerup",e => release(e,true));
canvas.addEventListener("pointercancel",e => release(e,false));
canvas.addEventListener("pointerleave", () => { if (!gesture) point(selected); });
canvas.addEventListener("wheel",e => {
  if (!e.ctrlKey || !chartScale) return;
  e.preventDefault(); zoom(e.deltaY>0 ? 1.22 : .8,eventIndex(e.clientX));
},{passive:false});
new ResizeObserver(draw).observe(canvas);

function mapControls() {
  $("period").textContent = data.rows[0].date + " 至 " + data.rows.at(-1).date + " · 五年研究 " +
    num(data.rows.length,0) + " 日｜後續封存至 " + rows.at(-1).date;
  for (const control of [$("start"),$("end")]) {
    control.min = rows[0].date; control.max = rows.at(-1).date;
  }
  function filters() {
    for (const input of $("map-signals").querySelectorAll("input")) input.checked = active.has(Number(input.value));
    draw();
  }
  function checkbox(parent, key, name, checked, change) {
    const label = element("label"), input = element("input");
    input.type = "checkbox"; input.value = key; input.checked = checked;
    input.addEventListener("change",() => change(input.checked));
    const color=layers[key]?.[1];
    const caption=element("span",name,color&&parent===$("layers")?"layer-guide":"");
    if(color&&parent===$("layers")) caption.style.setProperty("--guide",color);
    label.append(input,caption); parent.append(label);
  }
  for (const [key,[name]] of Object.entries(layers)) {
    checkbox($("layers"),key,name,true,on => { if (on) visible.add(key); else visible.delete(key); draw(); });
  }
  keys.forEach((k,i) => checkbox($("map-signals"),i,data.labels[k],true,on => {
    if (on) active.add(i); else active.delete(i); filters();
  }));
  $("all-signals").onclick=() => { keys.forEach((_,i) => active.add(i)); filters(); };
  $("no-signals").onclick=() => { active.clear(); filters(); };
  $("episodes").append(option("","選擇回檔區間"));
  data.episodes.forEach((e,n) => $("episodes").append(option(n,rows[e.start].date+" – "+rows[e.end].date+" · "+e.status)));
  $("episodes").onchange=() => {
    if ($("episodes").value==="") return;
    const e=data.episodes[Number($("episodes").value)];
    eventFrom="回檔起始日"; span(e.start-10,e.end+10,e.start);
  };
  $("research-range").onclick=() => { eventFrom="交易日"; span(0,data.rows.length-1,data.rows.length-1); };
  for (const b of $("presets").querySelectorAll("button[data-months]")) {
    b.onclick=() => {
      const months = Number(b.dataset.months), end = new Date(rows.at(-1).date+"T00:00:00Z");
      const monthEnd = new Date(Date.UTC(end.getUTCFullYear(),end.getUTCMonth()-months+1,0)).getUTCDate();
      end.setUTCMonth(end.getUTCMonth()-months,Math.min(monthEnd,end.getUTCDate()));
      eventFrom="交易日";
      span(months ? indexAt(end.toISOString().slice(0,10),1) : 0,rows.length-1,rows.length-1);
      $("date-error").textContent="";
    };
  }
  $("apply-date").onclick=() => {
    const a=$("start").value,b=$("end").value;
    const lo=indexAt(a,1), hi=indexAt(b,-1);
    if (!a || !b || lo>hi || a<rows[0].date || b>rows.at(-1).date) {
      $("date-error").textContent="請選擇封存範圍內且含交易日的有效區間。"; return;
    }
    $("date-error").textContent="";
    eventFrom="交易日"; span(lo,hi,hi);
  };
  $("zoom-in").onclick=() => zoom(.65);
  $("zoom-out").onclick=() => zoom(1.55);
  $("pan-left").onclick=() => shift(-Math.max(1,Math.round((bounds.hi-bounds.lo)/4)));
  $("pan-right").onclick=() => shift(Math.max(1,Math.round((bounds.hi-bounds.lo)/4)));
  $("cursor").oninput=() => { eventFrom="交易日"; point(Number($("cursor").value),true); };
  filters(); span(0,rows.length-1,data.rows.length-1);
}

const chipPanels=[
  {id:"margin",field:"margin_100m",color:"#0a7669",unit:" 億元",signals:["margin_drop_2","margin_drop5_5"]},
  {id:"txf",field:"foreign_futures_net_short",color:"#6a4cab",unit:" 口",signals:["futures_short_high"]}
];
const chipPlots=new Map();
function shadeExtension(c,x,left,right,top,bottom,samples,price=true) {
  const half=(right-left)/(2*Math.max(1,bounds.hi-bounds.lo));
  const separation=data.rows.length;
  if (bounds.hi>=separation) {
    const strip=Math.max(left,x(separation)-half);
    c.fillStyle="rgba(29,109,162,.045)"; c.fillRect(strip,top,right-strip,bottom-top);
  }
  if (!price) return;
  samples.forEach((r,j)=>{
    if (!r.observation||r.close!=null) return;
    const middle=x(bounds.lo+j);
    c.fillStyle="rgba(180,50,49,.20)";
    c.fillRect(Math.max(left,middle-Math.max(1.5,half)),top,Math.max(2,Math.min(right-middle+half,half*2)),bottom-top);
  });
}
function chipTriggered(row,panel) {
  if (row.observation==="ISOLATED" && panel.id==="txf") return data.isolated.signals.some(
    s=>s.key==="futures_short_high" && s.state==="TRUE");
  return panel.signals.some(key=>rowState(row,keys.indexOf(key))===true);
}
function drawChipPanels(samples) {
  for (const panel of chipPanels) {
    const plane=$(panel.id+"-chart"), w=plane.clientWidth, h=plane.clientHeight;
    if (!w||!h) continue;
    const dpr=Math.min(devicePixelRatio||1,2), c=plane.getContext("2d");
    if (plane.width!==Math.round(w*dpr)||plane.height!==Math.round(h*dpr)) {
      plane.width=Math.round(w*dpr);plane.height=Math.round(h*dpr);
    }
    const left=w<500?49:63, right=w-12, top=14, bottom=h-24;
    const x=i=>left+(bounds.hi===bounds.lo?.5:(i-bounds.lo)/(bounds.hi-bounds.lo))*(right-left);
    chipPlots.set(panel.id,{left,right});
    const values=samples.map(r=>data.chips[r.date][panel.field]).filter(Number.isFinite);
    c.setTransform(dpr,0,0,dpr,0,0);c.clearRect(0,0,w,h);
    c.font="11px system-ui";c.fillStyle="#45616b";c.textBaseline="middle";
    if (!values.length) {c.textAlign="left";c.fillText("此區間沒有合格資料",left,h/2);continue;}
    const min=Math.min(...values),max=Math.max(...values),pad=Math.max(1,(max-min)*.09);
    const y=value=>bottom-(value-min+pad)/(max-min+2*pad)*(bottom-top);
    shadeExtension(c,x,left,right,top,bottom,samples,false);
    if (visible.has("episodes")) {
      const half=(right-left)/(2*Math.max(1,bounds.hi-bounds.lo));
      c.fillStyle="rgba(189,130,43,.15)";
      for (const e of data.episodes.filter(e=>e.end>=bounds.lo&&e.start<=bounds.hi)) {
        const l=Math.max(left,x(e.start)-half);
        c.fillRect(l,top,Math.max(1,Math.min(right,x(e.end)+half)-l),bottom-top);
      }
    }
    c.textAlign="right";c.fillStyle="#45616b";
    for (const level of [...new Set([min,(min+max)/2,max,...(min<0&&max>0?[0]:[])])].sort((a,b)=>a-b)) {
      c.strokeStyle=level===0?"#739699":"#e0ebeb";c.lineWidth=1;
      c.beginPath();c.moveTo(left,y(level));c.lineTo(right,y(level));c.stroke();c.fillText(num(level,0),left-6,y(level));
    }
    c.beginPath();c.strokeStyle=panel.color;c.lineWidth=1.6;
    let previous=null;
    samples.forEach((r,j)=>{
      const value=data.chips[r.date][panel.field];
      if (value==null) {previous=null;return;}
      const segment=r.chip_segment??r.segment, p=[x(bounds.lo+j),y(value)];
      if (segment===previous) c.lineTo(...p); else c.moveTo(...p);
      previous=segment;
    });
    c.stroke();
    samples.forEach((r,j)=>{
      const value=data.chips[r.date][panel.field];
      if (value==null || (!chipTriggered(r,panel)&&samples.length!==1)) return;
      c.beginPath();c.arc(x(bounds.lo+j),y(value),3,0,2*Math.PI);
      c.fillStyle=r.observation==="ISOLATED"?"#a5681b":panel.color;c.fill();
    });
    if (hovered!=null) {
      c.strokeStyle="#49616c";c.setLineDash([4,4]);c.beginPath();
      c.moveTo(x(hovered),top);c.lineTo(x(hovered),bottom);c.stroke();c.setLineDash([]);
    }
    c.fillStyle="#45616b";c.textAlign="left";c.fillText(samples[0].date,left,bottom+14);
    if(samples.length>1){c.textAlign="right";c.fillText(samples.at(-1).date,right,bottom+14);}
  }
}
function shortChange(value,unit) {
  return value==null ? "UNKNOWN" : (value>0?"+":"")+num(value,5)+unit;
}
function chipDetails(row) {
  const record=data.chips[row.date], margin=record.margin, txf=record.txf;
  const amount=record.margin_100m, position=record.foreign_futures_net_short;
  const fchange=h=>txf[h]==null?"UNKNOWN":shortChange(txf[h]," 口");
  const mchange=h=>margin[h]==null?"UNKNOWN":shortChange(margin[h][0]," 億元")+" · "+ratio(margin[h][1]);
  const high=h=>margin["high"+h]==null?"UNKNOWN":num(margin["high"+h][0],5)+" 億 · 距高點 "+
    shortChange(margin["high"+h][1]," 億")+"／"+ratio(margin["high"+h][2]);
  $("margin-selection").textContent=row.date+" · "+(amount!=null?num(amount,5)+" 億元":
    record.margin_status==="QUARANTINED_ACCOUNTING_MISMATCH"?"融資等式差 1 仟元，維持隔離":"UNKNOWN · 餘額缺件");
  $("txf-selection").textContent=row.date+" · "+(position!=null?num(position)+" 口":
    "UNKNOWN · 部位缺件")+(row.observation==="ISOLATED"?" · 隔離核對部位":"");
  put($("margin-metrics"),metrics([["單日變化",mchange(1)],["五交易日變化",mchange(5)],
    ["20 日高點",high(20)],["60 日高點",high(60)]]));
  put($("txf-metrics"),metrics([["單日變化",fchange(1)],["五交易日變化",fchange(5)],
    ["前 60 日最高／最低",txf.prior60?num(txf.prior60[0])+"／"+num(txf.prior60[1])+" 口":"UNKNOWN"],
    ["距前 60 日最高",shortChange(txf.prior60?.[2]," 口")]]));
}
function chipControls() {
  const fields={margin_100m:"市場融資",foreign_futures_net_short:"外資 TXF",foreign_net_100m:"外資現貨",
    close:"收盤",open:"完整 OHLC",turnover:"成交額"};
  for (const panel of chipPanels) {
    const plane=$(panel.id+"-chart"), latest=[...rows].reverse().find(row=>data.chips[row.date][panel.field]!=null);
    if (latest) {
      const jump=element("button","查看 "+latest.date);
      jump.onclick=()=>{
        const index=indexAt(latest.date,1);
        eventFrom="交易日";span(index-30,index,index);
      };
      const cov=data.extension_audit.research[panel.field];
      put($(panel.id+"-latest"),"最新可得 "+num(data.chips[latest.date][panel.field],5)+panel.unit+
        (latest.observation==="ISOLATED"?" · 隔離組件 ":" "),jump,
        element("small"," 五年涵蓋 "+num(cov.available,0)+"／"+num(cov.total,0)+" 日"));
    }
    const select=(event,commit)=>{
      const plot=chipPlots.get(panel.id);
      if (!plot) return;
      const f=(event.clientX-plane.getBoundingClientRect().left-plot.left)/(plot.right-plot.left);
      const index=Math.round(bounds.lo+Math.max(0,Math.min(1,f))*(bounds.hi-bounds.lo));
      if (commit) eventFrom=chipTriggered(rows[index],panel)?"籌碼訊號":"交易日";
      point(index,commit);
    };
    plane.addEventListener("pointermove",event=>{if(event.pointerType==="mouse")select(event,false);});
    plane.addEventListener("pointerleave",()=>point(selected));
    plane.addEventListener("click",event=>select(event,true));
    new ResizeObserver(draw).observe(plane);
  }
  const audit=data.extension_audit;
  const c=audit.research.foreign_net_100m;
  $("cash-status").textContent="尚無符合凍結口徑的合格來源 · 五年研究 "+c.available+"／"+c.total+
    " 日，後續 "+audit.extension.foreign_net_100m.available+"／"+audit.extension.foreign_net_100m.total+" 日。";
  const list=element("ul",null,"rows");
  for (const [label,group] of [["五年研究",audit.research],["後續封存",audit.extension]]) {
    for (const [field,v] of Object.entries(group)) list.append(element("li",label+" · "+fields[field]+" "+
      v.available+"／"+v.total+" 日"+(v.first?" · "+v.first+" 至 "+v.last:" · 缺合格來源")));
  }
  const details=element("ul",null,"rows");
  for (const r of rows.slice(data.rows.length)) details.append(element("li",r.date+" · "+rowLabel(r)));
  put($("extension-audit"),list,details);
}

const cellBy = new Map(data.comparison.map(c => [c.signal+"/"+c.horizon,c]));
function bar(label,value,maximum,caption,other=false) {
  const row=element("div",null,"bar-row"), track=element("div",null,"bar-track");
  const fill=element("div",null,"fill"+(other?" baseline":""));
  fill.style.width=(maximum ? 100*(value??0)/maximum : 0)+"%";
  track.append(fill); row.append(element("span",label),track,element("span",caption));
  return row;
}
function heatmap(signal,horizon) {
  const heat=element("div",null,"heat"); heat.append(element("strong","訊號"));
  for (const h of days) heat.append(element("strong",h+" 日"));
  keys.forEach((k,i) => {
    heat.append(element("span",shortLabels[i],"heat-label"));
    for (const h of days) {
      const c=cellBy.get(k+"/"+h);
      const button=element("button",win(c.win_pct),c.n ? "" : "empty"); button.type="button";
      if (c.n) button.style.backgroundColor="hsl(162 42% "+(97-c.win_pct*.28)+"%)";
      button.title=data.labels[k]+"／"+h+" 日 · "+c.n+" 個有效事件";
      button.setAttribute("aria-label",button.title+" · "+win(c.win_pct));
      button.setAttribute("aria-current",String(k===signal && h===horizon));
      button.onclick=() => {
        $("stat-signal").value=k; $("horizon").value=h; stats(); $("stat-summary").scrollIntoView({block:"nearest"});
      };
      heat.append(button);
    }
  });
  put($("heatmap"),heat);
}
function distribution(values) {
  const cuts=[-10,-5,-2,0,2,5,10], labels=["低於 −10%","−10 至 −5%","−5 至 −2%","−2 至 0%",
    "0 至 2%","2 至 5%","5 至 10%","至少 10%"];
  if (!values.length) { put($("distribution"),element("p","本組無有效到期樣本。","muted")); return; }
  const counts=Array(8).fill(0);
  for (const value of values) {
    const bin=cuts.findIndex(edge => value<edge); counts[bin<0?7:bin]++;
  }
  put($("distribution"), ...counts.map((count,i)=>bar(labels[i],count,Math.max(...counts),String(count))),
    element("p","區間下限含、上限不含。橫條表示事件件數。","muted"));
}
function stats() {
  const k=$("stat-signal").value,h=Number($("horizon").value),c=cellBy.get(k+"/"+h),b=c.eligible_baseline;
  const prob=value => value==null ? "未檢定" : num(value,4);
  put($("stat-summary"), metrics([["觸發",num(c.triggers,0)],["有效到期",num(c.n,0)],
    ["未到期／中斷",num(c.censored_or_gap,0)],["不重疊有效窗",num(c.nonoverlap_n,0)],
    ["平均報酬",percentage(c.mean_pct)],["中位數",percentage(c.median_pct)],
    ["區塊檢定 p",prob(c.exploratory_block_p)],["Holm 105 組 q",prob(c.holm_105_q)]]),
    element("p","同訊號可計算的同一研究期間比較基準：" + b.n + " 個到期日，包含觸發與未觸發日，排除 UNKNOWN。平均 " +
      percentage(b.mean_pct) + " · 事件超額 " + (c.eligible_delta_pp==null ? "—" : num(c.eligible_delta_pp)+" 個百分點") + "。"),
    element("p","封存研究全市場基準：" + c.market_baseline_n + " 日，勝率 " + win(c.market_baseline_win_pct) +
      "，平均 " + percentage(c.market_baseline_mean_pct) + "。封存 p 值比較可觀測的未觸發日，Holm 以 105 組校正。","muted"));
  const comparison=data.comparison.filter(item => item.horizon===h);
  const wins=element("div");
  for (const [i,item] of comparison.entries())
    wins.append(bar(shortLabels[i],item.win_pct,100,win(item.win_pct)));
  wins.append(bar("選定訊號基準",b.win_pct,100,win(b.win_pct),true));
  put($("win-chart"),wins);
  const hi=days.indexOf(h), events=c.dates.map(i=>[i,rows[i]]);
  distribution(events.flatMap(([,r])=>r.ends[hi].values ? [r.ends[hi].values[0]] : []));
  const list=element("ul",null,"rows");
  for (const [i,r] of events) {
    const li=element("li"),link=element("a",r.date); link.href="#event"; link.onclick=() => {
      eventFrom="歷史訊號"; span(i-22,i+22,i);
    };
    const e=r.ends[hi];
    li.append(link,document.createTextNode(" · "+trade[e.state]+" · "+(e.values ? e.date+" · "+percentage(e.values[0]) : "—")));
    list.append(li);
  }
  const fold=element("details"); fold.append(element("summary","展開 "+events.length+" 個觸發日"),list);
  put($("event-list"),events.length ? fold : element("p","本訊號沒有封存觸發紀錄。無法判定的日子仍為 UNKNOWN。","muted"));
  heatmap(k,h);
}
for(const key of keys) $("stat-signal").append(option(key,data.labels[key]));
for(const h of days) $("horizon").append(option(h,h+" 個交易日"));
$("horizon").value=20;
$("stat-signal").onchange=stats; $("horizon").onchange=stats;
$("details").addEventListener("toggle",() => {
  if ($("details").open && !$("verification-frame").hasAttribute("srcdoc"))
    $("verification-frame").srcdoc=data.verification_html;
});
for(const [k,label] of [["runtime_sha256","Daily Runtime 驗收包"],["history_sha256","五年歷史封存"],["frozen_sha256","凍結規則封存"]]) {
  $("hashes").append(element("dt",label),element("dd",data.source[k]));
}
market(); chipControls(); mapControls(); stats();
