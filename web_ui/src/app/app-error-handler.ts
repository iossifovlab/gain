import { HttpErrorResponse } from '@angular/common/http';
import { ErrorHandler, Injectable } from '@angular/core';

/**
 * The ErrorHandler of the app: it handles each unhandled error.
 *
 * An HttpErrorResponse is logged as `ERROR HttpErrorResponse <status> <path>`.
 * The production build minifies the class name, so the text is a literal.
 * Each other error goes to the default ErrorHandler of Angular.
 */
@Injectable()
export class AppErrorHandler extends ErrorHandler {
  public override handleError(error: unknown): void {
    if (error instanceof HttpErrorResponse) {
      console.error(`ERROR HttpErrorResponse ${error.status} ${pathOf(error.url)}`);
      return;
    }
    super.handleError(error);
  }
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
