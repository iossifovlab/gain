import {
  HttpErrorResponse, HttpHandlerFn, HttpRequest, provideHttpClient, withInterceptors,
} from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting, TestRequest } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { CookieService } from 'ngx-cookie-service';
import { config } from 'rxjs';
import { environment } from '../../environments/environment';
import { AppErrorHandler, ClientError } from './app-error-handler';

const clientErrorsUrl = `${environment.apiPath}/client_errors`;

function consoleErrorCalls(...errors: unknown[]): unknown[][] {
  const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
  try {
    const handler = TestBed.inject(AppErrorHandler);
    errors.forEach(error => handler.handleError(error));
    return [...consoleError.mock.calls];
  } finally {
    consoleError.mockRestore();
  }
}

function sentRequests(): TestRequest[] {
  return TestBed.inject(HttpTestingController).match(() => true);
}

function sentReports(): ClientError[] {
  return sentRequests().map(({ request }) => request.body as ClientError);
}

/** Hands the errors to one handler and returns the requests that it sent. */
function requestsFor(...errors: unknown[]): TestRequest[] {
  consoleErrorCalls(...errors);
  return sentRequests();
}

/** Hands the errors to one handler and returns the reports that it sent. */
function reportsFor(...errors: unknown[]): ClientError[] {
  consoleErrorCalls(...errors);
  return sentReports();
}

/** Builds the error that zone.js throws for an unhandled rejection. */
function rejectionError(rejection: unknown): Error {
  return Object.assign(new Error('Uncaught (in promise)'), { rejection: rejection });
}

function loggedText(error: unknown): string[] {
  return consoleErrorCalls(error).map(args => args.map(String).join(' '));
}

