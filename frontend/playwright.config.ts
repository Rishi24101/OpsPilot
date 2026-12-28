import { defineConfig } from '@playwright/test'
export default defineConfig({
  testDir: './e2e',
  timeout: 90_000,
  outputDir: '../tmp/frontend-playwright',
  use: { baseURL: 'http://127.0.0.1:5173', browserName: 'chromium', channel: 'msedge', trace: 'retain-on-failure' },
})
