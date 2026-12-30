import {test,expect} from '@playwright/test'
import {spawn} from 'node:child_process'
import {once} from 'node:events'
import {mkdtempSync,existsSync,rmSync,writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'

test('review machine entries from the agent dialog, sync a stdio server and disconnect',async({page})=>{
  const home=mkdtempSync(join(tmpdir(),'ea-machine-ui-'))
  const log=join(home,'launch')
  const config=join(home,'kubeconfig')
  writeFileSync(config,JSON.stringify({contexts:[{name:'West',context:{cluster:'west',namespace:'billing'}}]}))
  writeFileSync(join(home,'.claude.json'),JSON.stringify({mcpServers:{Status:{
    command:process.execPath,cwd:process.cwd(),args:['test/machine-fixture.mjs'],env:{TEST_LOG:log},
  }}}))
  const host=spawn(process.execPath,['server.mjs'],{env:{...process.env,PORT:'3122',HOME:home,KUBECONFIG:config},stdio:['ignore','pipe','inherit']})
  try{
    for await(const line of host.stdout) if(line.toString().includes('Operations running at')) break
    await page.goto('http://127.0.0.1:3122/operations?view=live-graph')
    const click=name=>page.getByRole('button',{name,exact:true}).click()
    await click('Connect agent')
    await expect(page.getByRole('dialog')).toContainText('0 synced MCP servers')
    await expect(page.getByRole('dialog')).toContainText('1 MCP entry configured on this machine')
    await click('Find configured servers and contexts ↗')
    const machine=page.getByRole('region',{name:'On this machine'})
    await expect(machine).toContainText('1 MCP entry')
    await page.getByRole('searchbox').fill('West')
    await click('Review context')
    await expect(page.getByLabel('Kubernetes context')).toHaveValue('host/West')
    await expect(page.getByLabel('Namespace',{exact:true})).toHaveValue('billing')
    await click('Cancel')
    await page.getByRole('searchbox').fill('Status')
    await click('Review Claude Code Status')
    await click('Start and connect')
    await expect(page.getByRole('dialog')).toBeVisible()
    expect(existsSync(log)).toBe(false)
    await page.getByRole('checkbox',{name:'I trust this command'}).check()
    await page.getByRole('checkbox',{name:'Only a supervised execution can read here'}).check()
    await click('Start and connect')
    const saved=page.getByRole('region',{name:'My connections'})
    await expect(saved).toContainText('Synced')
    await expect(machine).toContainText('1 MCP server synced')
    await expect(saved).toContainText('Only a supervised execution can read here.')
    await saved.getByRole('button',{name:/^Details of /}).click()
    await expect(saved).toContainText('read_status')
    await click('Disconnect')
    await click('Disconnect source')
    await expect(machine).toContainText('0 MCP servers synced')
    await expect(saved).not.toContainText('Claude Code / Status')
  }finally{
    if(host.exitCode===null){host.kill();await once(host,'exit')}
    rmSync(home,{recursive:true,force:true})
  }
})