describe('AppErrorHandler', () => {
  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        AppErrorHandler,
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: CookieService, useValue: { get: (name: string): string => `cookie ${name}` } },
      ],
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    history.replaceState(null, '', '/');
  });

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

    expect(consoleErrorCalls(error)).toStrictEqual([['ERROR', error]]);
  });

  it('reports an error with one POST of the five fields', () => {
    const error = new TypeError('a is undefined');

    const requests = requestsFor(error);

    expect(requests).toHaveLength(1);
    const [{ request }] = requests;
    expect([request.method, request.url]).toStrictEqual(['POST', clientErrorsUrl]);
    expect(request.body).toStrictEqual({
      name: 'TypeError',
      message: 'a is undefined',
      stack: error.stack,
      url: location.href,
      userAgent: navigator.userAgent,
    });
  });

  it.each([
    ['an HttpErrorResponse', new HttpErrorResponse({ status: 500 })],
    ['a rejection with an HttpErrorResponse', rejectionError(new HttpErrorResponse({ status: 500 }))],
  ])('does not report %s', (_, error) => {
    expect(requestsFor(error)).toStrictEqual([]);
  });

  it('reports the rejection value of an error and logs the error itself', () => {
    const error = rejectionError(new TypeError('a is undefined'));

    const logged = consoleErrorCalls(error);

    const [report] = sentReports();
    expect(logged).toStrictEqual([['ERROR', error]]);
    expect([report.name, report.message]).toStrictEqual(['TypeError', 'a is undefined']);
  });

  it('reports an error with an empty rejection as the error itself', () => {
    const [report] = reportsFor(rejectionError(undefined));

    expect(report.message).toBe('Uncaught (in promise)');
  });

  it.each([
    ['a string', 'boom', 'boom'],
    ['null', null, 'null'],
    ['a plain object', { code: 1 }, '[object Object]'],
    ['a rejection with a string', rejectionError('boom'), 'boom'],
  ])('reports %s as an Error with no stack', (_, value, message) => {
    const [report] = reportsFor(value);

    expect([report.name, report.message, report.stack]).toStrictEqual(['Error', message, '']);
  });

  it('reports an error whose fields are not strings', () => {
    const error = Object.assign(new Error(), { name: 7, message: { code: 1 }, stack: null });

    const [report] = reportsFor(error);

    expect([report.name, report.message, report.stack]).toStrictEqual(['7', '[object Object]', '']);
  });

  it('reports the same error once', () => {
    const reports = reportsFor(new TypeError('a is undefined'), new TypeError('a is undefined'));

    expect(reports).toHaveLength(1);
  });

  it('reports two errors with the same message and different names', () => {
    const reports = reportsFor(new TypeError('x'), new RangeError('x'));

    expect(reports.map(({ name }) => name)).toStrictEqual(['TypeError', 'RangeError']);
  });

  it('reports at most ten errors', () => {
    const errors = Array.from({ length: 11 }, (_, index) => new Error(`error ${index}`));

    expect(reportsFor(...errors)).toHaveLength(10);
  });

  it('cuts each field from the end to its cap', () => {
    history.replaceState(null, '', `/${'p'.repeat(2100)}`);
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('u'.repeat(600));
    const error = Object.assign(new Error(`start${'m'.repeat(1100)}`), {
      name: 'n'.repeat(200),
      stack: `start${'s'.repeat(6000)}`,
    });

    const [report] = reportsFor(error);

    expect(report).toStrictEqual({
      name: 'n'.repeat(128),
      message: `start${'m'.repeat(1019)}`,
      stack: `start${'s'.repeat(5115)}`,
      url: `${location.origin}/${'p'.repeat(2100)}`.slice(0, 2048),
      userAgent: 'u'.repeat(512),
    });
  });

  it('sends no NUL and no half of an emoji that the cut splits', () => {
    const message = `\0${'m'.repeat(1022)}\u{1F600}`;

    const [report] = reportsFor(new Error(message));

    expect(report.message).toBe(`${'m'.repeat(1022)}\uFFFD`);
  });

  it('keeps an emoji that the cut does not split', () => {
    const [report] = reportsFor(new Error('ok \u{1F600}'));

    expect(report.message).toBe('ok \u{1F600}');
  });

  it('sends the page address with no query string and no fragment', () => {
    history.replaceState(null, '', '/jobs?token=secret#top');

    const [report] = reportsFor(new Error('boom'));

    expect(report.url).toBe(`${location.origin}/jobs`);
  });

  it('sends the credentials and the CSRF token of the cookie', () => {
    const [{ request }] = requestsFor(new Error('boom'));

    expect(request.withCredentials).toBe(true);
    expect(request.headers.get('X-CSRFToken')).toBe('cookie csrftoken');
  });

  it('sends the report past the HTTP interceptors', () => {
    const interceptor = vi.fn((request: HttpRequest<unknown>, next: HttpHandlerFn) => next(request));
    TestBed.configureTestingModule({
      providers: [provideHttpClient(withInterceptors([interceptor])), provideHttpClientTesting()],
    });

    const requests = requestsFor(new Error('boom'));

    expect(requests).toHaveLength(1);
    expect(interceptor).not.toHaveBeenCalled();
  });

  it.each([
    ['a 500', (request: TestRequest): void => request.flush('', { status: 500, statusText: 'Server Error' })],
    ['a network error', (request: TestRequest): void => request.error(new ProgressEvent('error'))],
  ])('ignores %s in reply to a report', async(_, reply) => {
    const uncaught = vi.fn();
    const { onUnhandledError } = config;
    config.onUnhandledError = uncaught;
    onTestFinished(() => {
      config.onUnhandledError = onUnhandledError;
    });
    const [request] = requestsFor(new Error('boom'));

    reply(request);
    // rxjs reports an error with no error callback in a timer of 0 ms.
    await new Promise(resolve => {
      setTimeout(resolve, 0);
    });

    expect(uncaught).not.toHaveBeenCalled();
    expect(sentRequests()).toStrictEqual([]);
  });

  it('does not throw for a value that has no string form', () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);

    const handler = TestBed.inject(AppErrorHandler);

    expect(() => handler.handleError(Object.create(null))).not.toThrow();
    expect(consoleError).toHaveBeenCalledTimes(1);
  });
});
