(() => {
  const expect = (condition, description) => { if (!condition) throw new Error(description); };
  const get=id=>document.getElementById(id);
  const sealed=get("product-data").textContent;
  const data=JSON.parse(sealed);
  const fits=()=>expect(document.documentElement.scrollWidth <= innerWidth, "horizontal overflow");
  const emit=(e,kind)=>e.dispatchEvent(new Event(kind,{bubbles:true}));
  fits();
  expect(data.rows.length === Number(data.summary.audit_study.SESSION_TWO_OFFICIAL_REPORTS),"source row count");
  expect(get("market-status").textContent.includes(data.market.date),"market date");
  expect(get("isolated").textContent.includes(data.isolated.target_date),"isolated date");
  for(const [i,o] of data.observations.entries()) {
    get("observation").value=i; emit(get("observation"),"change");
    expect(get("observation-date").textContent.includes(o.date),"research date");
    const counts=get("current-signals").querySelectorAll(".summary-line span");
    ["TRUE","FALSE","UNKNOWN"].forEach((k,j)=>expect(counts[j].textContent.endsWith(" "+o.counts[k]),"state count"));
  }
  get("observation").value=0; emit(get("observation"),"change");
  expect(get("heatmap").querySelectorAll("button").length===105,"heatmap size");
  if (innerWidth===1440) {
    const keys=Object.keys(data.labels);
    let blanks=0;
    for(const [index,cell] of Array.from({length:105},(_,i)=>[i,data.comparison.find(c=>
        c.signal===keys[Math.floor(i/7)]&&c.horizon===data.horizons[i%7])])) {
      get("heatmap").querySelectorAll("button")[index].click();
      expect(get("stat-signal").value===cell.signal && Number(get("horizon").value)===cell.horizon,"cell selection");
      if (!cell.n) {
        blanks++;
        expect(get("distribution").textContent.includes("無有效到期樣本"),"missing cells stay unavailable");
      }
    }
    expect(blanks===data.comparison.filter(c=>!c.n).length,"empty cell count");
  }
  for(const button of get("presets").querySelectorAll("button")) {
    button.click(); fits();
    expect(get("start").value<=get("end").value,"preset date range");
  }
  const date=data.rows[20].date;
  get("start").value=date;get("end").value=date;get("apply-date").click();
  expect(get("event").textContent.includes(date),"custom date");
  expect(get("event").querySelectorAll(".rows li").length===15,"15 signals");
  expect(get("event").querySelector(".outcomes").children.length===7,"7 outcomes");
  get("zoom-out").click();
  expect(get("start").value<get("end").value,"zoom");
  get("no-signals").click();
  expect(get("filter-title").textContent.includes("0／15"),"clear filter");
  const inputs=get("map-signals").querySelectorAll("input");
  inputs[2].click(); inputs[4].click();
  expect(get("filter-title").textContent.includes("2／15"),"multiple filters");
  get("all-signals").click();
  for(const layer of get("layers").querySelectorAll("input")) { layer.click(); layer.click(); }
  get("episodes").value=0;emit(get("episodes"),"change");
  expect(get("event").textContent.includes("回檔起始日"),"episode selection");
  get("heatmap").querySelector("button").click();
  expect(get("horizon").value==="1","heatmap selects horizon");
  const dateLink=get("event-list").querySelector("a");
  if(dateLink){dateLink.click();expect(get("event").textContent.includes(dateLink.textContent),"performance event link");}
  get("research-range").click();
  expect(get("end").value===data.rows.at(-1).date,"frozen history preset");
  const only=data.market.date, iso=data.isolated.target_date;
  get("start").value=iso;get("end").value=only;get("apply-date").click();
  expect(get("event").textContent.includes(data.daily?"候選完整價量":"獨立收盤"),"date qualification");
  if(data.daily){
    expect(get("daily-candidate").textContent.includes("完整研究 "+data.daily.research_date),"dual version dates");
    expect(get("daily-candidate").textContent.includes("口徑 UNVERIFIED"),"turnover scope independent");
    expect(data.daily.event_days.length===60,"daily calendar coverage");
    const night=get("daily-candidate").nextElementSibling;
    expect(night.textContent.includes("2026-12-10 歸屬交易日") &&
      night.textContent.includes("TX 202612") && night.textContent.includes("歷史時段資料"),"bound historical night");
    expect(data.lab.calendar.entries.filter(e=>e.category==="TXF").every(e=>e.date_status==="UNVERIFIED"),
      "PDF events remain unverified");
    expect(get("daily-candidate").textContent.includes("KD 第 1441 日"),"KD continuation");
  }
  get("cursor").value=data.rows.length+data.extensions.findIndex(r=>r.date===iso);
  emit(get("cursor"),"input");
  expect(get("event").textContent.includes(data.daily?"候選完整價量":"價量缺口"),"price qualification");
  expect(get("txf-selection").textContent.includes(iso)&&get("txf-selection").textContent.includes("隔離"),"TXF date sync");
  expect(get("margin-selection").textContent.includes("差 1 仟元"),"market margin quarantine");
  expect(get("cash-status").textContent.includes("0／"),"cash coverage unavailable");
  get("presets").querySelector("button").click();
  const chip=get("txf-chart"), box=chip.getBoundingClientRect();
  chip.dispatchEvent(new MouseEvent("click",{clientX:box.left+box.width*.74,clientY:box.top+30}));
  expect(get("point").textContent.includes(get("txf-selection").textContent.slice(0,10)),"chip click updates price cursor");
  const paint=chip.getContext("2d").getImageData(0,0,chip.width,chip.height).data;
  expect(paint.some((v,i)=>i%4===3&&v>0),"TXF chart rendered");
  const canvas=get("chart");
  expect(canvas.width>0 && canvas.height>0,"canvas size");
  const drawn=canvas.getContext("2d").getImageData(0,0,canvas.width,canvas.height).data;
  expect(drawn.some((value,i)=>i%4===3 && value>0),"canvas content");
  fits();
  const labDate=get("lab-date");
  const lastDate=labDate.value, ref=data.lab.references[lastDate];
  expect(get("lab-signals").querySelectorAll("[data-state]").length===15,"15 lab signal states");
  expect(get("lab-signals").querySelector('[data-signal="kd_k20"]').dataset.state==="UNKNOWN","missing KD window");
  get("lab-close").value="-1";emit(get("lab-close"),"input");
  expect(get("lab-error").textContent.length>0,"invalid price visible");
  get("lab-close").value=String(ref.close);emit(get("lab-close"),"input");
  expect(!get("lab-error").textContent,"valid price restores");
  get("lab-slider").value=(ref.close*.98).toFixed(2);emit(get("lab-slider"),"input");
  expect(Number(get("lab-close").value)<ref.close,"slider sets assumed price");
  get("scenario-tab").click();fits();
  expect(get("scenario-cards").children[0].children.length===4,"scene count");
  get("scenario-cards").querySelector("button").click();fits();
  expect(get("analog-preset").value==="A","scene to analogy");
  get("analog-preset").value="";
  get("analog-low").value="100";get("analog-high").value="100";get("analog-run").click();
  expect(get("analog-result").textContent.includes("沒有符合條件"),"empty case");
  get("analog-low").value="";get("analog-high").value="";get("analog-run").click();
  expect(get("analog-result").querySelector(".outcomes").children.length===7,"seven analogy outcomes");
  const firstCase=get("analog-result").querySelector(".lab-list>li").textContent;
  expect(get("analog-result").textContent.includes("／"+data.rows.length),"full case count");
  get("analog-result").querySelector(".buttons button:last-child").click();
  expect(get("analog-result").querySelector(".lab-list>li").textContent!==firstCase,"case list pagination");
  get("ladder-tab").click();fits();
  get("calendar-category").value="FOMC";emit(get("calendar-category"),"change");
  expect(get("calendar-events").textContent.includes(data.daily?"暫定":"沒有已確認"),"calendar status");
  get("calendar-category").value="";emit(get("calendar-category"),"change");
  expect(get("calendar-events").textContent.includes("行憲紀念日"),"confirmed calendar item");
  expect(data.runtime.formal_samples===0,"formal status unchanged");
  expect(get("product-data").textContent===sealed,"sandbox never alters embedded evidence");
  expect(performance.getEntriesByType("resource").every(r=>!/^https?:/.test(r.name)),"unexpected HTTP");
  return {width:innerWidth, sessions:data.rows.length, cells:data.comparison.length, signals:15, horizons:7, extension:data.extensions.length, chipSync:true, lab:true, calendar:true};
})()
