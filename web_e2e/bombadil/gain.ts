// The Bombadil specification of the GAIn web UI (gain#2689).
//
// The "Explore" stage of web_e2e/Jenkinsfile.e2e runs it against the
// e2e stack. scripts/bombadil_explore.sh runs `bombadil browser test ...
// http://127.0.0.1:8080/single-annotation web_e2e/bombadil/gain.ts`,
// through a socat forward to the frontend: Bombadil 0.8.x drops each
// script on an origin that is not 127.0.0.1 or *.localhost
// (antithesishq/bombadil#483). Bombadil reads every property and every
// action generator that this module exports.
//
// The Playwright tsconfig and the eslint config exclude this folder.
// Bombadil bundles the spec itself and supplies the
// @antithesishq/bombadil modules, which package.json does not install.
import { always, eventually, now } from '@antithesishq/bombadil';
import { isAction } from '@antithesishq/bombadil/actions';
import {
  actions,
  extract,
  registerCustomAction,
  weighted,
} from '@antithesishq/bombadil/browser';
import {
  clicks,
  inputs,
  navigation,
  scroll,
  waitOnce,
} from '@antithesishq/bombadil/browser/defaults/actions';

export {
  noConsoleErrors,
  noUncaughtExceptions,
  noUnhandledPromiseRejections,
} from '@antithesishq/bombadil/browser/defaults/properties';

// Properties

// Each request of the page that got a 5xx response. The entries of the
// Resource Timing API stay for the life of the page, so each state
// after the first 5xx violates the property until a navigation.
// Chromium keeps only 250 resource entries by default, and the SPA loads
// no new document on a route change, so raise the cap of each document.
const RESOURCE_TIMING_BUFFER_SIZE = 100000;

const serverErrors = extract((state) => {
  state.window.performance.setResourceTimingBufferSize(
    RESOURCE_TIMING_BUFFER_SIZE,
  );
  const entries = [
    ...state.window.performance.getEntriesByType('navigation'),
    ...state.window.performance.getEntriesByType('resource'),
  ] as PerformanceResourceTiming[];
  return entries
    .filter((entry) => entry.responseStatus >= 500)
    .map((entry) => `${entry.responseStatus} ${entry.name}`);
});

export const noServerErrors = always(
  () => serverErrors.current.length === 0,
);

// The single-annotation page shows "Loading..." while it annotates. The
// status bar of the editor shows an ellipsis while the backend checks
// the pipeline.
const loading = extract((state) => {
  if (state.document.querySelector('#loading-text') !== null) {
    return true;
  }
  const items = state.document.querySelectorAll('#status-bar .status-item');
  return Array.from(items).some(
    (item) => (item.textContent ?? '').includes('…'),
  );
});

export const loadingSettles = always(
  now(() => loading.current).implies(
    eventually(() => !loading.current).within(120, 'seconds'),
  ),
);

// Text of a proxy page or of a server error, which the UI must not put
// in an error message as it is.
const RAW_ERROR = new RegExp(
  [
    '<html',
    '<!doctype',
    'Bad Gateway',
    'Gateway Time-?out',
    'Service Unavailable',
    'Internal Server Error',
    'Http failure response',
    'Traceback \\(most recent call last\\)',
    'nginx',
  ].join('|'),
  'i',
);

const errorMessages = extract((state) =>
  Array.from(state.document.querySelectorAll('.error-message')).map(
    (element) => element.textContent ?? '',
  ),
);

export const noRawErrorText = always(() =>
  errorMessages.current.every((text) => !RAW_ERROR.test(text)),
);

// Custom actions

// backend-e2e-setup of web_infra/compose-jenkins.yaml creates this user.
const USER_EMAIL = 'extra_units_user@email.com';
const USER_PASSWORD = 'secret';

// The form of /login. The form of /register also has #email and
// #password, but its password input has autocomplete="new-password".
const LOGIN_FORM =
  'form:has(#email):has(#password[autocomplete="current-password"])';

const login = registerCustomAction(
  'login',
  async (document) => {
    // The header also has a #login-button, so submit the form itself.
    const form = document.querySelector<HTMLFormElement>(LOGIN_FORM);
    const email = form?.querySelector<HTMLInputElement>('#email');
    const password = form?.querySelector<HTMLInputElement>('#password');
    if (!form || !email || !password) {
      throw new Error('The login form is not on the page');
    }
    email.value = USER_EMAIL;
    password.value = USER_PASSWORD;
    form.requestSubmit();
  },
);

