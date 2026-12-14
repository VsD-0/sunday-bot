import { test, expect } from './fixtures';

const rows = '#vocab-content tr:has(td)';

test('словарь рендерит слова из API', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator(rows)).toHaveCount(3);
  await expect(page.locator(rows).first()).toContainText('안녕하세요');
});

test('поиск фильтрует таблицу', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator(rows)).toHaveCount(3);
  await page.locator('input[placeholder^="Поиск"]').fill('спасибо');
  await expect(page.locator(rows)).toHaveCount(1);
  await expect(page.locator(rows).first()).toContainText('감사합니다');
});

test('хангыль показывает все 40 букв', async ({ page }) => {
  await page.goto('/');
  await page.locator('.tab[data-section="hangul"]').click();
  await expect(page.locator('.hangul-card')).toHaveCount(40);
});
