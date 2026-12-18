import { test, expect, Page } from '@playwright/test';
import { PipelineEditor } from '../pages/pipeline-editor.page';
import { getRandomString, loginUser, registerUser } from '../utils';

const FOOTER = 'app-footer';
const FORM_CONTAINER = '#login-container';
const FRONT_PAGES = ['/login', '/register'];
// The icon font that the web UI serves itself (iossifovlab/gain#2641).
const ICON_FONT_PATH = '/assets/fonts/material-symbols-outlined';
const SINGLE_ANNOTATION_PAGE = '/single-annotation';
const ANNOTATION_JOBS_PAGE = '/annotation-jobs';
const PIPELINE = 'app-annotation-pipeline';
const ANNOTATION_COMPONENT = '#annotation-component';
// The largest difference between two lengths that the layout tests accept.
const ONE_PIXEL = 1;
const HISTORY = '#history-table';
const TOGGLE_HISTORY = '#toggle-history';
const HISTORY_HEADER = `${HISTORY} #history-header`;
const HISTORY_EMPTY_STATE = `${HISTORY} #empty-state`;
const HISTORY_GRID = `${HISTORY} #grid-container`;
const HISTORY_NOTE = `${HISTORY} #note`;
// More History rows than an open panel shows on a 1920x1080 window.
const LONG_HISTORY_LENGTH = 60;
// A content column taller than the pipeline column and a 1080 px window.
const TALL_CONTENT_HEIGHT = 2000;
// The smallest width of an open History panel on a wide screen (#2722).
const MIN_OPEN_HISTORY_WIDTH = 250;
// The largest difference between the vertical centers of the icon and the
// title of the History panel.
const TWO_PIXELS = 2;

type Box = { x: number; y: number; width: number; height: number };

async function openAboutPage(page: Page): Promise<void> {
  const aboutResponse = page.waitForResponse(
    resp => resp.url().includes('/api/about') && resp.status() === 200
  );
  await page.goto('/about', { waitUntil: 'load' });
  await aboutResponse;
  await expect(page.locator('#page-content')).toContainText('GAIn: Genomic Annotation Infrastructure');
}

