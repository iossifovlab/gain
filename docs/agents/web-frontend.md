# Web frontend

## GRR info pages: client-side JavaScript and templates

pytest does not cover it (the CI image has no JS runtime). Generate the fixtures, then run the offline Playwright suite; every request is answered from disk inside `page.route` and anything else is aborted (see `info_pages_e2e/README.md`):

```bash
uv run python info_pages_e2e/generate_fixtures.py info_pages_e2e/fixtures
cd info_pages_e2e && npm ci && npx playwright install chromium && npx playwright test
```

`toHaveText` and `toContainText` read `textContent`, so they pass on a hidden element. For an element that ships hidden and must appear, also assert `toBeVisible()`.

## ng update and major Angular bumps in web_ui

`ng update --migrate-only` runs prettier on each file that a migration changes, and `web_ui/.prettierrc.json` forces `"parser": "angular"`, which mangles every migrated `.ts` file. For the run, replace the file with `{"requirePragma": true}`, then restore it. Check the `engines` of `@angular/build` and `@angular/cli` against the Node image of `web_ui/Dockerfile`, `web_ui/Dockerfile.production` and the `Jenkinsfile`.
