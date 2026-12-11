/* One hypothetical session. Keep the frozen evaluator's comparisons and masks. */
"use strict";
const ScenarioTools = (() => {
  const deps = {
    seasonal_touch:"高、低、假設收盤；前 119 日收盤。重算 MA60 > MA120，且低 ≤ MA60 ≤ 高",
    margin_drop_2:"當日、前一交易日市場融資金額皆正；變動率 ≤ −2%",
    margin_drop5_5:"當日及前五交易日市場融資端點皆正；變動率 ≤ −5%",
    drawdown10:"當日高、收盤及前 19 日高；收盤距滾動 20 日高點 ≤ −10%",
    drawdown7:"當日高、收盤及前 19 日高；收盤距滾動 20 日高點 ≤ −7%",
    kd_k20:"當日高、低、收盤及前 8 日高低；原遞迴 K/D 種子；K ≤ 20",
    day_drop3:"當日與前一交易日收盤；變動率 ≤ −3%",
    high_turnover_fall:"當日成交額及前 20 日成交額均值；收盤下跌且成交額 > 1.4 倍",
    lower_wick:"開、低、收盤及前收；收盤下跌且下影線／前收 ≥ 1.2%",
    down4:"假設收盤及前 4 日收盤；連續 4 次收低",
    foreign_sell5:"當日和前 4 日同口徑外資現貨金額；連續 5 日為負",
    foreign_sell8:"當日和前 7 日同口徑外資現貨金額；連續 8 日為負",
    foreign_large_sell:"當日同口徑外資現貨金額 < −1,500 億元",
    foreign_turn_buy:"當日和前 2 日同口徑外資現貨金額；連兩賣後單日轉買",
    futures_short_high:"當日及前 60 日 TXF 外資及陸資未平倉淨空；當日嚴格高於前 60 日最高"
  };
  const known = (...values) => values.every(Number.isFinite);
  const when = (values, test) => known(...values) ? test(...values) : null;
  const between = (value, low, high) => (low==null||value>=low)&&(high==null||value<=high);

  function validate(raw) {
    const checked={};
    for(const key of ["close","open","high","low","turnover","margin","txf","cash"]) {
      const input=raw[key];
      if (input==null||String(input).trim()===""){checked[key]=null;continue;}
      if (!/^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$/.test(String(input).trim()))
        throw new Error("請輸入有限的十進位數值。");
      const value=Number(input);
      const magnitude=key==="turnover"?1e16:key==="txf"?1e8:1e7;
      if(!Number.isFinite(value)||Math.abs(value)>magnitude||
         (key==="txf"&&!Number.isInteger(value))||
         (key==="turnover"&&(!Number.isSafeInteger(value)||value<0))||
         (!["txf","cash","turnover"].includes(key)&&value<=0))
        throw new Error("請檢查欄位單位、數值範圍及正負。");
      checked[key]=value;
    }
    const {open,high,low,close}=checked;
    if((known(low,high)&&low>high) || [open,close].some(v=>
      (known(v,low)&&v<low)||(known(v,high)&&v>high))) throw new Error("OHLC 須符合低 ≤ 開、收 ≤ 高。");
    return checked;
  }

  function simulate(ref, raw) {
    const {close,open,high,low,turnover,margin,txf,cash}=validate(raw);
    const ma=Object.fromEntries([20,60,120].map(n=>[n,when([close,ref.rolling[n]],(c,s)=>(c+s)/n)]));
    const high20=when([high,ref.high19],Math.max);
    const dd=when([close,high20],(c,h)=>c/h-1);
    const change=when([close,ref.close],(c,p)=>c/p-1);
    const md1=when([margin,ref.margin1],(a,p)=>a/p-1),md5=when([margin,ref.margin5],(a,p)=>a/p-1);
    const kd=ref.kd&&known(high,low,close) ? (() => {
      const top=Math.max(ref.kd[2],high), floor=Math.min(ref.kd[3],low);
      const rsv=top>floor?100*(close-floor)/(top-floor):50;
      const k=(2*ref.kd[0]+rsv)/3;
      return [k,(2*ref.kd[1]+k)/3];
    })() : null;
    const streak=[...ref.prior_closes,close];
    const cashDays=[...ref.cash7,cash];
    const cashSell=n=>cashDays.length>=n ? when(cashDays.slice(-n),(...days)=>days.every(x=>x<0)) : null;
    const states={
      seasonal_touch:when([ma[60],ma[120],low,high],(a,b,l,h)=>a>b&&l<=a&&a<=h),
      margin_drop_2:when([md1],v=>v<=-.02),
      margin_drop5_5:when([md5],v=>v<=-.05),
      drawdown10:when([dd],v=>v<=-.1), drawdown7:when([dd],v=>v<=-.07),
      kd_k20:when([kd?.[0]],k=>k<=20),
      day_drop3:when([change],v=>v<=-.03),
      high_turnover_fall:ref.turnover20 ? when([close,ref.close,turnover,ref.turnover20],
        (c,p,t,a)=>c<p&&t>1.4*a) : null,
      lower_wick:when([open,close,low,ref.close],(o,c,l,p)=>(Math.min(o,c)-l)/p>=.012&&c<p),
      down4:streak.length===5 ? when(streak,(...values)=>values.slice(1).every((v,i)=>v<values[i])) : null,
      foreign_sell5:cashSell(5),foreign_sell8:cashSell(8),
      foreign_large_sell:when([cash],v=>v<-1500),
      foreign_turn_buy:cashDays.length>=3 ? when(cashDays.slice(-3),(a,b,c)=>a<0&&b<0&&c>0) : null,
      futures_short_high:when([txf,ref.txf60],(t,m)=>t>m)
    };
    return {mode:"SIMULATION_ONLY",close,ma,high20,dd,change,md1,md5,kd,states};
  }

  const combine = clauses => clauses.some(c=>c===false)?false:clauses.every(c=>c===true)?true:null;
  const either = clauses => clauses.some(c=>c===true)?true:clauses.every(c=>c===false)?false:null;
  function scenarios(result) {
    const {close,ma,dd,change,md1,md5,high20}=result;
    const boundary=when([high20],v=>[v*.9,v*.93]);
    return [
      {code:"A",name:"一般回檔",checks:[["回檔至少 7%、未達 10%",when([dd],v=>v<=-.07&&v>-.10)],
        ["收盤不低於 MA120",when([close,ma[120]],(v,m)=>v>=m)]],
       price:[boundary?.[0],boundary?.[1],ma[120]], invalid:"回檔離開區間，或收盤低於 MA120", watch:"下一筆高低收盤及 MA120"},
      {code:"B",name:"深度去槓桿",checks:[["回檔至少 10%",when([dd],v=>v<=-.10)],
        ["市場融資日降 2% 或五日降 5%",either([when([md1],v=>v<=-.02),when([md5],v=>v<=-.05)])]],
       price:[boundary?.[0]], invalid:"回檔不足 10%，或兩個融資門檻均未達",watch:"市場融資金額、TXF 淨空與成交額"},
      {code:"C",name:"反彈修復",checks:[["收盤不低於 MA20",when([close,ma[20]],(v,m)=>v>=m)],
        ["日漲跌為正",when([change],v=>v>0)]],
       price:[ma[20]], invalid:"收盤低於 MA20 或日漲跌不為正",watch:"後續收盤與量能"},
      {code:"D",name:"反彈失敗或續跌",checks:[["收盤低於 MA20",when([close,ma[20]],(v,m)=>v<m)],
        ["日漲跌為負",when([change],v=>v<0)]],
       price:[ma[20]], invalid:"收盤回到 MA20 或日漲跌不為負",watch:"後續收盤、回檔與籌碼"}
    ].map(s=>({...s,state:combine(s.checks.map(c=>c[1]))}));
  }

  function matches(rows, chips, filters) {
    let missing=0;
    const events=[];
    for(const [index,r] of rows.entries()) {
      if(r.date<filters.start||r.date>filters.end)continue;
      const checks=[];
      if(filters.low!=null||filters.high!=null)checks.push(when([r.drawdown20],v=>between(-100*v,filters.low,filters.high)));
      if(filters.ma)checks.push(when([r.close,r["ma"+filters.ma.n]],(a,b)=>filters.ma.above?a>=b:a<b));
      if(filters.signal!=null)checks.push(r.states[filters.signal]);
      const ch=chips[r.date];
      if(filters.margin!=null)checks.push(when([ch?.margin?.["5"]?.[1]],v=>v*100<=filters.margin));
      if(filters.txf!=null)checks.push(when([ch?.foreign_futures_net_short],v=>v>=filters.txf));
      if(filters.preset==="A")checks.push(when([r.drawdown20],v=>v<=-.07&&v>-.10),when([r.close,r.ma120],(a,b)=>a>=b));
      if(filters.preset==="B")checks.push(when([r.drawdown20],v=>v<=-.10),either(filters.chipSignals.map(i=>r.states[i])));
      if(filters.preset==="C")checks.push(when([r.close,r.ma20],(a,b)=>a>=b),when([r.day_return],v=>v>0));
      if(filters.preset==="D")checks.push(when([r.close,r.ma20],(a,b)=>a<b),when([r.day_return],v=>v<0));
      const verdict=combine(checks);
      if(verdict===true)events.push({index,date:r.date});
      if(verdict===null)missing++;
    }
    return {events,missing};
  }

  function outcomes(rows, events, horizon) {
    const values=[], losses=[];
    let previousExit="",overlap=0;
    for(const event of events) {
      const outcome=rows[event.index].ends[horizon];
      if(outcome.state!=="MATURED")continue;
      if(event.date<=previousExit)overlap++;
      previousExit=outcome.date>previousExit?outcome.date:previousExit;
      values.push(outcome.values[0]);losses.push(outcome.values[1]);
    }
    const count=values.length;
    const mean=count?values.reduce((a,b)=>a+b,0)/count:null;
    values.sort((a,b)=>a-b);
    const median=count?(values[Math.floor((count-1)/2)]+values[Math.floor(count/2)])/2:null;
    return {count,mean,median,worst:count?Math.min(...losses):null,overlap,unavailable:events.length-count};
  }

  function levels(ref,result) {
    const items=[
      ["參考日收盤",ref.close,"歷史固定"],
      ["前一筆最高",ref.previous?.high,"歷史固定"],["前一筆最低",ref.previous?.low,"歷史固定"],
      ["20 日最高",ref.range20?.[0],"歷史固定"],["20 日最低",ref.range20?.[1],"歷史固定"],
      ["固定高點回檔 7%",ref.range20?ref.range20[0]*.93:null,"歷史固定"],
      ["固定高點回檔 10%",ref.range20?ref.range20[0]*.90:null,"歷史固定"],
      ["日跌 3% 門檻",ref.close*.97,"相對參考日收盤"],
      ["假設回檔 7% 門檻",result.high20==null?null:result.high20*.93,"假設滾動 20 日高"],
      ["假設回檔 10% 門檻",result.high20==null?null:result.high20*.90,"假設滾動 20 日高"]
    ];
    for(const n of [20,60,120]) {
      items.push(["MA"+n,ref.fixed_ma[n],"歷史固定"]);
      items.push(["MA"+n,result.ma[n],"假設重新計算"]);
    }
    return items.sort((a,b)=>(b[1]??-Infinity)-(a[1]??-Infinity));
  }
  return {deps,validate,simulate,scenarios,matches,outcomes,levels};
})();
if (typeof module!=="undefined") module.exports=ScenarioTools;
