import { test, expect } from './fixtures';

test('офлайн: пилюля появляется и кэш сохраняет слова', async ({ page, context }) => {
  await page.goto('/');
  await expect(page.locator('#vocab-content tr:has(td)')).toHaveCount(3);

  await context.setOffline(true);
  await page.evaluate(() => window.dispatchEvent(new Event('offline')));
  await expect(page.locator('#offline-pill')).toBeVisible();
  await expect(page.locator('#offline-pill')).toContainText('Офлайн');

  // слова остались из кэша, а не обнулились
  await expect(page.locator('#vocab-content tr:has(td)')).toHaveCount(3);

  await context.setOffline(false);
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.locator('#offline-pill')).toBeHidden();
});
