import { Location } from '@angular/common';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting, TestRequest } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { MatTooltip } from '@angular/material/tooltip';
import { provideRouter, Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { provideMonacoEditor } from 'ngx-monaco-editor-v2';
import { NEVER, Observable } from 'rxjs';
import { environment } from '../../../environments/environment';
import { AnnotationPipelineStateService } from '../annotation-pipeline/annotation-pipeline-state.service';
import { routes } from '../app.routes';
import { JobsService } from '../job-creation/jobs.service';
import { SingleAnnotationService } from '../single-annotation.service';
import { SocketNotificationsService } from '../socket-notifications/socket-notifications.service';
import { UsersService } from '../users.service';
import { LoginComponent } from './login.component';

describe('Navigation away from the login page', () => {
  const pipelineList = [
    { id: 'first', name: 'First', content: '- first_score', type: 'default', status: 'loaded' },
    { id: 'second', name: 'Second', content: '- second_score', type: 'default', status: 'loaded' }
  ];

  let httpMock: HttpTestingController;
  let router: Router;
  let state: AnnotationPipelineStateService;
  let harness: RouterTestingHarness;

  beforeEach(async() => {
    vi.stubGlobal('ResizeObserver', class {
      public observe(): void {}
      public unobserve(): void {}
      public disconnect(): void {}
    });
    TestBed.configureTestingModule({
      providers: [
        UsersService,
        JobsService,
        SingleAnnotationService,
        MatTooltip,
        { provide: SocketNotificationsService, useValue: { getPipelineNotifications: (): Observable<never> => NEVER } },
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter(routes),
        provideMonacoEditor()
      ]
    });
    httpMock = TestBed.inject(HttpTestingController);
    router = TestBed.inject(Router);
    state = TestBed.inject(AnnotationPipelineStateService);
    // The application does this at its start. Without it, the router ignores Back.
    router.setUpLocationChangeListener();
    harness = await RouterTestingHarness.create();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** Let the router run each step of a navigation that does not wait. */
  async function settleNavigation(): Promise<void> {
    await new Promise(resolve => {
      setTimeout(resolve);
    });
    harness.detectChanges();
  }

  async function goBack(): Promise<void> {
    TestBed.inject(Location).back();
    await settleNavigation();
  }

  function takeLoadedPipelineIds(): string[] {
    return httpMock.match(`${environment.apiPath}/pipelines/load`)
      .map(request => (request.request.body as { id: string }).id);
  }

  /** Edit a pipeline as an anonymous user, then open the login page. */
  async function openLoginAfterPipelineEdit(): Promise<void> {
    await harness.navigateByUrl('/single-annotation');
    httpMock.expectOne(`${environment.apiPath}/pipelines`).flush(pipelineList);
    state.currentTemporaryPipelineId.set('old-session');
    state.currentPipelineText.set('- edited_score');
    state.selectedPipelineId.set('');
    await harness.navigateByUrl('/login');
    takeLoadedPipelineIds();
  }

  async function openLoginAfterRegister(): Promise<void> {
    await harness.navigateByUrl('/register');
    await harness.navigateByUrl('/login');
  }

  function submitLogin(): TestRequest {
    (harness.routeDebugElement.componentInstance as LoginComponent).login();
    return httpMock.expectOne(`${environment.apiPath}/login`);
  }

  async function refuseLogin(loginRequest: TestRequest): Promise<void> {
    loginRequest.flush({ error: 'Invalid login credentials' }, { status: 400, statusText: 'Bad Request' });
    await settleNavigation();
  }

  async function answerUserInfo(): Promise<void> {
    httpMock.expectOne(`${environment.apiPath}/user_info`)
      .flush({ email: 'user@example.com', loggedIn: true, isAdmin: false });
    await settleNavigation();
  }

  async function failUserInfo(): Promise<void> {
    httpMock.expectOne(`${environment.apiPath}/user_info`)
      .flush({}, { status: 500, statusText: 'Internal Server Error' });
    await settleNavigation();
  }

  it('should wait for the pending login and then load only a pipeline of the new session', async() => {
    await openLoginAfterPipelineEdit();
    const loginRequest = submitLogin();

    await goBack();

    expect(router.url).toBe('/login');
    expect(harness.routeDebugElement.componentInstance).toBeInstanceOf(LoginComponent);
    expect(loginRequest.cancelled).toBe(false);
    expect(takeLoadedPipelineIds()).toStrictEqual([]);

    loginRequest.flush({});
    await answerUserInfo();
    httpMock.expectOne(`${environment.apiPath}/pipelines`).flush(pipelineList);
    await settleNavigation();

    expect(router.url).toBe('/single-annotation');
    expect(state.currentTemporaryPipelineId()).toBe('');
    expect(new Set(takeLoadedPipelineIds())).toStrictEqual(new Set(['first']));
  });

  it('should go back to the edited pipeline when the backend refuses the login', async() => {
    await openLoginAfterPipelineEdit();
    const loginRequest = submitLogin();
    await goBack();
    expect(router.url).toBe('/login');

    await refuseLogin(loginRequest);

    expect(router.url).toBe('/single-annotation');
    expect(state.currentTemporaryPipelineId()).toBe('old-session');
  });

  it('should not load the old pipeline when the user_info request after the login fails', async() => {
    await openLoginAfterPipelineEdit();
    const loginRequest = submitLogin();
    await goBack();

    loginRequest.flush({});
    await failUserInfo();
    httpMock.expectOne(`${environment.apiPath}/pipelines`).flush(pipelineList);
    await settleNavigation();

    expect(router.url).toBe('/single-annotation');
    expect(takeLoadedPipelineIds()).not.toContain('old-session');
  });

  it('should replace the navigation that waits when the login succeeds', async() => {
    await openLoginAfterRegister();
    const loginRequest = submitLogin();
    await goBack();

    loginRequest.flush({});
    await settleNavigation();
    expect(router.url).toBe('/login');

    await answerUserInfo();
    expect(router.url).toBe('/single-annotation');
  });

  it('should continue the navigation that waits when the backend refuses the login', async() => {
    await openLoginAfterRegister();
    const loginRequest = submitLogin();
    await goBack();

    await refuseLogin(loginRequest);

    expect(router.url).toBe('/register');
  });

  it('should continue the navigation that waits when the user_info request fails', async() => {
    await openLoginAfterRegister();
    const loginRequest = submitLogin();
    await goBack();

    loginRequest.flush({});
    await failUserInfo();

    expect(router.url).toBe('/register');
  });

  it('should not wait when no login is pending', async() => {
    await openLoginAfterRegister();

    await goBack();

    expect(router.url).toBe('/register');
  });
});

describe('Navigation away from the login page without a mounted router outlet', () => {
  it('should not wait or fail when the login page is not mounted', async() => {
    // AppComponent renders the outlet only after GET /api/user_info succeeds. Until
    // then, the router activates the login route without a LoginComponent.
    TestBed.configureTestingModule({ providers: [provideRouter(routes)] });
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/login');

    await router.navigateByUrl('/register');

    expect(router.url).toBe('/register');
  });
});
