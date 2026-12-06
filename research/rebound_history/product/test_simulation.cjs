const assert=require("node:assert/strict");
const test=require("node:test");
const {simulate, validate, scenarios, matches, outcomes, deps}=require("./simulation.cjs");

const ref={close:100, rolling:{20:1800,60:5500,120:10500}, high19:100, prior_closes:[104,103,102,100],
  turnover20:100,margin1:100,margin5:100,txf60:200,cash7:[-1,-2,-3,-4,-5,-6,-7],kd:[30,45,130,75]};
test("close-only has 15 states but only price/close history predicates can resolve",()=>{
  const s=simulate(ref,{close:96});
  assert.equal(Object.keys(deps).length,15);
  assert.equal(s.mode,"SIMULATION_ONLY");assert.equal(s.states.day_drop3,true);assert.equal(s.states.down4,true);
  assert.equal(s.states.drawdown7,null);assert.equal(s.states.kd_k20,null);assert.equal(s.states.lower_wick,null);
  assert.equal(s.states.margin_drop_2,null);assert.equal(s.states.futures_short_high,null);
  assert.equal(s.states.foreign_sell5,null);
});
test("price, volume and futures thresholds retain frozen inclusive and strict comparisons",()=>{
  const on=simulate(ref,{close:92.99,high:100,low:90,open:95,turnover:140,txf:200,margin:97});
  assert.equal(on.states.drawdown7,true);assert.equal(on.states.drawdown10,false);
  assert.equal(on.states.futures_short_high,false);assert.equal(on.states.high_turnover_fall,false);
  assert.equal(on.states.margin_drop_2,true);
  const off=simulate(ref,{close:93.01,high:100,low:90,open:95,turnover:141,txf:201});
  assert.equal(off.states.drawdown7,false);assert.equal(off.states.futures_short_high,true);
  assert.equal(off.states.high_turnover_fall,true);
  for(const [c,state] of [[89.99,true],[90.01,false]]) {
    assert.equal(simulate(ref,{close:c,high:100}).states.drawdown10,state);
  }
  for(const [c,state] of [[96.99,true],[97.01,false]])assert.equal(simulate(ref,{close:c}).states.day_drop3,state);
});
test("rolling averages and recursive K and D use the new session",()=>{
  const s=simulate(ref,{close:95,high:140,low:85});
  assert.equal(s.ma[20],94.75);
  const k=(60+100*20/65)/3;
  assert.ok(Math.abs(s.kd[0]-k)<1e-12);assert.ok(Math.abs(s.kd[1]-(90+k)/3)<1e-12);
  const absent=simulate({...ref,kd:null,rolling:{}},{close:95,high:140,low:85});
  assert.equal(absent.kd,null);assert.equal(absent.ma[20],null);
});
test("validated fields distinguish zero, blank, invalid range and open-interest integers",()=>{
  assert.equal(validate({turnover:0}).turnover,0);
  assert.equal(validate({close:""}).close,null);
  assert.equal(validate({cash:-2,txf:-4}).txf,-4);
  for(const invalid of [{close:0},{close:Infinity},{close:"1e9"},{close:101,high:100},
     {open:80,low:90},{low:100,high:90},{turnover:-1},{txf:1.5},{margin:-2},{close:"   bad  "}])
    assert.throws(()=>validate(invalid));
});
test("cash windows remain unknown where observations are missing",()=>{
  const s=simulate(ref,{cash:-1501});
  assert.equal(s.states.foreign_sell8,true);assert.equal(s.states.foreign_large_sell,true);
  assert.equal(simulate({...ref,cash7:[]},{cash:-1500}).states.foreign_sell5,null);
  assert.equal(simulate(ref,{cash:-1500}).states.foreign_large_sell,false);
  assert.equal(simulate(ref,{cash:1}).states.foreign_turn_buy,true);
});
test("scene cards allow overlapping results and missing conditions",()=>{
  const unknown=scenarios(simulate(ref,{}));
  assert.ok(unknown.every(c=>c.state===null));
  const deep=scenarios(simulate(ref,{close:85,high:100,low:80,margin:93}));
  assert.equal(deep[1].state,true);assert.equal(deep[3].state,true);
});
test("cases do not touch outcomes for selection; stats mark unavailable and overlapping",()=>{
  const day=i=>"2024-01-0"+i;
  const base=[{date:day(1),drawdown20:-.08,states:[true]},{date:day(2),drawdown20:-.08,states:[true]},
    {date:day(3),drawdown20:null,states:[true]},{date:day(4),drawdown20:-.08,states:[false]}];
  for(const item of base) Object.defineProperty(item,"ends",{get(){throw Error("look-ahead");},configurable:true});
  const filters={start:day(1),end:day(4),low:7,high:9,signal:0};
  const selection=matches(base,{},filters);
  assert.deepEqual(selection.events.map(e=>e.date),[day(1),day(2)]);
  assert.equal(selection.missing,1);
  assert.equal(matches(base,{}, {...filters,low:11}).events.length,0);
  const rows=[{ends:[{state:"MATURED",date:day(2),values:[2,-5,3]}]},
    {ends:[{state:"MATURED",date:day(3),values:[4,-2,5]}]},{ends:[{state:"PENDING"}]}];
  const result=outcomes(rows,[...selection.events,{index:2,date:day(3)}],0);
  assert.deepEqual(result,{count:2,mean:3,median:3,worst:-5,overlap:1,unavailable:1});
});
