import { test, expect } from '@playwright/test';
import { registerUser } from '../utils';

// Contract test for the `registerUser` helper (gain#2824). It serves the
// register page and the answer itself, so it needs no backend.

const REGISTER_PAGE = `
  <input id="email"><input id="password" type="password">
  <button onclick="fetch('/api/register', { method: 'POST' })">Create</button>`;

test('registerUser fails at once and names the status when the registration answers 500', async({ page }) => {
  await page.route('**/register', route => route.fulfill({ contentType: 'text/html', body: REGISTER_PAGE }));
  await page.route('**/api/register', route => route.fulfill({ status: 500 }));

  const start = Date.now();
  const failure = registerUser(page, 'user@email.com', 'aaabbb');

  await expect(failure).rejects.toThrow(/Received:.*500/);
  expect(Date.now() - start).toBeLessThan(5000);
});
