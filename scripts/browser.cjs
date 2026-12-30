// Для локального демо. Требуются запущенный preview и Playwright Core.
const { chromium } = require('playwright-core');
const fs = require('node:fs');
const assert = require('node:assert/strict');

const root = `http://127.0.0.1:${Number(process.env.DA_PREVIEW_PORT || 8765)}/`;
const output = 'var/shots';
fs.mkdirSync(output, { recursive: true });

async function check(browser, width, height, reduce) {
  const page = await browser.newPage({
    viewport: {width, height}, isMobile: width <= 820, hasTouch: width <= 820,
    reducedMotion: reduce ? 'reduce' : 'no-preference', locale: 'ru-RU'
  });
  const errors = [];
  const selected = [1440,820,390].includes(width);
  const suffix = reduce ? '-reduced' : '';
  const snap = async name => page.screenshot({path: output+'/'+name+'-'+width+suffix+'.png',fullPage:true});
  page.setDefaultTimeout(5000);
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', msg => {if(msg.type()==='error') errors.push(msg.text())});
  page.on('response', r=>{if(r.status()>=400) errors.push(r.status()+' '+r.url())});
  page.on('requestfailed', r=>{errors.push(r.url()+' '+r.failure().errorText);console.error(errors.at(-1))});
  await page.addInitScript(() => {
    window.shifts = 0;
    window.tasks = 0;
    new PerformanceObserver(list=> {
      for(const entry of list.getEntries()) if(!entry.hadRecentInput) window.shifts+=entry.value;
    }).observe({type:'layout-shift',buffered:true});
    new PerformanceObserver(list=> { window.tasks+=list.getEntries().length }).observe({type:'longtask',buffered:true});
  });
  async function inspect() {
    await page.evaluate(() => { for(const img of document.images) img.loading='eager'; });
    await page.waitForFunction(() => [...document.images].every(img=>img.complete));
    await page.waitForLoadState('networkidle');
    await page.evaluate(async () => {
      await document.fonts.ready;
      await Promise.all([...document.images].map(async img=>{
        try { await img.decode(); }
        catch (error) { throw new Error(img.src+' '+error.message); }
      }));
    });
    const data=await page.evaluate(()=>({
      overflow:document.documentElement.scrollWidth-window.innerWidth,
      font:document.fonts.check('600 18px Onest','Журнал CRM'),
      image:[...document.images].every(img=>img.naturalWidth>0),
      headings:document.querySelectorAll('h1').length, shifts:window.shifts,tasks:window.tasks
    }));
    assert(await page.locator('.copy h2 span').evaluateAll(nodes=>nodes.every(n=>n.getBoundingClientRect().width>12 && n.getBoundingClientRect().height<33)), 'section number wrap');
    assert.equal(data.overflow,0,'overflow at '+width+' '+page.url());
    assert(data.font && data.image && data.headings===1);
    return data;
  }
  await page.goto(root);
  await page.waitForTimeout(500);
  const home=await inspect();
  if(selected || [320,921,1024].includes(width)) await snap('home');
  if (selected) {
    await page.keyboard.press('Tab');
    assert(await page.locator('.skip').evaluate(e=>e===document.activeElement));
    const find=page.locator('[data-open=search]');
    if(width<=820) await find.tap();
    else await find.click();
    await page.fill('input','чего_нет');
    assert(await page.locator('.results p').isVisible());
    await page.fill('input','crm');
    assert.equal(await page.locator('.results a:visible').count(),1);
    await page.keyboard.press('Escape');
    assert(await find.evaluate(e=>e===document.activeElement));
    if(width<=660) await page.locator('.mobile').tap();
    await page.locator('[data-open=about]:visible').click();
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('dialog[open]').count(),0);
    for(const category of ['CRM','Интеграции','Онлайн-запись','']) {
      const button=page.locator('[data-filter="'+category+'"]');
      if(width<=820) await button.tap(); else await button.click();
      assert.equal(await page.locator('.card:visible').count(),category?1:3);
    }
    const primary=page.locator('.primary');
    if(width>820) {
      await primary.hover();
      await page.waitForTimeout(250);
      await page.mouse.down();
      await page.waitForTimeout(90);
      await page.mouse.up();
    } else await primary.tap();
    await page.waitForURL(/crm-\d+.html/);
    await page.waitForTimeout(500);
    await inspect();
    await snap('article');
    const before=await page.evaluate(()=>ScrollTrigger.getAll().length);
    assert.equal(before,reduce||width<900?0:1);
    await page.locator('aside a[href="#part-3"]').click();
    await page.waitForTimeout(900);
    assert(Math.abs((await page.locator('#part-3').boundingBox()).y)<80);
    await page.evaluate(()=>window.scrollTo({top:document.body.scrollHeight,behavior:'smooth'}));
    await page.waitForTimeout(1150);
    await page.evaluate(()=>window.scrollTo({top:0,behavior:'smooth'}));
    await page.waitForTimeout(1150);
    const [download]=await Promise.all([page.waitForEvent('download'),page.locator('.download').click()]);
    assert(download.suggestedFilename().endsWith('.txt'));
    await page.goBack();
    await page.waitForLoadState('networkidle');
    await page.goBack();
    await page.waitForLoadState('networkidle');
    await page.goForward();
    await page.waitForLoadState('networkidle');
    assert(page.url().includes('crm-'));
    await page.setViewportSize({width:width===1440?390:1440,height});
    await page.waitForTimeout(250);
    await inspect();
    await page.setViewportSize({width,height});
    await page.waitForTimeout(250);
    assert.equal(await page.evaluate(()=>ScrollTrigger.getAll().length),before);
  }
  const metrics=[];
  await page.goto(root);
  await page.waitForLoadState('networkidle');
  const urls=await page.locator('.card a').evaluateAll(nodes=>nodes.map(a=>a.href));
  for (const url of urls) {
    await page.goto(url);
    metrics.push(await inspect());
  }
  console.log(width,height,suffix,'pages',1+urls.length,'max CLS',Math.max(home.shifts,...metrics.map(m=>m.shifts)).toFixed(4),
    'long tasks',home.tasks+metrics.reduce((v,m)=>v+m.tasks,0),'errors',errors.length);
  assert.deepEqual(errors,[]);
  await page.close();
}

(async()=>{
  const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||'msedge',headless:true});
  try {
    console.log('Chromium',browser.version());
    const sizes=[[1440,900,false],[820,1180,false],[390,844,false],[1024,768,false],[921,800,false],[920,900,false],[768,1024,false],[661,880,false],[660,880,false],[400,844,false],[320,760,false],[390,844,true]];
    for (let i=0;i<sizes.length;i+=3) await Promise.all(sizes.slice(i,i+3).map(size=>check(browser,...size)));
  } finally { await browser.close(); }
})().catch(err=>{ console.error(err); process.exitCode=1; });
