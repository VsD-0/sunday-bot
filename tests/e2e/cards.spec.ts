import { test, expect } from './fixtures';

test('карточки: показ слова, переворот, свайп', async ({ page }) => {
  await page.goto('/');
  await page.locator('.tab[data-section="cards"]').click();
  const section = page.locator('#cards');
  await expect(section).toContainText('감사합니다');

  // переворот кликом по центру карточки
  const box = await section.boundingBox();
  if (!box) throw new Error('cards section not visible');
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await expect(section).toContainText('спасибо');

  // свайп вправо = «знаю»: текущее слово уходит
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width + 60, box.y + box.height / 2, { steps: 12 });
  await page.mouse.up();
  await expect(section).not.toContainText('감사합니다');
});
