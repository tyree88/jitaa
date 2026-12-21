// Run with the Playground's Playwright dependency and an offline export.
const {chromium}=require(require.resolve('playwright',{paths:[__dirname+'/../../example-app']}))
const assert=require('node:assert/strict')
const {pathToFileURL}=require('node:url')
const {readFile}=require('node:fs/promises')
const file=pathToFileURL(process.argv[2]||'Operations.html').href

async function exercise(p,width){
  await p.setViewportSize({width,height:930})
  await p.goto(file)
  const click=key=>p.locator('[data-act="'+key+'"]').first().click()
  const navigate=async page=>{
    if(width<=1000)await click('menu')
    await p.click('a[href="#'+page+'"]')
    await p.waitForSelector('[aria-current][href="#'+page+'"]',{state:'attached'})
    await p.getByRole('heading',{level:1,name:new RegExp(page,'i')}).waitFor()
  }
  const count=async(selector,n)=>assert.equal(await p.locator(selector).count(),n)
  const fit=async()=>assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
  const download=async key=>{
    const [file]=await Promise.all([p.waitForEvent('download'),click(key)])
    return JSON.parse(await readFile(await file.path(),'utf8')).records
  }
  await fit()
  await count('.strands path',96)
  assert(await p.evaluate(()=>document.querySelector('.flow').clientHeight===document.querySelector('.strands').clientHeight))
  const records=await download('export')
  assert.deepEqual([records.length,new Set(records.map(r=>r.id)).size,records.reduce((n,r)=>n+r.reads,0)],[96,96,75])
  assert(!JSON.stringify(records).includes('synthetic-private-field'))
  assert(!JSON.stringify(records).includes('"handle"'))
  await click('filter:outcome:Withheld')
  await count('.strands path',6)
  await count('.data',6)
  await p.locator('.data').first().click()
  await count('dialog li',4)
  const [r]=await download('exportOne')
  assert.deepEqual(r.events.map(e=>e.phase),['invoke','cancelled','release'])
  assert(r.at<r.providerAt && r.providerAt<r.events[1].time && r.events[1].time<r.events[2].time)
  await click('compare')
  await p.waitForSelector('.pair')
  await fit()
  for(const [key,outcome,reads] of [['before','Denied',0],['during','Withheld',1],['after','Released',1]]){
    await click('when:'+key)
    const [a,b]=await download('savePair')
    assert.deepEqual([a.outcome,a.reads,b.outcome],[outcome,reads,'Released'])
    assert(b.at>a.events.find(e=>e.phase==='cancelled').time)
    await count('.pair .'+outcome+'.badge',key==='after'?2:1)
  }
  await p.locator('.axis input').press('Home')
  await count('.pair .badge.Denied',1)
  await navigate('workers')
  await count('.directory.data',4)
  await click('scope:worker:worker-a')
  await p.waitForSelector('.tr.data')
  assert.equal((await download('export')).length,24)
  await click('next')
  await p.getByRole('button',{name:'Search requests'}).click()
  await p.fill('#term','asg-1062')
  await p.press('#term','Enter')
  await count('.tr.data',4)
  await navigate('assignments')
  await count('.directory.data',24)
  await navigate('overview')
  await click('bars')
  await count('.volume div',30)
  await click('flow')
  await p.selectOption('[data-field=period]','5')
  await count('.strands path',16)
  await click('theme')
  await fit()
  console.log(width,'passed')
}
async function run(){
  const browser=await chromium.launch(process.env.CHANNEL?{channel:process.env.CHANNEL}:{})
  try{
    const page=await browser.newPage()
    const errors=[]
    page.on('pageerror',e=>errors.push(e.message))
    page.setDefaultTimeout(3000)
    for(const width of [1440,390,768,1024,320])await exercise(page,width)
    assert.deepEqual(errors,[])
  }finally{await browser.close()}
}
run().catch(error=>{console.error(error);process.exitCode=1})
