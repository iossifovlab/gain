import { ErrorHandler } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { appConfig } from './app.config';
import { AppErrorHandler } from './app-error-handler';

describe('appConfig', () => {
  it('provides AppErrorHandler as the ErrorHandler', () => {
    TestBed.configureTestingModule({ providers: appConfig.providers });

    expect(TestBed.inject(ErrorHandler)).toBeInstanceOf(AppErrorHandler);
  });
});