async function boxOf(page: Page, selector: string): Promise<Box> {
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

async function openAnnotationPage(page: Page, path: string): Promise<void> {
  await page.goto(path, { waitUntil: 'load' });
  await PipelineEditor.waitForLoaded(page);
  await expect(page.locator(FOOTER)).toBeVisible();
}

async function computedStyleOf(page: Page, selector: string, property: string): Promise<string> {
  return page.locator(selector).evaluate(
    (element, name) => getComputedStyle(element).getPropertyValue(name), property
  );
}

function expectWithinOnePixel(actual: number, expected: number): void {
  expect(Math.abs(actual - expected)).toBeLessThanOrEqual(ONE_PIXEL);
}

// The space from the bottom of the pipeline editor to the top of the
// annotation component, when the two stack on a narrow screen.
async function stackedGap(page: Page): Promise<number> {
  const pipeline = await boxOf(page, PIPELINE);
  const component = await boxOf(page, ANNOTATION_COMPONENT);
  return component.y - (pipeline.y + pipeline.height);
}

async function loginNewUser(page: Page): Promise<void> {
  const email = getRandomString() + '@email.com';
  const password = 'aaabbb';
  await registerUser(page, email, password);
  await loginUser(page, email, password);
}

function intersects(first: Box, second: Box): boolean {
  return first.x < second.x + second.width &&
    second.x < first.x + first.width &&
    first.y < second.y + second.height &&
    second.y < first.y + first.height;
}

function verticalCenter(box: Box): number {
  return box.y + box.height / 2;
}

// The toggle icon and the title of the History panel are in one row: the
// two have the same vertical center, and the title is right of the icon.
async function expectHistoryIconAndTitleInOneRow(page: Page): Promise<void> {
  const icon = await boxOf(page, TOGGLE_HISTORY);
  const title = await boxOf(page, HISTORY_HEADER);
  expect(Math.abs(verticalCenter(icon) - verticalCenter(title))).toBeLessThanOrEqual(TWO_PIXELS);
  expect(title.x).toBeGreaterThanOrEqual(icon.x + icon.width);
}

// The layout of an open, empty History panel on a wide screen.
async function expectEmptyHistoryLayout(page: Page): Promise<void> {
  await expect(page.locator(TOGGLE_HISTORY)).toBeVisible();
  await expect(page.locator(HISTORY_HEADER)).toBeVisible();
  await expect(page.locator(HISTORY_EMPTY_STATE)).toBeVisible();

  const icon = await boxOf(page, TOGGLE_HISTORY);
  const emptyState = await boxOf(page, HISTORY_EMPTY_STATE);
  expect(intersects(icon, emptyState)).toBe(false);
  await expectHistoryIconAndTitleInOneRow(page);
  const history = await boxOf(page, HISTORY);
  expect(history.width).toBeGreaterThanOrEqual(MIN_OPEN_HISTORY_WIDTH);
}

// Jobs in the shape that `Job.fromJsonArray` of the web UI reads.
function mockJobs(count: number): object[] {
  return Array.from({ length: count }, (_, index) => index + 1).map(id => ({
    id,
    name: `mock-job-${id}`,
    created: '2026-01-01T00:00:00Z',
    owner: 'mock@email.com',
    status: 'success',
    duration: 1,
    result_filename: `mock-job-${id}.tsv`,
    size: '1 KB',
    error: '',
  }));
}

// Answer only a GET of the exact path `/api/jobs` with `count` jobs. The
// requests to `/api/jobs/*` go to the backend.
async function mockJobsList(page: Page, count: number): Promise<void> {
  await page.route(
    url => url.pathname === '/api/jobs',
    async route => {
      if (route.request().method() !== 'GET') {
        await route.fallback();
        return;
      }
      await route.fulfill({ status: 200, json: mockJobs(count) });
    }
  );
}

// Variants in the shape that `AnnotatableHistory.fromJsonArray` of the web
// UI reads, each with its own `id`.
function mockAnnotatables(count: number): object[] {
  return Array.from({ length: count }, (_, index) => index + 1).map(id => ({
    id,
    allele: `chr1 ${id} A G`,
    note: '',
  }));
}

// Answer only a GET of the exact path `/api/single_allele/history` with
// `count` variants.
async function mockAnnotatablesHistory(page: Page, count: number): Promise<void> {
  await page.route(
    url => url.pathname === '/api/single_allele/history',
    async route => {
      if (route.request().method() !== 'GET') {
        await route.fallback();
        return;
      }
      await route.fulfill({ status: 200, json: mockAnnotatables(count) });
    }
  );
}

// The page fits the window, the footer is at the bottom edge of the window,
// and the History panel ends no lower than the pipeline column.
async function expectHistoryWithinPipelineColumn(page: Page): Promise<void> {
  const sizes = await pageHeights(page);
  expect(sizes.scrollHeight).toBe(sizes.innerHeight);
  await expectFooterAtBottomOfWindow(page);
  const history = await boxOf(page, HISTORY);
  const pipeline = await boxOf(page, PIPELINE);
  expect(history.y + history.height).toBeLessThanOrEqual(pipeline.y + pipeline.height + ONE_PIXEL);
}

// Scroll the History table to its last row. The header row of the table,
// the title row of the panel and the note under the table stay in place.
// The checks compare bounding boxes, because `toBeVisible` ignores the
// clipping of a scroll box.
async function expectHistoryTableScrollsToLastRow(page: Page, rowSelector: string): Promise<void> {
  const iconBefore = await boxOf(page, TOGGLE_HISTORY);
  const titleBefore = await boxOf(page, HISTORY_HEADER);
  const lastRow = `${HISTORY_GRID} ${rowSelector} >> nth=-1`;

  await page.locator(lastRow).scrollIntoViewIfNeeded();

  const scrollTop = await page.locator(HISTORY_GRID).evaluate(element => element.scrollTop);
  expect(scrollTop).toBeGreaterThan(0);
  const grid = await boxOf(page, HISTORY_GRID);
  const header = await boxOf(page, `${HISTORY_GRID} .grid-header >> nth=0`);
  expectWithinOnePixel(header.y, grid.y);
  const lastRowBox = await boxOf(page, lastRow);
  expect(lastRowBox.y + lastRowBox.height).toBeLessThanOrEqual(grid.y + grid.height);
  expectWithinOnePixel((await boxOf(page, TOGGLE_HISTORY)).y, iconBefore.y);
  expectWithinOnePixel((await boxOf(page, HISTORY_HEADER)).y, titleBefore.y);
  await expect(page.locator(HISTORY_NOTE)).toBeInViewport({ ratio: 1 });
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

    test('should not scroll the annotation jobs page horizontally', async({ page }) => {
      await page.route(`**${ICON_FONT_PATH}*`, route => route.abort());
      const fontFailed = page.waitForEvent(
        'requestfailed', request => request.url().includes(ICON_FONT_PATH)
      );
      await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);
      await fontFailed;

      const widths = await pageWidths(page);
      expect(widths.scrollWidth).toBeLessThanOrEqual(widths.clientWidth);
    });
  });

  for (const viewport of [{ width: 1920, height: 1080 }, { width: 1676, height: 996 }]) {
    test.describe(`on the annotation jobs page in a ${viewport.width}x${viewport.height} window`, () => {
      test.use({ viewport });

      test('should fit the page of an anonymous user above the footer', async({ page }) => {
        await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);

        const sizes = await pageHeights(page);
        expect(sizes.scrollHeight).toBe(sizes.innerHeight);
        await expectFooterAtBottomOfWindow(page);
      });

      test('should fit the page of a new user with an empty history above the footer', async({ page }) => {
        await loginNewUser(page);

        await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);
        await expect(page.locator(HISTORY_EMPTY_STATE)).toBeVisible();

        const sizes = await pageHeights(page);
        expect(sizes.scrollHeight).toBe(sizes.innerHeight);
        await expectFooterAtBottomOfWindow(page);
      });
    });
  }

  test.describe('on a wide screen', () => {
    test.use({ viewport: { width: 1920, height: 1080 } });

    test('should give both annotation pages the same layout', async({ page }) => {
      await openAnnotationPage(page, SINGLE_ANNOTATION_PAGE);
      const singlePipeline = await boxOf(page, PIPELINE);
      const singleComponent = await boxOf(page, ANNOTATION_COMPONENT);
      const wrapperMargin = await computedStyleOf(page, '#wrapper-container', 'margin-top');
      const containerGap = await computedStyleOf(page, '#annotation-container', 'column-gap');
      const contentPadding = parseFloat(
        await computedStyleOf(page, '#single-annotation-container', 'padding-left')
      );

      await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);
      const jobsPipeline = await boxOf(page, PIPELINE);
      const jobsComponent = await boxOf(page, ANNOTATION_COMPONENT);
      const uploadField = await boxOf(page, '#file-upload-field');

      for (const edge of ['x', 'y', 'width', 'height'] as const) {
        expectWithinOnePixel(jobsPipeline[edge], singlePipeline[edge]);
      }
      expectWithinOnePixel(jobsComponent.x, singleComponent.x);
      expect(wrapperMargin).toBe('20px');
      expect(containerGap).toBe('10px');
      expectWithinOnePixel(uploadField.x - jobsComponent.x, contentPadding);
    });

    test('should show the empty history of the annotation jobs page beside its toggle icon', async({ page }) => {
      await loginNewUser(page);

      await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);

      await expect(page.locator(HISTORY_EMPTY_STATE)).toHaveText('No annotation jobs yet.');
      await expectEmptyHistoryLayout(page);
    });

    test('should show the empty history of the single annotation page beside its toggle icon', async({ page }) => {
      await loginNewUser(page);

      await openAnnotationPage(page, SINGLE_ANNOTATION_PAGE);

      await expect(page.locator(HISTORY_EMPTY_STATE)).toHaveText('No variants annotated yet.');
      await expectEmptyHistoryLayout(page);
    });

    test('should put the toggle icon beside the title of a history with jobs', async({ page }) => {
      await loginNewUser(page);
      await mockJobsList(page, 3);

      await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);

      await expect(page.locator(HISTORY_GRID)).toBeVisible();
      await expect(page.locator(`${HISTORY_GRID} .job-name`)).toHaveCount(3);
      await expectHistoryIconAndTitleInOneRow(page);
      const icon = await boxOf(page, TOGGLE_HISTORY);
      const grid = await boxOf(page, HISTORY_GRID);
      expect(intersects(icon, grid)).toBe(false);
    });

    test('should scroll a long history of jobs inside the panel', async({ page }) => {
      await loginNewUser(page);
      await mockJobsList(page, LONG_HISTORY_LENGTH);

      await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);
      await expect(page.locator(`${HISTORY_GRID} .job-name`)).toHaveCount(LONG_HISTORY_LENGTH);

      await expectHistoryWithinPipelineColumn(page);
      await expectHistoryTableScrollsToLastRow(page, '.job-name');
    });

    test('should scroll a long history of variants inside the panel', async({ page }) => {
      await loginNewUser(page);
      await mockAnnotatablesHistory(page, LONG_HISTORY_LENGTH);

      await openAnnotationPage(page, SINGLE_ANNOTATION_PAGE);
      await expect(page.locator(`${HISTORY_GRID} .annotatable-cell`)).toHaveCount(LONG_HISTORY_LENGTH);

      await expectHistoryWithinPipelineColumn(page);
      await expectHistoryTableScrollsToLastRow(page, '.annotatable-cell');
    });

    test('should scroll a focused control of the first job to below the sticky header row', async({ page }) => {
      await loginNewUser(page);
      await mockJobsList(page, LONG_HISTORY_LENGTH);
      await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);
      await expect(page.locator(`${HISTORY_GRID} .job-name`)).toHaveCount(LONG_HISTORY_LENGTH);
      await page.locator(`${HISTORY_GRID} .job-name >> nth=-1`).scrollIntoViewIfNeeded();
      const firstInfoButton = page.locator(`${HISTORY_GRID} .info-icon >> nth=0`);

      await firstInfoButton.focus();

      await expect(firstInfoButton).toBeFocused();
      const header = await boxOf(page, `${HISTORY_GRID} .grid-header >> nth=0`);
      const button = await boxOf(page, `${HISTORY_GRID} .info-icon >> nth=0`);
      expect(button.y).toBeGreaterThanOrEqual(header.y + header.height - ONE_PIXEL);
    });

    test('should keep a long history within the pipeline column beside a tall content column', async({ page }) => {
      await loginNewUser(page);
      await mockAnnotatablesHistory(page, LONG_HISTORY_LENGTH);
      await openAnnotationPage(page, SINGLE_ANNOTATION_PAGE);
      await expect(page.locator(`${HISTORY_GRID} .annotatable-cell`)).toHaveCount(LONG_HISTORY_LENGTH);

      // A long report of a single annotation makes the content column
      // taller than the pipeline column and the window.
      await page.addStyleTag({ content: `${ANNOTATION_COMPONENT} { min-height: ${TALL_CONTENT_HEIGHT}px; }` });
      // The injected style made the content column taller than the pipeline
      // column and the window. Otherwise the check below has no case to test.
      const content = await boxOf(page, ANNOTATION_COMPONENT);
      const pipelineColumn = await boxOf(page, PIPELINE);
      expect(content.height).toBeGreaterThan(pipelineColumn.height);
      const sizes = await pageHeights(page);
      expect(sizes.scrollHeight).toBeGreaterThan(sizes.innerHeight);

      await expect.poll(async() => {
        const history = await boxOf(page, HISTORY);
        const pipeline = await boxOf(page, PIPELINE);
        return history.y + history.height - (pipeline.y + pipeline.height);
      }).toBeLessThanOrEqual(ONE_PIXEL);
    });

    test('should show only the toggle icon in a closed history', async({ page }) => {
      await loginNewUser(page);
      await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);
      await expect(page.locator(HISTORY_EMPTY_STATE)).toBeVisible();

      await page.locator(TOGGLE_HISTORY).click();

      await expect(page.locator(HISTORY_HEADER)).not.toBeVisible();
      await expect(page.locator(HISTORY_EMPTY_STATE)).not.toBeVisible();
      await expect(page.locator(TOGGLE_HISTORY)).toBeVisible();
      const history = await boxOf(page, HISTORY);
      expect(history.width).toBeLessThan(MIN_OPEN_HISTORY_WIDTH);
    });
  });

  test.describe('on a screen from 600 px to 1200 px wide', () => {
    test.use({ viewport: { width: 1024, height: 768 } });

    for (const path of [SINGLE_ANNOTATION_PAGE, ANNOTATION_JOBS_PAGE]) {
      test(`should put 40 px between the pipeline and the content of ${path}`, async({ page }) => {
        await openAnnotationPage(page, path);

        const gap = await stackedGap(page);
        expectWithinOnePixel(gap, 40);
      });

      test(`should show the empty history of ${path} in full width without the toggle icon`, async({ page }) => {
        await loginNewUser(page);

        await openAnnotationPage(page, path);

        await expect(page.locator(TOGGLE_HISTORY)).not.toBeVisible();
        await expect(page.locator(HISTORY_HEADER)).toBeVisible();
        await expect(page.locator(HISTORY_EMPTY_STATE)).toBeVisible();
        const history = await boxOf(page, HISTORY);
        const wrapper = await boxOf(page, '#wrapper-container');
        expectWithinOnePixel(history.width, wrapper.width);
      });
    }

    test('should show the whole long history of jobs and scroll the page', async({ page }) => {
      await loginNewUser(page);
      await mockJobsList(page, LONG_HISTORY_LENGTH);

      await openAnnotationPage(page, ANNOTATION_JOBS_PAGE);
      await expect(page.locator(`${HISTORY_GRID} .job-name`)).toHaveCount(LONG_HISTORY_LENGTH);

      const grid = await page.locator(HISTORY_GRID).evaluate(
        element => ({ scrollHeight: element.scrollHeight, clientHeight: element.clientHeight })
      );
      expect(grid.scrollHeight).toBe(grid.clientHeight);
      const lastJob = await boxOf(page, `${HISTORY_GRID} .job-name >> nth=-1`);
      const history = await boxOf(page, HISTORY);
      expect(lastJob.y + lastJob.height).toBeLessThanOrEqual(history.y + history.height);
      const sizes = await pageHeights(page);
      expect(sizes.scrollHeight).toBeGreaterThan(sizes.innerHeight);
    });
  });
});
