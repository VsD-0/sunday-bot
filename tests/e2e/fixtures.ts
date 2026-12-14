import { test as base, expect, type Route } from '@playwright/test';
import { MOCK_CONFIG, MOCK_USER_ID, MOCK_VOCAB } from './mock-data';

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

export const test = base.extend<{ mockApi: void; mockTelegram: void }>({
  mockApi: [async ({ page }, use) => {
    await page.route('**/health', r => json(r, { status: 'ok', db: true, error: '', time: new Date().toISOString() }));
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/api/auth')) return json(route, { token: 'e2e-token', user_id: MOCK_USER_ID, expires_at: Math.floor(Date.now() / 1000) + 86400 });
      if (path.endsWith('/api/config')) return json(route, MOCK_CONFIG);
      if (path.endsWith('/api/version')) return json(route, { version: 'e2e', commit: 'e2e', started_at: new Date().toISOString() });
      if (path.endsWith('/api/flags/me')) return json(route, {});
      if (path.endsWith('/api/vocabulary')) return json(route, MOCK_VOCAB);
      if (path.endsWith('/api/due-words')) return json(route, [MOCK_VOCAB[1], MOCK_VOCAB[2]]);
      if (path.endsWith('/api/mistakes')) return json(route, []);
      if (path.endsWith('/api/challenge')) return json(route, { day: '2026-12-14', completed: 0, points: 0, goal: 3, done: false });
      if (path.endsWith('/api/stats')) return json(route, { total: 3, due_today: 1, streak: 0, weekly: [], levels: [] });
      if (path.endsWith('/api/wordday')) return json(route, { word: '정', translation: 'привязанность', etymology: '', culture: '', example_kr: '', example_ru: '' });
      if (path.endsWith('/api/skills')) return json(route, { vocab: { score: 0, detail: '' }, grammar: { score: 0, detail: '' }, listening: { score: 0, detail: '' }, pronunciation: { score: 0, detail: '' } });
      if (path.endsWith('/api/achievements')) return json(route, []);
      if (path.endsWith('/api/activity')) return json(route, []);
      if (path.endsWith('/api/topics')) return json(route, []);
      if (path.endsWith('/api/session/beat')) return json(route, { ok: true });
      return json(route, {});
    });
    await use();
  }, { auto: true }],

  mockTelegram: [async ({ page }, use) => {
    // Вне Telegram настоящий SDK перезаписывает window.Telegram пустым initData — глушим его.
    await page.route('**/telegram-web-app.js*', r =>
      r.fulfill({ status: 200, contentType: 'application/javascript', body: '/* e2e: SDK stubbed */' }));
    await page.addInitScript((uid: number) => {
      const user = encodeURIComponent(JSON.stringify({ id: uid, first_name: 'E2E', language_code: 'ru' }));
      (window as any).Telegram = {
        WebApp: {
          initData: `user=${user}&auth_date=1700000000&hash=e2e`,
          initDataUnsafe: { user: { id: uid, first_name: 'E2E', language_code: 'ru' }, auth_date: 1700000000, hash: 'e2e' },
          platform: 'android',
          version: '7.0',
          colorScheme: 'dark',
          isExpanded: true,
          viewportHeight: 915,
          viewportStableHeight: 915,
          ready() {}, expand() {}, close() {}, disableVerticalSwipes() {},
          openLink() {}, openTelegramLink() {}, showAlert() {}, showConfirm() {}, sendData() {},
          onEvent() {}, offEvent() {},
          HapticFeedback: { impactOccurred() {}, notificationOccurred() {}, selectionChanged() {} },
          BackButton: { show() {}, hide() {}, onClick() {}, offClick() {} },
          MainButton: { show() {}, hide() {}, setText() {}, onClick() {}, offClick() {} },
          themeParams: {
            bg_color: '#17212b', text_color: '#f5f5f5', hint_color: '#708499',
            link_color: '#6ab3f3', button_color: '#6ab3f3', button_text_color: '#ffffff',
            secondary_bg_color: '#232e3c',
          },
        },
      };
    }, MOCK_USER_ID);
    await use();
  }, { auto: true }],
});

export { expect };
