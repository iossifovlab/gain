import {
  ApplicationConfig,
  ErrorHandler,
  provideBrowserGlobalErrorListeners,
  provideZoneChangeDetection,
} from '@angular/core';
import { provideRouter } from '@angular/router';

import { routes } from './app.routes';
import { provideHttpClient, withXhr } from '@angular/common/http';
import { UsersService } from './users.service';
import { JobsService } from './job-creation/jobs.service';
import { SingleAnnotationService } from './single-annotation.service';
import { provideMarkdown } from 'ngx-markdown';
import { AnnotationPipelineService } from './annotation-pipeline.service';
import { provideMonacoEditor } from 'ngx-monaco-editor-v2';
import { AboutPageService } from './about-page/about-page.service';
import { AppErrorHandler } from './app-error-handler';
import { ignoreErrorsOfTerminatedWorkers } from './monaco-worker-errors';

export const appConfig: ApplicationConfig = {
  providers: [
    provideBrowserGlobalErrorListeners(),
    provideZoneChangeDetection({ eventCoalescing: true }),
    { provide: ErrorHandler, useClass: AppErrorHandler },
    provideRouter(routes),
    provideHttpClient(withXhr()),
    UsersService,
    JobsService,
    SingleAnnotationService,
    AnnotationPipelineService,
    AboutPageService,
    provideMarkdown(),
    // The Monaco tree moved from assets/monaco/min, so that browsers that
    // cached the old files as immutable stop using them (gain#2426).
    provideMonacoEditor({
      baseUrl: './assets/monaco-editor/min/vs',
      onMonacoLoad: ignoreErrorsOfTerminatedWorkers,
    })
  ]
};
