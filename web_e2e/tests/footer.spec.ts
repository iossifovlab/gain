import { test, expect, Page } from '@playwright/test';
import { PipelineEditor } from '../pages/pipeline-editor.page';

const FOOTER = 'app-footer';
const FORM_CONTAINER = '#login-container';
const FRONT_PAGES = ['/login', '/register'];
// The icon font that the web UI serves itself (iossifovlab/gain#2641).
const ICON_FONT_PATH = '/assets/fonts/material-symbols-outlined';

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

async function pageWidths(page: Page): Promise<{ scrollWidth: number; clientWidth: number }> {
  return page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
}

async function openFrontPage(page: Page, path: string): Promise<void> {
  await page.goto(path, { waitUntil: 'load' });
  await expect(page.locator(`${FORM_CONTAINER} form`)).toBeVisible();
  await expect(page.locator(FOOTER)).toBeVisible();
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

  for (const frontPage of FRONT_PAGES) {
    test.describe(`on the ${frontPage} page`, () => {
      test('should put the footer at the bottom edge of the window', async({ page }) => {
        await openFrontPage(page, frontPage);

        const sizes = await pageHeights(page);
        expect(sizes.scrollHeight).toBe(sizes.innerHeight);
        await expectFooterAtBottomOfWindow(page);
      });

      test.describe('in a window lower than the form', () => {
        // The acceptance criteria of #2634 name a 1920x400 window. The
        // registration form and the footer together are about 370 px high,
        // so a 400 px window holds them both without a scroll and the
        // scroll assertion below would fail on a correct layout. A 300 px
        // window is lower than the form on both pages. The PR body of
        // #2634 states this change from 400 px to 300 px.
        test.use({ viewport: { width: 1920, height: 300 } });

        test('should scroll to the whole form and put the footer after it', async({ page }) => {
          await openFrontPage(page, frontPage);

          const sizes = await pageHeights(page);
          expect(sizes.scrollHeight).toBeGreaterThan(sizes.innerHeight);
          const submitButton = page.locator(`${FORM_CONTAINER} #login-button`);
          await submitButton.scrollIntoViewIfNeeded();
          await expect(submitButton).toBeVisible();
          await expect(submitButton).toBeInViewport();
          const formContainer = await boxOf(page, FORM_CONTAINER);
          const footer = await boxOf(page, FOOTER);
          expect(footer.y).toBeGreaterThanOrEqual(formContainer.y + formContainer.height);
        });
      });

      test.describe('on a narrow screen', () => {
        test.use({ viewport: { width: 375, height: 812 } });

        test('should not scroll horizontally', async({ page }) => {
          await openFrontPage(page, frontPage);

          const widths = await pageWidths(page);
          expect(widths.scrollWidth).toBeLessThanOrEqual(widths.clientWidth);
        });
      });
    });
  }

  for (const viewport of [{ width: 1920, height: 1080 }, { width: 1676, height: 996 }]) {
    test.describe(`on the single annotation page in a ${viewport.width}x${viewport.height} window`, () => {
      test.use({ viewport });

      test('should fit the page and put the footer at the bottom edge of the window', async({ page }) => {
        await page.goto('/single-annotation', { waitUntil: 'load' });
        await PipelineEditor.waitForLoaded(page);
        await expect(page.locator(FOOTER)).toBeVisible();

        const sizes = await pageHeights(page);
        expect(sizes.scrollHeight).toBe(sizes.innerHeight);
        await expectFooterAtBottomOfWindow(page);
      });
    });
  }

  test.describe('on a narrow screen', () => {
    test.use({ viewport: { width: 375, height: 812 } });

    test('should not scroll the single annotation page horizontally', async({ page }) => {
      // Abort the icon font, so that the status bar has its widest layout:
      // the ligature names of the icons in the fallback font.
      await page.route(`**${ICON_FONT_PATH}*`, route => route.abort());
      const fontFailed = page.waitForEvent(
        'requestfailed', request => request.url().includes(ICON_FONT_PATH)
      );
      await page.goto('/single-annotation', { waitUntil: 'load' });
      await PipelineEditor.waitForLoaded(page);
      await fontFailed;
      await expect(page.locator(FOOTER)).toBeVisible();

      const widths = await pageWidths(page);
      expect(widths.scrollWidth).toBeLessThanOrEqual(widths.clientWidth);
    });
  });
});
