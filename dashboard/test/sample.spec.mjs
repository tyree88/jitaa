import {test,expect} from '@playwright/test'

// The first steps in README.md, as a new user takes them.
test('a new user approves two sample agents under Access, ends one read and finds it under Activity',async({page})=>{
  test.setTimeout(60000)
  await page.goto('http://127.0.0.1:3118/operations?view=access')
  const agent=n=>page.getByRole('article',{name:'Sample agent '+n,exact:true})
  const cut=n=>page.getByRole('button',{name:'Cut order_status of Sample agent '+n,exact:true})
  for(const n of [1,2]){
    await page.getByRole('button',{name:'Add sample agent'}).click()
    const ask=page.locator('.sbCard')
    await expect(ask).toContainText('Sample agent '+n)
    await ask.getByRole('button',{name:'status',exact:true}).click()
    await ask.getByRole('checkbox').check()
    await ask.getByRole('button',{name:'Approve access'}).click()
    await expect(cut(n)).toBeVisible()
    await expect(ask).toHaveCount(0)
  }
  await cut(1).click()
  await expect(cut(1)).toHaveCount(0)
  await expect(agent(1)).toContainText('No access')
  // The agent keeps trying, and the board shows that nothing gets through.
  await expect(agent(1)).toContainText(/\d+ calls? blocked since/,{timeout:15000})
  await expect(agent(2)).toContainText('1 read allowed')
  await expect(cut(2)).toBeVisible()
  // The panel of one agent has its own history.
  await page.getByRole('button',{name:'Open Sample agent 1',exact:true}).click()
  const own=page.getByRole('region',{name:'History of this process'})
  for(const event of ['Approved','Released','Assignment ended','Blocked']) await expect(own).toContainText(event)
  await page.getByRole('button',{name:'Close',exact:true}).click()
  await page.locator('nav').getByRole('button',{name:'Activity'}).click()
  const log=page.getByRole('region',{name:'Activity log'}),found=log.locator('tbody tr')
  await page.getByLabel('Search activity').fill('sample agent 1 blocked')
  await expect(found.first()).toContainText('Blocked',{timeout:15000})
  await page.getByLabel('Search activity').fill('agent 1 assignment ended')
  await expect(found).toContainText(['Assignment ended'])
  await found.first().getByRole('button').click()
  await expect(found.nth(1)).toContainText('cancelled')
  const [file]=await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'Export CSV'}).click()])
  expect(file.suggestedFilename()).toMatch(/^activity-.*\.csv$/)
  await page.setViewportSize({width:390,height:844})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390)
})

// The same on the live graph, where each agent has a card.
test('a new user adds two sample agents, approves both and ends one',async({page})=>{
  test.setTimeout(60000)
  await page.goto('http://127.0.0.1:3118/operations?view=live-graph')
  const add=page.getByRole('button',{name:'Add sample agent'})
  const card=n=>page.getByRole('article',{name:'Sample agent '+n+' gateway'})
  for(const n of [1,2]){
    await add.click()
    await expect(card(n)).toContainText('Advertised outputs · status, email')
    await card(n).getByLabel('Allowed output fields',{exact:false}).fill('status')
    await card(n).getByRole('checkbox').check()
    await card(n).getByRole('button',{name:'Approve access'}).click()
    await expect(card(n).locator('.gwGrant')).toContainText('Allowed')
  }
  await card(1).getByRole('button',{name:'End assignment · order_status'}).click()
  await expect(card(1).locator('.gwGrant')).toHaveCount(0)
  await expect(card(1)).toContainText('Access ended · agent still Connected')
  await expect(card(1).locator('.gwNow')).toContainText('Blocked',{timeout:15000})
  await expect(card(2).locator('.gwGrant')).toContainText('Allowed')
  await expect(card(2).locator('.gwNow')).toContainText('Released')
  await expect(card(2)).not.toContainText('Access ended')
})
