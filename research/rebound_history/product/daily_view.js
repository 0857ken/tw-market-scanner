/* Optional product-only diagnostics. The frozen and research panels still use the baseline. */
(() => {
  if (!data.daily) return;
  const daily=data.daily,c=daily.candidate, trial=daily.simulation;
  const pane=element("details",null,"panel");
  pane.id="daily-candidate";
  const sum=element("summary","候選市場資訊與來源");
  const retained=element("p","市場 "+daily.market_date+" · 完整研究 "+daily.research_date+" · 版本更新 "+time(daily.updated_at));
  const freshness=element("p");
  const today=new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Taipei",dateStyle:"short"}).format(new Date());
  freshness.textContent=today>daily.market_date ?
    "封存市場日早於目前台北日曆日期。交易日缺件時沿用上次可用版。" : "資料為封存快照。";
  const reasons=element("p","研究阻擋 "+daily.reasons.join("、"),"muted");
  const list=element("ul",null,"rows");
  for(const [field,src] of Object.entries(c.sources)) {
    const names={price:"OHLC",turnover:"上市成交額",txf:"外資及陸資 TXF",margin:"市場融資"};
    const item=element("li",names[field]+" · "+c.date+" · "+time(src.received_at));
    const a=element("a"," 來源");a.href=src.url;a.rel="noreferrer";item.append(a);list.append(item);
  }
  const turnover=c.turnover==null?"UNKNOWN":num(c.turnover,0)+" 元 · 口徑 UNVERIFIED";
  const txf=c.foreign_futures_net_short==null?"UNKNOWN":num(c.foreign_futures_net_short,0)+" 口";
  const margin=c.margin_quote ? num(c.margin_quote.margin_today_thousand,0)+" 仟元"+(
    c.margin_quote.margin_identity_delta_thousand?" · 等式差 "+c.margin_quote.margin_identity_delta_thousand+" 仟元，已隔離":" · 候選隔離可用") : "UNKNOWN";
  const current=metrics([["候選收盤",num(c.close)],["上市成交額",turnover],["外資及陸資 TXF 淨空",txf],["官方列示融資",margin]]);
  const modes=Object.entries(trial.modes).map(([key,value])=>element("p",(key==="complete"?"完整可用欄位":"僅收盤")+
      " · 價位 "+value.levels.filter(v=>v[1]!=null).length+"/16 · 訊號 "+
      Object.values(value.result.states).filter(v=>v!=null).length+"/15"));
  const replay=element("div");
  replay.append(element("h3","候選價位梯覆驗 · SIMULATION_ONLY"),
    element("p",trial.reference_date+" 參考 · "+trial.date+" 候選 · KD 第 "+trial.candidate_kd_count+" 日"),
    ...modes,summary(trial.counts),element("p","量能數值結果與成交額口徑 UNVERIFIED 分列。正式樣本 0。"));
  const refLink=element("button","帶入僅收盤假設");
  refLink.onclick=()=>{
    const ref=$("lab-date");
    ref.value=trial.reference_date;ref.dispatchEvent(new Event("change",{bubbles:true}));
    const close=$("lab-close");close.value=c.close;close.dispatchEvent(new Event("input",{bubbles:true}));
    $("ladder-tab").click();$("lab").scrollIntoView();
  };
  replay.append(refLink);
  const revisions=element("details"),revList=element("ul",null,"rows");
  for(const row of data.extensions.filter(r=>r.margin_revision)) {
    const r=row.margin_revision;
    revList.append(element("li",r.previous_session+" · 原列 "+num(r.original_thousand,0)+" 仟元 · 次日 "+row.date+
      " 報表前日欄 "+num(r.next_report_previous_thousand,0)+" 仟元 · "+
      time(r.original_source.received_at)+"／"+time(r.revised_source.received_at)));
  }
  revisions.append(element("summary","跨日融資版本"),revList);
  pane.append(sum,retained,freshness,reasons,current,list,revisions,replay);
  $("market-status").after(pane);

  const n=daily.night;
  const historical=element("details",null,"panel");
  if(n.qualification==="HISTORICAL_SESSION_ONLY") {
    const href=element("a","TAIFEX 盤後報表");href.href=n.source;href.rel="noreferrer";
    historical.append(element("summary","歷史夜盤 · "+n.belongs_to+" 歸屬交易日"),
      element("p",n.trade_session+" · 取得 "+time(n.received_at)),
      element("p","歷史時段資料。最後一筆精確時間及行情傳輸延遲 UNKNOWN。"),href);
    for(const r of n.rows) historical.append(element("p",r[0]+" "+r[1]+" · 開 "+r[2]+" · 高 "+r[3]+
      " · 低 "+r[4]+" · 最後 "+r[5]+" · 量 "+r[8]+" 口"));
  } else {
    historical.append(element("summary","夜盤資料 · UNVERIFIED"),
      element("p","此版本缺少可核對的交易日或盤別證據。"));
  }
  pane.after(historical);

  const days=element("details");
  days.append(element("summary","60 日日曆／交易規劃"));
  const sessions=element("ul",null,"rows");
  for(const d of daily.event_days) sessions.append(element("li",d.date+" · "+d.status+" · "+d.session+" · "+d.reason));
  days.append(sessions);
  for(const missing of daily.event_missing) days.append(element("p",missing.issuer+" · "+missing.event+" · "+missing.reason));
  $("calendar-events").after(days);
})();
