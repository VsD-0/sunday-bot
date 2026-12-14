import { test, expect } from './fixtures';

test('карточки: показ слова, переворот, свайп', async ({ page }) => {
  await page.goto('/');
  await page.locator('.tab[data-section="cards"]').click();
  const section = page.locator('#cards');
  await expect(section).toContainText('감사합니다');

  // переворот тапом по слову
  await section.getByText('감사합니다').first().click();
  await expect(section).toContainText('спасибо');

  // свайп ВЛЕВО (= «знаю») настоящими touch-событиями по видимой грани
  const face = section.getByText('спасибо').first();
  const box = await face.boundingBox();
  if (!box) throw new Error('card face not visible');
  const y = box.y + box.height / 2;
  const x0 = box.x + box.width / 2;

  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: x0, y }] });
  for (let i = 1; i <= 8; i++) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x0 - i * 20, y }] });
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });

  // колода из двух карт: после ответа показывается следующая
  await expect(section).toContainText('사랑해');
});
