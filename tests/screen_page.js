// Plays the doctor on the page. Run by test_screen_page.py.
const assert = require('assert');
let playwright;
try { playwright = require('playwright-core'); } catch (e) { playwright = require('playwright'); }

(async () => {
  const browser = await playwright.chromium.launch(process.env.SCREEN_CHROME ? { channel: process.env.SCREEN_CHROME } : {});
  const page = await browser.newPage(), wrong = [];
  page.setDefaultTimeout(10000);
  page.on('pageerror', e => wrong.push(e.message));
  const order = async transport => {
    await page.click('#transport-' + transport);
    await page.click('#add-order');
    await page.waitForSelector('#order-referral');            // shown before anything is typed
    await page.fill('#order-search', 'zzz');
    await page.waitForSelector('#order-referral', { state: 'detached' });
    await page.fill('#order-search', 'referral');
    await page.click('#order-referral');
    assert(await page.isDisabled('#accept'), 'nobody is chosen yet');
    assert((await page.innerText('#pick-dentist')).includes('Okafor'), 'the dentist is suggested');
    await page.click('#pick-dentist');
    await page.click('#accept');
    await page.click('#sign');
    await page.waitForSelector('#send-referral');
    return page.innerText('#list tr:nth-child(2) td');
  };
  await page.goto(process.argv[2]);
  await page.waitForSelector('#transport-ccda');
  assert(await page.isHidden('#step-2'), 'the transport comes before the chart');
  assert.strictEqual(await page.locator('#transports button:enabled').count(), 4, 'every transport can be chosen');

  // 1. The person goes on while the bridge is slow: the answer does not move them, and names its own transport.
  const first = await order('ccda');
  await page.dblclick('#send-referral');
  const state = n => page.innerText(`#list tr:nth-child(${n}) .state`);
  assert.strictEqual(await state(2), 'Sending');
  assert(await page.isDisabled('#send-referral') && !(await page.innerText('#detail')).includes('Nothing is sent'));
  await page.click('#list button');
  assert(await page.isDisabled('#send-referral'), 'opened again while it is sent');
  await page.click('#back');
  assert((await page.innerText('#order')).includes('C-CDA alone'), 'the chart names the transport');
  await page.click('#other');
  await page.waitForTimeout(2000);
  assert(await page.isVisible('#step-1'), 'a late answer moved the person');

  // 2. Refused. Nothing of the first referral stands below it.
  const second = await order('package');
  await page.click('#send-referral');
  await page.waitForSelector('.way .bad');
  let way = await page.innerText('#way');
  assert(way.includes(second) && way.includes('answered 422') && !way.includes('Took'), way);
  assert.strictEqual(await page.innerText('#stored'), '');
  assert(await page.isHidden('#look'));

  // The first one, opened from the list. Its lookup is slow: opening the second meanwhile shows nothing of the first.
  await page.click('#to-list');
  assert.strictEqual(await state(3), 'Sent');
  await page.click(`[aria-label="Open ${first}"]`);
  await page.click('#open-list');
  await page.click(`[aria-label="Open ${second}"]`);
  await page.waitForTimeout(3000);
  assert(await page.innerText('#stored') === '' && (await page.innerText('#way')).includes(second), 'a late lookup stands under another referral');
  await page.click('#open-list');
  assert.strictEqual(await state(3), 'requested');

  // The list is still there after a reload.
  await page.reload();
  await page.click('#open-list');
  await page.click(`[aria-label="Open ${first}"]`);
  await page.waitForSelector('#stored-referral');
  way = await page.innerText('#way');
  assert(way.includes(first + ' as C-CDA alone') && way.includes('Took the referral'), way);

  assert(way.includes('No answer yet') && !(await page.$('.answer')), way);
  await page.click('#look');                               // meanwhile the dentist accepted
  await page.waitForSelector('.answer');
  way = await page.innerText('#way');
  assert(/Northside Health Center\s+Accepted, /.test(way) && !way.includes('No answer yet'), way);
  await page.click('.answer summary');
  assert((await page.innerText('.answer pre')).startsWith('MSH|'), 'the message itself');

  // 3. No answer in time, but taken.
  await page.click('#again');
  await order('letter');
  await page.click('#send-referral');
  await page.waitForSelector('#stored-referral');
  way = await page.innerText('#way');
  assert(way.includes('may have taken') && way.includes('is on the FHIR server'), way);
  assert(await page.isVisible('#look'));

  await page.click('#again');
  await page.click('#transport-ccda');
  await page.waitForSelector('#tabs button');
  for (const width of [320, 1360]) {
    await page.setViewportSize({ width, height: 900 });
    for (const tab of await page.$$('#tabs button')) {
      await tab.click();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${await tab.innerText()} is too wide at ${width}`);
    }
  }
  assert.deepStrictEqual(wrong, []);
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
