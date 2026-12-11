import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
import path from 'node:path';
const require=createRequire(import.meta.url);
const {chromium}=require(process.env.PRODUCT_PLAYWRIGHT || 'playwright');
const [name, directory]=process.argv.slice(2);
const checks=await fs.readFile(new URL('./browser-checks.js',import.meta.url),'utf8');
const browser=await chromium.launch({executablePath:process.env.PRODUCT_CHROMIUM,headless:true});
try {
  const address=pathToFileURL(path.resolve(name)).href;
  const html=await fs.readFile(name,'utf8');
  const probe=await browser.newPage({offline:true});
  let local=true;
  try { await probe.goto(address); }
  catch (error) {
    if (!String(error).includes('ERR_BLOCKED_BY_ADMINISTRATOR')) throw error;
    local=false;
    console.log('Chromium workspace policy blocks file://; checking offline HTML bytes instead.');
  } finally { await probe.close(); }
  for (const width of [320, 375, 390, 430, 768, 1440]) {
    const page=await browser.newPage({viewport:{width,height:width>700?1000:900},offline:true,hasTouch:width<650});
    const errors=[], requests=[];
    page.on('pageerror',error=>errors.push(String(error)));
    page.on('request',request=>{if(/^https?:/.test(request.url())) requests.push(request.url());});
    page.on('console',msg=>{if(msg.type()==='error') errors.push(msg.text());});
    const load=()=>local ? page.goto(address) : page.setContent(html);
    await load();
    const result=await page.evaluate(checks);
    assert.equal(result.width,width);
    if (width===390) {
      await page.locator('#chart').scrollIntoViewIfNeeded();
      const box=await page.locator('#chart').boundingBox();
      const cd=await page.context().newCDPSession(page);
      const p1={x:box.x+box.width*.4,y:box.y+80},p2={x:box.x+box.width*.6,y:box.y+80};
      const start=await page.locator('#start').inputValue();
      await cd.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[p1,p2]});
      await cd.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{...p1,x:p1.x-44},{...p2,x:p2.x+44}]});
      await cd.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
      assert.ok(await page.locator('#start').inputValue()>start,'touch pinch should zoom');
      const zoomed=await page.locator('#start').inputValue();
      await cd.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[p1]});
      await cd.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{...p1,x:p1.x+55}]});
      await cd.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
      assert.ok(await page.locator('#start').inputValue()<zoomed,'touch drag should pan');
    }
    await page.locator('#details summary').click();
    await page.frameLocator('#verification-frame').locator('#trading-day').waitFor({timeout:5000});
    assert.deepEqual(requests,[]);
    assert.deepEqual(errors,[]);
    console.log('Chromium',JSON.stringify({...result, requests:requests.length, errors:errors.length,
      local, verification:true, ...(width===390?{pinch:true,pan:true}:{})}));
    if (directory && (width===390 || width===1440)) {
      const capture=await browser.newPage({viewport:{width,height:width>700?1000:900},offline:true});
      if (local) await capture.goto(address); else await capture.setContent(html);
      await capture.locator('#metrics .metric').nth(7).waitFor();
      await capture.screenshot({path:path.join(directory,'market-'+width+'.png')});
      await capture.locator('#map').evaluate(e=>e.scrollIntoView({block:'start'}));
      await capture.screenshot({path:path.join(directory,'map-'+width+'.png')});
      await capture.locator('#chips').evaluate(e=>e.scrollIntoView({block:'start'}));
      await capture.screenshot({path:path.join(directory,'chips-'+width+'.png')});
      await capture.locator('#lab').evaluate(e=>e.scrollIntoView({block:'start'}));
      await capture.screenshot({path:path.join(directory,'ladder-'+width+'.png')});
      await capture.locator('#scenario-tab').click();
      await capture.locator('#scenario-panel').evaluate(e=>e.scrollIntoView({block:'start'}));
      await capture.screenshot({path:path.join(directory,'scenario-'+width+'.png')});
      await capture.close();
    }
    await page.close();
  }
} finally {
  await browser.close();
}
