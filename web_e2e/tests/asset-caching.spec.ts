import { test, expect, type APIRequestContext } from '@playwright/test';

// Cache headers of the production Apache config (web_ui/httpd.conf),
// iossifovlab/gain#2426. The files under /assets/ keep their names across
// builds, so they must revalidate. Only the hashed bundles at the document
// root may be `immutable`. The files under /static/ revalidate for the same
// reason (iossifovlab/gain#2427).

// The URL of the Monaco tree. It moved away from /assets/monaco/min, so that a
// browser that still holds the old files as `immutable` never asks for them.
const MONACO_VS = '/assets/monaco-editor/min/vs';

// Monaco files that keep the same name across Monaco versions.
const STABLE_MONACO_FILES = [
  'loader.js',
  'editor/editor.main.js',
  'basic-languages/monaco.contribution.js',
  'nls.messages-loader.js',
];

// Django static files that `collectstatic` copies with unhashed names.
const STABLE_STATIC_FILES = [
  'rest_framework/css/bootstrap.min.css',
  'admin/css/base.css',
];

// The name of the hashed main bundle, read from the script tag of index.html.
async function hashedMainBundle(request: APIRequestContext): Promise<string> {
  const indexHtml = await (await request.get('/index.html')).text();
  const mainBundle = indexHtml.match(/src="(main-[A-Za-z0-9]+\.js)"/);
  if (mainBundle === null) {
    throw new Error('index.html names no main-*.js bundle');
  }
  return mainBundle[1];
}

