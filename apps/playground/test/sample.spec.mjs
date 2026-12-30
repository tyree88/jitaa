import {test,expect} from '@playwright/test'

// The first steps in README.md, as a new user takes them.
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
