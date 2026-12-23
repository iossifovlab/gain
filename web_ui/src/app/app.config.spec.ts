import { ErrorHandler } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { appConfig } from './app.config';
import { AppErrorHandler } from './app-error-handler';
import { NGX_MONACO_EDITOR_CONFIG, NgxMonacoEditorConfig } from 'ngx-monaco-editor-v2';
import { ignoreErrorsOfTerminatedWorkers } from './monaco-worker-errors';

describe('appConfig', () => {
  it('provides AppErrorHandler as the ErrorHandler', () => {
    TestBed.configureTestingModule({ providers: appConfig.providers });

    expect(TestBed.inject(ErrorHandler)).toBeInstanceOf(AppErrorHandler);
  });

  it('hands an unhandled rejection of the window to AppErrorHandler', () => {
    const handleError = vi.spyOn(AppErrorHandler.prototype, 'handleError').mockImplementation(() => undefined);
    onTestFinished(() => {
      handleError.mockRestore();
    });
    TestBed.configureTestingModule({
      providers: appConfig.providers,
      rethrowApplicationErrors: false,
    });
    TestBed.inject(ErrorHandler);
    const reason = new TypeError('a is undefined');

    // jsdom has no PromiseRejectionEvent.
    window.dispatchEvent(Object.assign(new Event('unhandledrejection', { cancelable: true }), { reason: reason }));

    expect(handleError.mock.calls).toStrictEqual([[reason]]);
  });

  it('ignores the errors of terminated workers once Monaco loads', () => {
    TestBed.configureTestingModule({ providers: appConfig.providers });

    const config = TestBed.inject<NgxMonacoEditorConfig>(NGX_MONACO_EDITOR_CONFIG);

    expect(config.onMonacoLoad).toBe(ignoreErrorsOfTerminatedWorkers);
  });
});
