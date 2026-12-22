import { HttpBackend, HttpErrorResponse, HttpHeaders, HttpRequest } from '@angular/common/http';
import { ErrorHandler, inject, Injectable } from '@angular/core';
import { CookieService } from 'ngx-cookie-service';
import { environment } from '../../environments/environment';

/** The number of distinct errors that one page load reports. */
const maxReports = 10;

/**
 * The ErrorHandler of the app: it handles each unhandled error.
 *
 * An HttpErrorResponse is logged as `ERROR HttpErrorResponse <status> <path>`.
 * The production build minifies the class name, so the text is a literal.
 * Each other error goes to the default ErrorHandler of Angular, and one report
 * of it goes to the backend. The report bypasses the HTTP interceptors.
 */
@Injectable()
export class AppErrorHandler extends ErrorHandler {
  private readonly httpBackend = inject(HttpBackend);
  private readonly cookieService = inject(CookieService);
  /** The `name:message` of each error that this page load reported. */
  private readonly reported = new Set<string>();

  public override handleError(error: unknown): void {
    if (error instanceof HttpErrorResponse) {
      console.error(`ERROR HttpErrorResponse ${error.status} ${pathOf(error.url)}`);
    } else {
      super.handleError(error);
    }
    try {
      this.report(error);
    } catch {
      // The console has the error. A failed report must not raise another one.
    }
  }

  private report(error: unknown): void {
    const cause = unwrapRejection(error);
    if (cause instanceof HttpErrorResponse) {
      return;
    }
    const clientError = clientErrorOf(cause);
    const key = `${clientError.name}:${clientError.message}`;
    if (this.reported.has(key) || this.reported.size >= maxReports) {
      return;
    }
    this.reported.add(key);
    this.post(clientError);
  }

  private post(clientError: ClientError): void {
    const headers = new HttpHeaders({ 'X-CSRFToken': this.cookieService.get('csrftoken') });
    const options = { headers: headers, withCredentials: true };
    this.httpBackend.handle(
      new HttpRequest('POST', `${environment.apiPath}/client_errors`, clientError, options)
    ).subscribe({ error: () => undefined });
  }
}

/** The report of one error, with the fields that the backend expects. */
export interface ClientError {
  name: string;
  message: string;
  stack: string;
  url: string;
  userAgent: string;
}

/** Returns the value of the rejection that zone.js wraps in an Error, or the error itself. */
function unwrapRejection(error: unknown): unknown {
  if (error instanceof Error) {
    return (error as Error & { rejection?: unknown }).rejection ?? error;
  }
  return error;
}

function clientErrorOf(error: unknown): ClientError {
  const isError = error instanceof Error;
  return {
    name: clientText(isError ? error.name : 'Error', 128),
    // A plain object reports as `[object Object]` on purpose.
    // eslint-disable-next-line @typescript-eslint/no-base-to-string
    message: clientText(isError ? error.message : String(error), 1024),
    stack: clientText(isError ? error.stack : '', 5120),
    url: clientText(location.href.replace(/[?#].*$/, ''), 2048),
    userAgent: clientText(navigator.userAgent, 512),
  };
}

/**
 * Cuts the text from the end to its cap and makes it valid for the backend.
 *
 * The backend refuses a NUL and a lone surrogate. The cut can split a
 * surrogate pair, so it comes first. A library can give an Error a field that
 * is not a string, so the value becomes a string before the cut.
 */
function clientText(value: unknown, cap: number): string {
  // A plain object reports as `[object Object]` on purpose.
  // eslint-disable-next-line @typescript-eslint/no-base-to-string
  return String(value ?? '')
    .slice(0, cap)
    .replaceAll('\0', '')
    .replace(/\p{Surrogate}/gu, '\uFFFD');
}

function pathOf(url: string | null): string {
  if (url === null) {
    return 'unknown';
  }
  try {
    return new URL(url, location.origin).pathname;
  } catch {
    return 'unknown';
  }
}
