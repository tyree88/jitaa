import {test,expect} from '@playwright/test'

// The first steps in README.md, as a new user takes them.
test('a new user approves two sample agents under Access, ends one read and finds it under Activity',async({page})=>{
  test.setTimeout(60000)
  await page.goto('http://127.0.0.1:3118/operations?view=access')
  const row=n=>page.locator('.ovAccess tbody tr').filter({hasText:'Sample agent '+n})
  for(const n of [1,2]){
    await page.getByRole('button',{name:'Add sample agent'}).click()
    await row(n).getByRole('button',{name:/^Review/}).click()
    const review=page.getByRole('dialog',{name:'Agent access'})
    await review.getByLabel('Allowed output fields',{exact:false}).fill('status')
    await review.getByRole('checkbox').check()
    await review.getByRole('button',{name:'Approve access'}).click()
    await expect(review.locator('.gwGrant')).toContainText('Allowed')
    await review.getByRole('button',{name:'Close'}).click()
    await expect(row(n)).toContainText('order_status')
  }
  await row(1).getByRole('button',{name:/^End/}).click()
  await expect(row(1)).toContainText('No access')
  await expect(row(2)).toContainText('Allowed')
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
