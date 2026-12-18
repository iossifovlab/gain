import { HttpErrorResponse } from '@angular/common/http';
import { AppErrorHandler } from './app-error-handler';

function loggedText(error: unknown): string[] {
  const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
  try {
    new AppErrorHandler().handleError(error);
    return consoleError.mock.calls.map(args => args.map(String).join(' '));
  } finally {
    consoleError.mockRestore();
  }
}

describe('AppErrorHandler', () => {
  it('logs the status and the path of an HttpErrorResponse with an absolute url', () => {
    const error = new HttpErrorResponse({
      status: 500,
      url: 'http://localhost:8000/api/pipelines/load?id=abc',
    });

    expect(loggedText(error)).toStrictEqual(['ERROR HttpErrorResponse 500 /api/pipelines/load']);
  });

  it.each([
    '//localhost:8000/api/pipelines/load?id=abc#top',
    '/api/pipelines/load?id=abc#top',
  ])('logs only the path of the url %s', url => {
    const error = new HttpErrorResponse({ status: 0, url: url });

    expect(loggedText(error)).toStrictEqual(['ERROR HttpErrorResponse 0 /api/pipelines/load']);
  });

  it('logs unknown for the path of an HttpErrorResponse with no url', () => {
    const error = new HttpErrorResponse({ status: 502, url: undefined });

    expect(loggedText(error)).toStrictEqual(['ERROR HttpErrorResponse 502 unknown']);
  });

  it('logs unknown for the path of an HttpErrorResponse with a url that does not parse', () => {
    const error = new HttpErrorResponse({ status: 500, url: 'http://[' });

    expect(loggedText(error)).toStrictEqual(['ERROR HttpErrorResponse 500 unknown']);
  });

  it('hands each other error to the default ErrorHandler', () => {
    const error = new TypeError('a is undefined');
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);

    try {
      new AppErrorHandler().handleError(error);

      expect(consoleError.mock.calls).toStrictEqual([['ERROR', error]]);
    } finally {
      consoleError.mockRestore();
    }
  });
});
