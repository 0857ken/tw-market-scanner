import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.SHADOW_PLAYWRIGHT || 'playwright');
const [htmlFile, screenshotDirectory] = process.argv.slice(2);
const [html, checks] = await Promise.all([
  fs.readFile(htmlFile, 'utf8'),
  fs.readFile(new URL('./browser-checks.js', import.meta.url), 'utf8'),
]);
const browser = await chromium.launch({executablePath: process.env.SHADOW_CHROMIUM_PATH, headless: true});
try {
  const page = await browser.newPage({offline: true});
  const requests = [];
  const errors = [];
  page.on('request', event => requests.push(event.url()));
  page.on('pageerror', error => errors.push(String(error)));
  await page.setContent(html, {waitUntil: 'load'});
  for (const width of [320, 375, 390, 430, 768, 1440]) {
    await page.setViewportSize({width, height: 1000});
    const result = await page.evaluate(checks);
    assert.equal(result.width, width);
    if (screenshotDirectory && (width === 390 || width === 1440)) {
      await page.screenshot({path: path.join(screenshotDirectory, `shadow-${width}.png`)});
      if (await page.locator('#version option').count() > 1) {
        const revision = await page.locator('#version option').last().getAttribute('value');
        await page.locator('#version').selectOption(revision);
        await page.screenshot({path: path.join(screenshotDirectory, `shadow-revision-${width}.png`)});
        if (width === 390) {
          await page.locator('#trace-heading').evaluate(element => element.scrollIntoView());
          await page.screenshot({path: path.join(screenshotDirectory, 'shadow-revision-trace-390.png')});
          await page.evaluate(() => window.scrollTo(0, 0));
        }
      }
    }
    console.log('Chromium', JSON.stringify(result));
  }
  assert.deepEqual(requests, []);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
