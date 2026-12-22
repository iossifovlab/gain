import { ErrorHandler } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { appConfig } from './app.config';
import { AppErrorHandler } from './app-error-handler';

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
});
