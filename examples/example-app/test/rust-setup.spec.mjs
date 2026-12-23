// What a person reads in a browser when the host cannot start. playwright.config.mjs starts the application
// twice more, as a person starts it: with EA_HOST=rust and no service to find, and with a host that does not
// exist. Two names have words and no run that sends them: `north` travels only with `live`, and `conflict`
// only with `recoveryFile`, and a failure names the first option that the Rust host does not serve.
import { test, expect } from '@playwright/test'

const rust = 'http://127.0.0.1:3119'
const other = 'http://127.0.0.1:3120'
const click = (page, name) => page.getByRole('button', { name, exact: true }).click()

for (const [reason, origin, words, choice] of [
  ['rust_service_required', rust, 'The Rust service is required and did not start.'],
  ['rust_unserved_postgres', rust, 'The Rust host does not serve PostgreSQL.', 'PostgreSQL'],
  ['rust_unserved_live', rust, 'The Rust host does not serve Live Qwen.', 'Live Qwen'],
  ['host_unknown', other, 'EA_HOST names no host.'],
]) {
  test(reason + ' has its words on the Playground and on Operations', async ({ page }) => {
    await page.goto(origin + '/playground')
    if (choice === 'PostgreSQL') await page.getByLabel('Data source').selectOption(choice)
    if (choice === 'Live Qwen') await click(page, choice)
    await click(page, 'Start investigation')
    // A live run opens its host at the start. A guided one opens it at the approval.
    if (choice !== 'Live Qwen') await click(page, 'Approve both')
    await expect(page.locator('.guide')).toContainText(words)
    await page.goto(origin + '/playground/monitor')
    await expect(page.locator('.opControl')).toContainText(words)
  })
}

for (const [reason, origin, words] of [
  ['rust_unserved_recoveryFile', rust, 'The Rust host does not serve SQLite recovery.'],
  ['host_unknown', other, 'EA_HOST names no host.'],
]) {
  test(reason + ' has its words on the recovery page', async ({ page }) => {
    await page.goto(origin + '/recovery')
    await click(page, 'Approve one read and revoke')
    await expect(page.locator('.next')).toContainText(words)
  })
}