test.describe('Cache headers of the frontend', () => {
  // Only the production frontend image (CI=1, baseURL http://frontend)
  // sends these headers. The ng dev server applies neither the Apache
  // config nor the output hashing.
  test.skip(
    process.env.CI !== '1',
    'needs the production frontend image (web_ui/httpd.conf)'
  );

  for (const file of STABLE_MONACO_FILES) {
    test(`Monaco ${file} revalidates`, async({ request }) => {
      const response = await request.head(`${MONACO_VS}/${file}`);

      expect(response.status()).toBe(200);
      // The SPA fallback answers an unknown path with index.html, which
      // also revalidates. Check that Apache served the script itself.
      expect(response.headers()['content-type']).toContain('javascript');
      const cacheControl = response.headers()['cache-control'];
      expect(cacheControl).toContain('no-cache');
      expect(cacheControl).not.toContain('immutable');
      expect(response.headers()['etag']).toBeTruthy();
    });
  }

  // The Django static files under /static/ keep their names across Django
  // and DRF upgrades, so they must revalidate (iossifovlab/gain#2427).
  for (const file of STABLE_STATIC_FILES) {
    test(`static ${file} revalidates`, async({ request }) => {
      const response = await request.head(`/static/${file}`);

      expect(response.status()).toBe(200);
      const cacheControl = response.headers()['cache-control'];
      expect(cacheControl).toContain('no-cache');
      expect(cacheControl).not.toContain('immutable');
      expect(response.headers()['etag']).toBeTruthy();
    });
  }

  test('a static file has no future Expires', async({ request }) => {
    const response = await request.head(
      '/static/rest_framework/css/bootstrap.min.css'
    );

    expect(response.status()).toBe(200);
    // A missing Expires counts as one that equals the Date header.
    const date = response.headers()['date'];
    const expires = response.headers()['expires'] ?? date;
    expect(Date.parse(expires)).toBeLessThanOrEqual(Date.parse(date));
  });

  test('the logo under /assets/ revalidates', async({ request }) => {
    const response = await request.head('/assets/gain-logo.png');

    expect(response.status()).toBe(200);
    expect(response.headers()['content-type']).toBe('image/png');
    const cacheControl = response.headers()['cache-control'];
    expect(cacheControl).toContain('no-cache');
    expect(cacheControl).not.toContain('immutable');
  });

  test('a missing Monaco chunk returns 404', async({ request }) => {
    const response = await request.head(
      `${MONACO_VS}/editor.api-CalNCsUg.js`
    );

    expect(response.status()).toBe(404);
  });

  test('the hashed main bundle stays immutable', async({ request }) => {
    const mainBundle = await hashedMainBundle(request);

    const response = await request.head(`/${mainBundle}`);

    expect(response.status()).toBe(200);
    expect(response.headers()['cache-control']).toBe('public, immutable');
  });

  test('a client route still loads the app', async({ request }) => {
    const response = await request.get('/single-annotation');

    expect(response.status()).toBe(200);
    expect(response.headers()['content-type']).toContain('text/html');
    expect(await response.text()).toContain('<app-root');
  });

  // Apache compresses each .js file. mime.types maps .js to text/javascript,
  // so the DEFLATE list of httpd.conf must name that type
  // (iossifovlab/gain#2652).
  test('the hashed main bundle is sent gzipped', async({ request }) => {
    const mainBundle = await hashedMainBundle(request);

    const response = await request.get(`/${mainBundle}`, {
      headers: { 'Accept-Encoding': 'gzip' },
    });

    expect(response.status()).toBe(200);
    expect(response.headers()['content-encoding']).toBe('gzip');
    expect(response.headers()['vary']).toContain('Accept-Encoding');
    expect(response.headers()['cache-control']).toBe('public, immutable');
  });

  test('a Monaco file is sent gzipped', async({ request }) => {
    const response = await request.get(`${MONACO_VS}/loader.js`, {
      headers: { 'Accept-Encoding': 'gzip' },
    });

    expect(response.status()).toBe(200);
    expect(response.headers()['content-encoding']).toBe('gzip');
    expect(response.headers()['content-type']).toContain('javascript');
    expect(response.headers()['cache-control']).toContain('no-cache');
    expect(response.headers()['etag']).toBeTruthy();
  });

  // mod_deflate must keep the ETag of a gzipped file, or the no-cache files
  // under /assets/ never revalidate to a 304 (iossifovlab/gain#2652).
  test('a gzipped Monaco file revalidates to 304', async({ request }) => {
    const first = await request.get(`${MONACO_VS}/loader.js`, {
      headers: { 'Accept-Encoding': 'gzip' },
    });
    const etag = first.headers()['etag'];
    expect(etag).toBeTruthy();

    const response = await request.get(`${MONACO_VS}/loader.js`, {
      headers: { 'Accept-Encoding': 'gzip', 'If-None-Match': etag },
    });

    expect(response.status()).toBe(304);
  });

  // Apache sends brotli when the request accepts br (iossifovlab/gain#2708).
  test('the hashed main bundle is sent with brotli', async({ request }) => {
    const mainBundle = await hashedMainBundle(request);

    const response = await request.get(`/${mainBundle}`, {
      headers: { 'Accept-Encoding': 'br, gzip' },
    });

    expect(response.status()).toBe(200);
    expect(response.headers()['content-encoding']).toBe('br');
    expect(response.headers()['vary']).toContain('Accept-Encoding');
    expect(response.headers()['cache-control']).toBe('public, immutable');
  });

  // mod_brotli must keep the ETag of a brotli file, or the no-cache files
  // under /assets/ never revalidate to a 304 (iossifovlab/gain#2708).
  test('a brotli Monaco file revalidates to 304', async({ request }) => {
    const first = await request.get(`${MONACO_VS}/loader.js`, {
      headers: { 'Accept-Encoding': 'br, gzip' },
    });
    expect(first.headers()['content-encoding']).toBe('br');
    const etag = first.headers()['etag'];
    expect(etag).toBeTruthy();

    const response = await request.get(`${MONACO_VS}/loader.js`, {
      headers: { 'Accept-Encoding': 'br, gzip', 'If-None-Match': etag },
    });

    expect(response.status()).toBe(304);
  });

  test('the hashed main bundle is sent plain without gzip', async({
    request,
  }) => {
    const mainBundle = await hashedMainBundle(request);

    const response = await request.get(`/${mainBundle}`, {
      headers: { 'Accept-Encoding': 'identity' },
    });

    expect(response.status()).toBe(200);
    expect(response.headers()['content-encoding']).toBeUndefined();
    expect(response.headers()['cache-control']).toBe('public, immutable');
  });

  test('index.html is never cached', async({ request }) => {
    const response = await request.get('/index.html');

    expect(response.headers()['cache-control']).toBe(
      'no-store, no-cache, must-revalidate'
    );
  });
});
