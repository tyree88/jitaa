import { defineConfig } from '@playwright/test'
import { fileURLToPath } from 'node:url'

const absent = fileURLToPath(new URL('./test/rust-setup.spec.mjs.absent', import.meta.url))
const server = (command, port, env = {}) => ({
  command,
  gracefulShutdown: { signal: 'SIGTERM', timeout: 15000 },
  env: { PORT: String(port), NEXT_TELEMETRY_DISABLED: '1', ...env },
  url: 'http://127.0.0.1:' + port, timeout: 60000,
})

export default defineConfig({
  testDir: './test', testMatch: '**/*.spec.mjs', workers: 1,
  use: { baseURL: 'http://127.0.0.1:3111', channel: process.env.CHROME_CHANNEL },
  webServer: [
    server('node test/server.mjs', 3111),
    // The application as a person starts it, for test/rust-setup.spec.mjs: with the Rust host and no service
    // where EA_RUST_SERVICE points, and with a host that does not exist.
    server('node server.mjs', 3121, { EA_HOST: 'rust', EA_RUST_SERVICE: absent }),
    server('node server.mjs', 3120, { EA_HOST: 'other' }),
  ],
})
