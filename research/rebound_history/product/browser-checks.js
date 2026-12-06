(() => {
  const expect = (condition, description) => { if (!condition) throw new Error(description); };
  const get=id=>document.getElementById(id);
  const data=JSON.parse(get("product-data").textContent);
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
  expect(get("event").textContent.includes("獨立收盤"),"close-only qualification");
  get("cursor").value=data.rows.length+data.extensions.findIndex(r=>r.date===iso);
  emit(get("cursor"),"input");
  expect(get("event").textContent.includes("價量缺口"),"price gap qualification");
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
  expect(performance.getEntriesByType("resource").every(r=>!/^https?:/.test(r.name)),"unexpected HTTP");
  return {width:innerWidth, sessions:data.rows.length, cells:data.comparison.length, signals:15, horizons:7, extension:data.extensions.length, chipSync:true};
})()
