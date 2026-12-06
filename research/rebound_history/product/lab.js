/* UI for the independent, read-only scenario workspace. */
(() => {
  const tools=ScenarioTools, refs=data.lab.references, dates=Object.keys(refs);
  const labDate=$("lab-date"), price=$("lab-close"), slider=$("lab-slider");
  const advanced={open:["開盤","點"],high:["最高","點"],low:["最低","點"],turnover:["市場成交額","新臺幣元"],
    margin:["市場融資餘額","億元"],txf:["TXF 未平倉淨空","口，負值為淨多"],cash:["外資現貨淨額","億元"]};
  const labInputs={close:price};
  const status=val=>val==null?"UNKNOWN":val?"TRUE":"FALSE";
  const tone=val=>val==null?"unknown":val?"up":"";
  const outcomeNames={...trade};
  const parts=["ladder","scenario","analog"];
  function tab(key, focus=false) {
    parts.forEach(value=>{
      const active=value===key;
      $(value+"-tab").setAttribute("aria-selected",String(active));
      $(value+"-tab").tabIndex=active?0:-1;
      $(value+"-panel").hidden=!active;
    });
    $("lab-context").hidden=key==="analog";
    if (focus) $(key+"-tab").focus();
  }
  parts.forEach((part,i)=>{
    const button=$(part+"-tab");
    button.onclick=()=>tab(part);
    button.onkeydown=e=>{
      if(!["ArrowLeft","ArrowRight","Home","End"].includes(e.key))return;
      e.preventDefault();
      const target=e.key==="Home"?0:e.key==="End"?parts.length-1:
        (i+(e.key==="ArrowLeft"?parts.length-1:1))%parts.length;
      tab(parts[target],true);
    };
  });
  tab("ladder");
  for(const [key,[name,unit]] of Object.entries(advanced)) {
    const label=element("label",name+" · "+unit), input=element("input");
    input.id="lab-"+key;input.type="text";input.inputMode=key==="txf"?"numeric":"decimal";
    labInputs[key]=input;label.append(input);$("lab-advanced").append(label);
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
  function ladder(ref,result) {
    const header=element("div",null,"ladder-row");
    for(const caption of ["參考位","指數點","假設價距離"])header.append(element("span",caption));
    const entries=levels(ref,result).map(([name,value,kind])=>{
      const row=element("div",null,"ladder-row");
      const title=element("span",name);title.append(element("small",kind));
      const gap=value==null||result.close==null?null:result.close-value;
      row.append(title,element("span",value==null?"UNKNOWN":num(value)),
        element("span",gap==null?"—":(gap>0?"+":"")+num(gap)+" 點 · "+ratio(gap/value)));
      return row;
    });
    put($("ladder"),element("h3","價位由高至低"),header,...entries,
      element("p","距離＝假設收盤減參考價，再以各參考價為百分比基準。歷史價位是比較基準。","muted"));
  }
  function signals(result) {
    const vals=Object.values(result.states);
    const counts={TRUE:vals.filter(v=>v===true).length,FALSE:vals.filter(v=>v===false).length,UNKNOWN:vals.filter(v=>v==null).length};
    const list=element("ul",null,"rows");
    for(const key of keys) {
      const row=element("li");
      row.dataset.signal=key;row.dataset.state=status(result.states[key]);
      row.append(element("strong",data.labels[key]+" · "+status(result.states[key]),tone(result.states[key])),
                 element("div",tools.deps[key],"muted"));
      list.append(row);
    }
    const diagnostics=metrics([["假設日漲跌",ratio(result.change)],["假設滾動回檔",ratio(result.dd)],
      ["假設 K／D",result.kd?result.kd.map(v=>num(v,5)).join("／"):"UNKNOWN"]]);
    put($("lab-signals"),summary(counts),diagnostics,list);
  }
  function scenarioCards(result) {
    const grid=element("div",null,"scenario-grid");
    for(const card of tools.scenarios(result)) {
      const section=element("article",null,"scenario-card");
      const conditions=element("ul",null,"rows");
      for(const [name,val] of card.checks)conditions.append(element("li",name+" · "+status(val),tone(val)));
      const jump=element("button","查歷史類似案例");
      jump.onclick=()=>{ $("analog-preset").value=card.code;tab("analog",true);analogs(); };
      section.append(element("h3",card.code+" · "+card.name),
        element("p",status(card.state),tone(card.state)),conditions,
        element("p","參考位 "+card.price.map(v=>v==null?"UNKNOWN":num(v)).join("／")),
        element("p","失效條件："+card.invalid),element("p","後續觀察："+card.watch),jump);
      grid.append(section);
    }
    put($("scenario-cards"),grid);
  }
  function run() {
    const ref=refs[labDate.value];
    $("lab-error").textContent="";
    if(!ref) {
      $("lab-error").textContent="該日期沒有可用封存收盤，請選擇有效交易日。";
      for(const id of ["ladder","lab-signals","scenario-cards"]) put($(id));
      return;
    }
    let result;
    try { result=tools.simulate(ref,Object.fromEntries(Object.entries(labInputs).map(([k,input])=>[k,input.value]))); }
    catch(error) {
      $("lab-error").textContent=error.message;
      for(const id of ["ladder","lab-signals","scenario-cards"]) put($(id));
      return;
    }
    if(result.close!=null&&result.close>=Number(slider.min)&&result.close<=Number(slider.max))slider.value=result.close;
    const related=rows.find(r=>r.date===labDate.value);
    $("lab-date-context").textContent=labDate.value+" · "+rowLabel(related)+" · 前收 "+num(ref.close)+
      " 點。假設日僅代表下一筆連續交易，未指定正式交易日期。";
    ladder(ref,result);signals(result);scenarioCards(result);
  }
  function changeRef() {
    const ref=refs[labDate.value];
    if(ref) {
      price.value=ref.close;
      slider.min=String(Math.max(.01,Math.floor(ref.close*.65)));
      slider.max=String(Math.ceil(ref.close*1.35));
      slider.value=ref.close;
      for(const key of Object.keys(advanced))labInputs[key].value="";
    }
    run();
  }
  labDate.min=dates[0];labDate.max=dates.at(-1);labDate.value=dates.at(-1);labDate.onchange=changeRef;
  for(const input of Object.values(labInputs))input.oninput=run;
  slider.oninput=()=>{price.value=slider.value;run();};
  changeRef();

  const first=data.rows[0].date,last=data.rows.at(-1).date;
  for(const id of ["analog-start","analog-end"]) {
    $(id).min=first;$(id).max=last;$(id).value=id==="analog-start"?first:last;
  }
  $("analog-ma").append(option("","不限"));
  for(const n of [20,60,120]) for(const [label,on] of [["位於或高於",true],["低於",false]])
    $("analog-ma").append(option((on?"+":"-")+n,label+" MA"+n));
  $("analog-signal").append(option("","不限"));
  keys.forEach((key,i)=>$("analog-signal").append(option(i,data.labels[key])));
  for(const [i,h] of days.entries()) $("analog-horizon").append(option(i,h+" 個交易日"));

  function optional(id) {
    const val=$(id).value.trim();
    if(!val)return null;
    if(!/^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$/.test(val)||!Number.isFinite(Number(val)))
      throw new Error("請輸入有限的十進位數字。");
    return Number(val);
  }
  function analogs() {
    const target=$("analog-result");
    let filters;
    try {
      const ma=$("analog-ma").value,s=$("analog-signal").value;
      filters={start:$("analog-start").value,end:$("analog-end").value,low:optional("analog-low"),
        high:optional("analog-high"),margin:optional("analog-margin"),txf:optional("analog-txf"),
        ma:ma?{n:Number(ma.slice(1)),above:ma.startsWith("+")}:null,signal:s===""?null:Number(s),
        preset:$("analog-preset").value,chipSignals:["margin_drop_2","margin_drop5_5"].map(k=>keys.indexOf(k))};
      const {start,end,low,high,margin,txf}=filters;
      if(start<first||end>last||start>end||!start||!end||
         [low,high].some(v=>v!=null&&(v<0||v>100))||(low!=null&&high!=null&&low>high)||
         (margin!=null&&(margin< -100||Math.abs(margin)>1e6))||
         (txf!=null&&(!Number.isInteger(txf)||Math.abs(txf)>1e8)))
        throw new Error("請檢查日期、百分比區間或 TXF 口數整數。");
    }catch(error){put(target,element("p",error.message,"unknown"));return;}
    const {events,missing}=tools.matches(data.rows,data.chips,filters);
    put(target,element("p","符合 "+num(events.length,0)+" 日 · 因所需欄位不足未判定 "+num(missing,0)+" 日"),
      element("p","探索性描述。各持有期未扣費，重疊事件會共享未來行情。有效樣本少於 30 時標記小樣本。","muted"));
    if(!events.length){target.append(element("p","沒有符合條件的歷史案例。"));return;}
    const aggregate=element("div",null,"outcomes");
    days.forEach((h,i)=>{
      const s=tools.outcomes(data.rows,events,i), card=element("div",null,"metric");
      card.append(element("strong",h+" 日 · "+s.count+"/"+events.length),
        element("div","平均 "+percentage(s.mean)+" · 中位 "+percentage(s.median)),
        element("div","最大不利 "+percentage(s.worst)),
        element("small","期間相交 "+s.overlap+" · 未到期／缺件 "+s.unavailable+(s.count<30?" · 小樣本":"")));
      aggregate.append(card);
    });
    const list=element("ul",null,"rows lab-list"), h=Number($("analog-horizon").value);
    const pagination=element("div",null,"buttons"),
      prev=element("button","上一頁"), next=element("button","下一頁"), pageLabel=element("span");
    const pageSize=60;
    let page=0;
    function showPage() {
      const start=page*pageSize,endIndex=Math.min(start+pageSize,events.length);
      const items=[];
      for(const e of events.slice(start,endIndex)) {
        const r=data.rows[e.index], end=r.ends[h], item=element("li");
        const more=element("details"), label=element("summary",e.date+" · "+outcomeNames[end.state]+
          " · "+(end.values?percentage(end.values[0]):"—")+" · 回檔 "+ratio(r.drawdown20));
        const seven=element("div",null,"outcomes");
        for(const [i,c] of r.ends.entries())seven.append(element("div",days[i]+" 日 · "+outcomeNames[c.state]+
          (c.values?" · "+c.date+" · "+percentage(c.values[0])+" · 最大不利 "+percentage(c.values[1]):""),"metric"));
        more.append(label,seven);item.append(more);items.push(item);
      }
      put(list,...items);list.scrollTop=0;
      prev.disabled=page===0;next.disabled=endIndex===events.length;
      pageLabel.textContent=(start+1)+"–"+endIndex+"／"+events.length;
    }
    prev.onclick=()=>{page--;showPage();};
    next.onclick=()=>{page++;showPage();};
    pagination.append(prev,pageLabel,next);
    target.append(aggregate,list,pagination);showPage();
  }
  $("analog-run").onclick=analogs;$("analog-horizon").onchange=analogs;
  $("analog-result").textContent="設定條件後查詢。";

  const eventCalendar=data.lab.calendar,
    asOf=new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Taipei",dateStyle:"short"}).format(new Date(eventCalendar.as_of));
  const category=$("calendar-category"), date=$("calendar-date");
  category.append(option("","全部類別"));
  const sources=element("ul",null,"rows");
  for(const source of eventCalendar.availability) {
    category.append(option(source.category,source.title));
    const li=element("li",source.title+" · "+(source.status==="MISSING"?"缺合格官方原件":"有封存證據"));
    if(source.url){const link=element("a"," 官方來源");link.href=source.url;link.rel="noreferrer";li.append(link);}
    sources.append(li);
  }
  put($("calendar-sources"),sources);
  date.value=asOf;
  function calendarView() {
    const filtered=eventCalendar.entries.filter(e=>(!category.value||e.category===category.value)&&
      (!date.value||(e.taipei?.slice(0,10)??e.source_date)>=date.value));
    const list=element("ul",null,"rows lab-list");
    for(const event of filtered) {
      const item=element("li");
      const dateLabel=event.taipei?time(event.taipei):event.source_date+" · 時間未提供";
      const type=event.date_status==="OBSERVED_SESSION"?"封存交易日":event.date_status==="OFFICIAL_DATE"?"官方確認日期":"官方確認時間";
      item.append(element("strong",dateLabel+" · "+event.title),element("div",type+" · "+event.timezone+
        " · 公布／更新 "+(event.published_at?time(event.published_at):"未提供")+
        " · 取得 "+(event.retrieved_at?time(event.retrieved_at):"未提供"),"muted"));
      const link=element("a","來源");link.href=event.url;link.rel="noreferrer";item.append(link);list.append(item);
    }
    put($("calendar-events"),filtered.length?list:element("p","此範圍沒有已確認的封存事件。請查看來源與待補項目。"));
  }
  category.onchange=calendarView;date.onchange=calendarView;calendarView();
  const latest=data.observations.at(-1), q=latest.quote, m=data.market;
  const chipDay=field=>[...rows].reverse().find(r=>data.chips[r.date][field]!=null);
  const margin=chipDay("margin_100m"),txf=chipDay("foreign_futures_net_short");
  const next=eventCalendar.entries.find(e=>e.date_status!=="OBSERVED_SESSION"&&e.source_date>=asOf);
  const location=[20,60,120].map(n=>q["ma"+n]==null?"MA"+n+" UNKNOWN":
    (q.close>=q["ma"+n]?"位於或高於 ":"低於 ")+"MA"+n).join("、");
  const actual=latest.signals.filter(s=>s.state==="TRUE").map(s=>s.label);
  const guide=element("a","查看價位梯");guide.href="#lab";
  put($("daily-summary"),element("h2","封存市場觀察"),
    element("p",m.date+" 市場收盤 · 以 "+asOf+" 封存截止標示，沒有當日即時行情。"),
    element("p",latest.date+" 完整觀察 · 回檔 "+ratio(q.drawdown20)+" · 指數"+location+
      " · "+(latest.late_revision?"晚到修訂":"原決策")+"觸發 "+(actual.join("、")||"無")),
    element("p",(margin?margin.date+" 融資 "+num(data.chips[margin.date].margin_100m)+" 億元":"融資缺件")+" · "+
      (txf?txf.date+" TXF 淨空 "+num(data.chips[txf.date].foreign_futures_net_short)+" 口"+
        (txf.observation==="ISOLATED"?"（隔離組件）":""):"TXF 缺件")),
    element("p",latest.date+" 可觀察價位 MA20 "+num(q.ma20)+" 點 · "+m.date+" 僅有收盤與成交額。"),
    element("p","仍缺合格外資現貨。"+(next?"近期已確認："+next.source_date+" "+next.title+"。":"無近期已確認封存事件。")),
    guide);
})();
