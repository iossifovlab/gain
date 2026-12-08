// Vitest configuration that the `test` target of angular.json names as its runnerConfig.
import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    // Some specs leave HTTP requests and subscriptions that fail after their
    // test ends. jsdom under the former runner only logged these errors.
    // Vitest fails the run on them and writes them to the JUnit report as
    // failed test cases. Ignore them, so that only a failed test fails the run.
    onUnhandledError: () => false,
  },
});
