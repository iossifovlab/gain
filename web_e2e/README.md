# web_e2e — Playwright suite for the deployed web stack

End-to-end tests that drive the GAIn web UI in a browser against a
running `web_api` + `web_ui` stack. `tests/` holds the specs, `pages/`
the page objects, `fixtures/` the files the specs upload.

## How it runs

- **CI:** the `gain-web-e2e` Jenkins job (`Jenkinsfile.e2e`, job DSL in
  `jenkins-jobs/e2e.groovy`) brings the stack up from
  `web_infra/compose-jenkins.yaml` and runs the `e2e-tests` service,
  which is *built from this directory* — the specs are baked into the
  image. Editing a spec and re-running `docker compose run e2e-tests`
  without `docker compose build e2e-tests` runs the previous spec
  (gain#1353 found this the hard way). With `CI=1` the suite targets
  `http://frontend`, the compose network's UI service.
- **Type-check and lint gate:** after `Build e2e image`, the stage
  `Type-check and lint e2e specs` runs `npx --no-install tsc --noEmit`
  and `npm run lint` in that image. `npm run lint` runs
  `eslint . --max-warnings 0`, so one warning fails it. A failure of
  either command marks the build UNSTABLE, and the nightly then skips
  `Deploy on pooh`. Run both commands locally before a push.
- **Locally**, against a stack serving the UI on `localhost:4200`:

  ```bash
  npm ci
  npx playwright test              # or: npx playwright test tests/pipeline
  ```

The root `Jenkinsfile` triggers `gain-web-e2e` on every branch but does
not wait for it, so a red e2e run does not fail the parent build — read
the job itself.

The job keeps its last 20 builds across all branches, so fetch the
artifacts of a flaky run at once. `reports/web_e2e/compose.log`
interleaves the frontend Apache log with daphne's access log: an Apache
proxy timeout there marks a request the backend never answered. The
Playwright trace covers only the retry attempt (`trace: 'on-first-retry'`).

Before you read a red build as a regression:

- A build far shorter than the usual 5 to 9 minutes with no test results
  ran nothing, for example after a `docker tag` race on the agent. Re-run
  it; do not bisect the merge under it.
- Some specs create failed jobs on purpose, for example with invalid
  input, and many anonymous jobs from one IP hit the daily job limit. A
  backend `ERROR` line or a 403 is evidence only for the spec that failed.
- Reproduce a flake at `--workers=4`, the CI setting of
  `playwright.config.ts`: some flakes do not show at 1 or 2 workers.
- To reproduce a CI run locally, use the images the build ran:
  `registry.seqpipe.org/gain-web-api:N` and
  `registry.seqpipe.org/gain-web-ui:N`, where `N` is
  the `UPSTREAM_BUILD` parameter, the number of the gain build, not of the
  e2e build. Export them as `BACKEND_IMAGE` and `FRONTEND_IMAGE`, set
  `GRR_ROOT` to the grr-sync root that `web_infra/compose-jenkins.yaml`
  requires, and run compose with your own `-p` project name, so you do not
  collide with the CI stacks on a shared agent.

## Text the specs pin

A `toContainText` / `toHaveText` / `getByText` literal that repeats a
message the **backend** composes is checked without the stack by
`web_api/web_annotation/tests/test_e2e_backend_pins.py`, in the ordinary
`web_api` suite: rewording a registered message fails it naming the spec
that pins the old text, and a sentence-shaped pin it cannot render fails
it until registered with a producer or allow-listed with its origin. The
module docstring says how.

One habit keeps that cheap: pin the refusal clause, not the echo of your
own input (an `AnnotatorInfo` repr or a temp path is the test's input
coming back; see the comment in `tests/pipeline/validation.spec.ts`).
A pin on Markdown the page renders (the annotator modal,
`tests/single-annotation/annotator-modal.spec.ts`) is registered whole
and compared the way `toHaveText` compares, whitespace collapsed on both
sides.

The same test checks each mail subject that a spec gives
`getLinkInEmail`, the subjects in `utils.ts` included (`registerUser`
gives one). The specs and `utils.ts` are scanned, and the `web_api` CI
image copies both. Each subject must be a substring of the `"subject"`
that the backend function sends now, as a MailPit `subject:` search
matches. To add a subject, register it in `SUBJECTS` in that module, with
the function in `web_annotation.utils` that builds the mail. A subject with
no registered producer fails the test, whatever its shape.

## Counts the specs pin

The suite runs against the node-local grr-sync mirrors of the live
`iossifovlab/grr` and `grr_encode`, read as one group
(`grr-definition-dir.yaml`, the GRR shape of production), so a few
assertions pin a *count* that belongs to that group's inventory, not to
the UI: how many resources a search matches, how
many `genome` resources fill a selector, how many `*clinical*` pipelines a
dropdown offers. Those literals are kept on purpose and move the day the
GRR does. Each goes through `expectInventoryCountText` /
`expectInventoryOptionCount` in `utils.ts`, whose failure starts with
`GRR inventory drift` and names what to count against the mirrors; the
helpers' docstring says which failures are drift and which stay UI
failures, and `tests/inventory-pin.spec.ts` pins that contract. A new
inventory pin goes through the same helpers. The unfiltered resource
total is deliberately *not* pinned: it moves whenever a resource of any
type lands.
