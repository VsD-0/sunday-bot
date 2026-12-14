import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './tests/e2e',
  timeout: 30_000,
  expect: { timeout: 7_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: 'http://localhost:3001',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    locale: 'ru-RU',
    timezoneId: 'Europe/Moscow',
  },
  projects: [
    {
      name: 'chromium-android',
      use: { ...devices['Pixel 7'] },
    },
  ],
  webServer: {
    command: 'npx serve frontend -l 3001',
    port: 3001,
    reuseExistingServer: true,
    timeout: 20_000,
  },
});
