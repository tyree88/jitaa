// Runs one bot of this folder twice against the real dashboard, clicks what the owner clicks, and saves screenshots and the log.
import {createRequire} from 'node:module'
import {spawn} from 'node:child_process'
import {mkdirSync,writeFileSync} from 'node:fs'
const [,,name,out,python,bot]=process.argv,BASE=process.env.BASE??'http://127.0.0.1:3110'
const {chromium}=createRequire(new URL('../../dashboard/package.json',import.meta.url))('@playwright/test')
mkdirSync(out,{recursive:true})
const browser=await chromium.launch(process.env.CHROME_CHANNEL?{channel:process.env.CHROME_CHANNEL}:{})
const page=await browser.newPage({viewport:{width:1360,height:850},deviceScaleFactor:2})
page.setDefaultTimeout(20000)
const shot=async n=>{await page.waitForTimeout(700);await page.screenshot({path:`${out}/${n}.jpg`,type:'jpeg',quality:80})}
const log=[],bots=[]
const say=(...m)=>{const line=m.join(' ');log.push(line);console.log(line)}
const until=async(what,test,ms=90000)=>{const end=Date.now()+ms;while(!await test()){if(Date.now()>end)throw Error('Timed out: '+what);await new Promise(r=>setTimeout(r,200))}}
let key
const start=async()=>{
  const p=spawn(python,['-u',bot],{env:{...process.env,EA_MCP_GATEWAY:BASE+'/ops/mcp',EA_MCP_KEY:key}})
  const n=bots.push({p,buf:''});for(const s of [p.stdout,p.stderr])s.on('data',d=>{bots[n-1].buf+=d})
  await until('bot '+n+' connects',()=>{if(p.exitCode!==null)throw Error(bots[n-1].buf);return bots[n-1].buf.includes('You: ')})
  say(`--- process ${n} starts\n`+bots[n-1].buf.replace(/\s*You: $/,''));bots[n-1].buf=''
}
const ask=async(n,q,during)=>{
  const b=bots[n-1];b.buf='';b.p.stdin.write(q+'\n');await during?.()
  await until('answer '+n,()=>{if(b.p.exitCode!==null)throw Error(b.buf);return /Bot:[\s\S]*You: $/.test(b.buf)})
  say(`--- process ${n}\nYou: ${q}\n`+b.buf.replace(/\s*You: $/,'').trim())
}
const approve=file=>async()=>{
  const card=page.locator('.sbCard').filter({hasText:name}).first();await card.waitFor()
  if(process.env.INPUT){
    const input=card.getByRole('textbox',{name:/Fixed tool arguments/});if(!await input.isVisible()) await card.getByText('Arguments and identifiers').click()
    await input.fill(process.env.INPUT)
  }
  for(const f of (process.env.FIELDS??'title,state,draft').split(',')) await card.getByRole('button',{name:f,exact:true}).click()
  await card.getByRole('checkbox').last().check();if(file){await card.scrollIntoViewIfNeeded();await shot(file);await card.screenshot({path:`${out}/${file}-form.jpg`,type:'jpeg',quality:80})}
  await card.getByRole('button',{name:'Approve access'}).click()
}
try{
  await page.goto(BASE+'/operations?view=connections')
  if(process.env.SOURCE&&!await page.getByText('GitHub pull requests').count()){
    await page.getByRole('button',{name:'Connect source',exact:true}).first().click()
    const d=page.getByRole('dialog')
    await d.getByLabel('Source type').selectOption('mcp');await d.getByLabel('Connection name').fill('GitHub pull requests')
    await d.getByLabel('MCP endpoint URL').fill(process.env.SOURCE);await shot('0-source')
    await d.getByRole('button',{name:'Connect',exact:true}).click();await d.waitFor({state:'hidden'});await shot('0-synced')
  }
  await page.goto(BASE+'/operations?view=access')
  await page.getByRole('button',{name:'Connect agent',exact:true}).click()
  await page.getByLabel('Agent name').fill(name)
  await page.getByLabel('Connection key').selectOption({label:'Lasting key · an app that connects again and again'})
  await page.getByRole('group',{name:'What this agent can find'}).getByRole('checkbox',{name:new RegExp(process.env.TOOL??'GitHub pull requests')}).check()
  await shot('1-connect')
  await page.getByRole('button',{name:'Create connection key'}).click()
  await page.getByText('Show connection key').waitFor();await shot('1-key')
  await page.getByText('Show connection key').click()
  key=(await page.locator('details pre').innerText()).trim();await page.getByRole('button',{name:'Done'}).click()
  const Q=process.env.QUESTION??'Is the pull request still a draft?',P=process.env.PRIVATE??'Who is the author of it?'
  await start();await shot('2-started')
  await ask(1,Q,approve('3-asks'))
  await page.getByText(/· [1-9]\d* released/).first().waitFor()  // A model's answer alone does not prove a read.
  await shot('4-approved')
  await ask(1,P)
  await start();await ask(2,Q,approve());await shot('5-both')
  await page.getByRole('button',{name:new RegExp('^Cut .* of '+name)}).first().click();await page.waitForTimeout(1000)
  const cut=await page.getByRole('article').filter({hasText:name}).allInnerTexts();say('--- board after the cut\n'+cut.join('\n==\n').replace(/\n+/g,' | '))
  await ask(1,Q);await ask(2,Q);await shot('6-cut')
  await page.getByRole('button',{name:new RegExp('^Open '+name)}).first().click();await shot('7-history')
}catch(e){say('FAIL',e.message);await page.screenshot({path:out+'/fail.png'});process.exitCode=1}
finally{for(const {p} of bots)p.kill();writeFileSync(out+'/log.txt',log.join('\n'));await browser.close()}
