import { test, expect, Page } from '@playwright/test';
import { PipelineEditor } from '../pages/pipeline-editor.page';

const FOOTER = 'app-footer';

async function openAboutPage(page: Page): Promise<void> {
  const aboutResponse = page.waitForResponse(
    resp => resp.url().includes('/api/about') && resp.status() === 200
  );
  await page.goto('/about', { waitUntil: 'load' });
  await aboutResponse;
  await expect(page.locator('#page-content')).toContainText('GAIn: Genomic Annotation Infrastructure');
}

async function boxOf(page: Page, selector: string): Promise<{ y: number; height: number }> {
  const box = await page.locator(selector).boundingBox();
  if (box === null) {
    throw new Error(`${selector} has no bounding box`);
  }
  return box;
}

async function pageHeights(page: Page): Promise<{ scrollHeight: number; innerHeight: number }> {
  return page.evaluate(() => ({
    scrollHeight: document.documentElement.scrollHeight,
    innerHeight: window.innerHeight,
  }));
}

async function expectFooterAtBottomOfWindow(page: Page): Promise<void> {
  const footer = await boxOf(page, FOOTER);
  const innerHeight = await page.evaluate(() => window.innerHeight);
  expect(footer.y + footer.height).toBeCloseTo(innerHeight, 0);
}

test.describe('Footer', () => {
  test('should show the footer on the single annotation page', async({ page }) => {
    await page.goto('/single-annotation', { waitUntil: 'load' });

    await expect(page.locator(FOOTER)).toBeVisible();
    await expect(page.locator(FOOTER)).toContainText('© 2019 Cold Spring Harbor Laboratory');
  });

  test('should have the footer in the login page', async({ page }) => {
    await page.goto('/login', { waitUntil: 'load' });

    await expect(page.locator('app-login')).toBeVisible();
    await expect(page.locator(FOOTER)).toBeAttached();
  });

  test('should have the footer in the register page', async({ page }) => {
    await page.goto('/register', { waitUntil: 'load' });

    await expect(page.locator('app-registration')).toBeVisible();
    await expect(page.locator(FOOTER)).toBeAttached();
  });

  test.describe('on a page shorter than the window', () => {
    test.use({ viewport: { width: 1920, height: 4000 } });

    test('should put the footer at the bottom edge of the window', async({ page }) => {
      await openAboutPage(page);

      const sizes = await pageHeights(page);
      expect(sizes.scrollHeight).toBe(sizes.innerHeight);
      await expectFooterAtBottomOfWindow(page);
    });
  });

  test('should put the footer after the content of a page longer than the window', async({ page }) => {
    await openAboutPage(page);

    const sizes = await pageHeights(page);
    const content = await boxOf(page, '#page-content');
    const footer = await boxOf(page, FOOTER);
    expect(sizes.scrollHeight).toBeGreaterThan(sizes.innerHeight);
    expect(footer.y).toBeGreaterThanOrEqual(content.y + content.height);
  });

  test('should put the footer at the bottom edge of the window without user data', async({ page }) => {
    await page.route('**/api/user_info**', route => route.abort());
    const userInfoFailed = page.waitForEvent(
      'requestfailed', request => request.url().includes('/api/user_info')
    );

    await page.goto('/single-annotation', { waitUntil: 'load' });
    await userInfoFailed;

    await expect(page.locator(FOOTER)).toBeVisible();
    await expect(page.locator('#app-container')).toHaveCount(0);
    await expectFooterAtBottomOfWindow(page);
  });

  test.describe('on a narrow screen', () => {
    test.use({ viewport: { width: 375, height: 812 } });

    test('should not scroll the single annotation page horizontally', async({ page }) => {
      // Abort the icon font, so that the status bar has its widest layout:
      // the ligature names of the icons in the fallback font.
      await page.route('**/materialsymbolsoutlined/**', route => route.abort());
      const fontFailed = page.waitForEvent(
        'requestfailed', request => request.url().includes('materialsymbolsoutlined')
      );
      await page.goto('/single-annotation', { waitUntil: 'load' });
      await PipelineEditor.waitForLoaded(page);
      await fontFailed;
      await expect(page.locator(FOOTER)).toBeVisible();

      const widths = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      }));
      expect(widths.scrollWidth).toBeLessThanOrEqual(widths.clientWidth);
    });
  });
});
