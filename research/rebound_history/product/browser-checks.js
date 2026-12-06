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
  get("presets").querySelector("button").click();
  const canvas=get("chart");
  expect(canvas.width>0 && canvas.height>0,"canvas size");
  const drawn=canvas.getContext("2d").getImageData(0,0,canvas.width,canvas.height).data;
  expect(drawn.some((value,i)=>i%4===3 && value>0),"canvas content");
  fits();
  expect(performance.getEntriesByType("resource").every(r=>!/^https?:/.test(r.name)),"unexpected HTTP");
  return {width:innerWidth, sessions:data.rows.length, cells:data.comparison.length, signals:15, horizons:7};
})()
