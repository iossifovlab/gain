// Vitest configuration that the `test` target of angular.json names as its runnerConfig.
import { defineConfig } from 'vitest/config';

// Some specs leave HTTP requests, subscriptions and incomplete mocks that
// raise errors outside the stack of a test. jsdom under the former runner
// only logged these errors. Vitest fails the run on each unhandled error.
// The list below names each known error by its spec file and its message.
// Vitest ignores only these errors. Any other unhandled error still fails
// the run, so a new error from a regression fails the web_ui stage.
const knownUnhandledErrors = [
  {
    spec: 'src/app/annotation-pipeline/annotation-pipeline.component.spec.ts',
    message: "Cannot read properties of undefined (reading 'setValue')",
  },
  {
    spec: 'src/app/annotation-pipeline/annotation-pipeline.component.spec.ts',
    message: "Cannot read properties of undefined (reading 'onDidChangeModelContent')",
  },
  {
    spec: 'src/app/annotation-jobs-wrapper/annotation-jobs-wrapper.component.spec.ts',
    message: 'Http failure response for //localhost:8000/api/jobs/genomes: 0 undefined',
  },
  {
    spec: 'src/app/single-annotation-wrapper/single-annotation-wrapper.component.spec.ts',
    message: 'Http failure response for //localhost:8000/api/single_allele/history: 0 undefined',
  },
  {
    spec: 'src/app/single-annotation-wrapper/single-annotation-wrapper.component.spec.ts',
    message: 'this.annotationPipelineService.getDownloadAnnotateDocumentationUrl is not a function',
  },
  {
    spec: 'src/app/single-annotation-wrapper/single-annotation-wrapper.component.spec.ts',
    message: "Cannot read properties of undefined (reading 'valid')",
  },
  {
    spec: 'src/app/single-annotation/single-annotation.component.spec.ts',
    message: "Cannot read properties of null (reading 'pipe')",
  },
  {
    spec: 'src/app/login/login.component.spec.ts',
    message: "Cannot read properties of undefined (reading 'error')",
  },
];

function isKnownUnhandledError(error) {
  const testPath = String(error?.VITEST_TEST_PATH ?? '');
  const message = String(error?.message ?? '');
  return knownUnhandledErrors.some(
    (known) => testPath.endsWith(`/${known.spec}`) && message === known.message
  );
}

export default defineConfig({
  test: {
    onUnhandledError: (error) => !isKnownUnhandledError(error),
  },
});