type MonacoWindow = Window & {
  monaco?: {
    editor: { getModels(): { setValue(text: string): void }[] };
  };
};

const setPipeline = registerCustomAction(
  'setPipeline',
  async (_document, window, text: string) => {
    const models = (window as MonacoWindow).monaco?.editor.getModels() ?? [];
    if (models.length === 0) {
      throw new Error('The pipeline editor has no model');
    }
    models[0].setValue(text);
  },
);

const annotate = registerCustomAction(
  'annotate',
  async (document, window, annotatable: string) => {
    const input = document.querySelector<HTMLInputElement>(
      '#annotation-wrapper input[type=text]',
    );
    if (!input) {
      throw new Error('The annotatable input is not on the page');
    }
    input.focus();
    input.value = annotatable;
    input.dispatchEvent(new window.Event('input', { bubbles: true }));
    input.dispatchEvent(
      new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true }),
    );
  },
);

// Pipelines of the hg38, hg19 and gene score resources of the e2e GRR.
// No pipeline lifts a variant over from one species to another.
const PIPELINES = [
  'preamble:\n' +
    '  input_reference_genome: hg38/genomes/GRCh38-hg38\n' +
    'annotators:\n' +
    '- allele_score:\n' +
    '    resource_id: hg38/scores/CADD_v1.7\n',
  '- position_score:\n' +
    '    resource_id: hg38/scores/phastCons100way\n',
  '- allele_score:\n' +
    '    resource_id: hg38/scores/ClinVar_20240730\n',
  '- allele_score:\n' +
    '    resource_id: hg19/scores/CADD\n',
  '- effect_annotator:\n' +
    '    gene_models: hg38/gene_models/GENCODE/48/basic/PRI\n' +
    '    genome: hg38/genomes/GRCh38.p14\n' +
    '    attributes:\n' +
    '    - worst_effect\n' +
    '    - name: gene_list\n' +
    '      internal: true\n' +
    '- gene_score_annotator:\n' +
    '    resource_id: gene_properties/gene_scores/SFARI_gene_score_2024_Q1\n' +
    '    input_gene_list: gene_list\n' +
    '    attributes:\n' +
    '    - name: SFARI_gene_score\n' +
    '      source: SFARI Gene Score\n',
];

const ANNOTATABLES = [
  'chr1 11796321 G A',
  'chr1:11796321:G:A',
  'chr1 11796321 G>A',
  'chr1 11796321 11800000',
  'chr1:11796321',
  'chr17 43045712 T C',
  'chrX 154030912 C T',
];

const page = extract((state) => ({
  loginForm: state.document.querySelector(LOGIN_FORM) !== null,
  editor:
    (state.window as MonacoWindow).monaco !== undefined &&
    state.document.querySelector('#pipeline-editor') !== null,
  dialog: state.document.querySelector('mat-dialog-container') !== null,
  annotatableInput:
    state.document.querySelector('#annotation-wrapper input[type=text]') !==
    null,
}));

export const loginActions = actions(() =>
  page.current.loginForm ? [login()] : [],
);

export const pipelineActions = actions(() =>
  page.current.editor && !page.current.dialog
    ? PIPELINES.map((text) => setPipeline(text))
    : [],
);

export const annotateActions = actions(() =>
  page.current.annotatableInput
    ? ANNOTATABLES.map((annotatable) => annotate(annotatable))
    : [],
);

// Default actions

// A click on one of these controls ends the session, deletes a pipeline
// or a job, or leaves the UI.
const FORBIDDEN_IDS = new Set([
  'logout-button',
  'delete-button',
  'confirm-delete',
  'register-button',
  'register-link',
]);
const FORBIDDEN_TEXT = /\b(logout|log out|delete|register)\b/i;

export const safeClicks = clicks.filter((action) => {
  if (!isAction(action, 'Click')) {
    return true;
  }
  const { id, href, accessibleName, textContent } = action.Click.fingerprint;
  if (id !== null && FORBIDDEN_IDS.has(id)) {
    return false;
  }
  if (href !== null && (href.includes('/api/') || href.includes('register'))) {
    return false;
  }
  return ![accessibleName, textContent].some(
    (text) => text !== null && FORBIDDEN_TEXT.test(text),
  );
});

export const defaultActions = weighted([
  [10, inputs],
  [5, scroll],
  [2, navigation],
  [1, waitOnce],
]);
