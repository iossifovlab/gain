import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { of } from 'rxjs';
import { MatTooltip } from '@angular/material/tooltip';
import { provideRouter, Router } from '@angular/router';
import { provideMonacoEditor } from 'ngx-monaco-editor-v2';
import { environment } from '../../../environments/environment';
import { PipelineInfo } from '../annotation-pipeline';
import { AnnotationPipelineStateService } from '../annotation-pipeline/annotation-pipeline-state.service';
import { JobsService } from '../job-creation/jobs.service';
import { Pipeline } from '../job-creation/pipelines';
import { SingleAnnotationWrapperComponent } from '../single-annotation-wrapper/single-annotation-wrapper.component';
import { SingleAnnotationService } from '../single-annotation.service';
import { UsersService } from '../users.service';
import { LoginComponent } from './login.component';

describe('Pipeline state after a login', () => {
  let httpMock: HttpTestingController;

  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', class {
      public observe(): void {}
      public unobserve(): void {}
      public disconnect(): void {}
    });
    TestBed.configureTestingModule({
      imports: [LoginComponent, SingleAnnotationWrapperComponent],
      providers: [
        UsersService,
        JobsService,
        SingleAnnotationService,
        MatTooltip,
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        provideMonacoEditor()
      ]
    });
    httpMock = TestBed.inject(HttpTestingController);
    vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function takeLoadedPipelineIds(): string[] {
    return httpMock.match(`${environment.apiPath}/pipelines/load`)
      .map(request => (request.request.body as { id: string }).id);
  }

  it('should load only a pipeline of the list of the new session', () => {
    TestBed.inject(AnnotationPipelineStateService).currentTemporaryPipelineId.set('old-session');
    const loginFixture = TestBed.createComponent(LoginComponent);
    loginFixture.detectChanges();

    loginFixture.componentInstance.login();
    httpMock.expectOne(`${environment.apiPath}/login`).flush({});
    httpMock.expectOne(`${environment.apiPath}/user_info`)
      .flush({ email: 'user@example.com', loggedIn: true, isAdmin: false });
    const wrapperFixture = TestBed.createComponent(SingleAnnotationWrapperComponent);
    wrapperFixture.detectChanges();

    expect(takeLoadedPipelineIds()).toStrictEqual([]);

    httpMock.expectOne(`${environment.apiPath}/pipelines`).flush([
      { id: 'first', name: 'First', content: '- first_score', type: 'default', status: 'loaded' },
      { id: 'second', name: 'Second', content: '- second_score', type: 'default', status: 'loaded' }
    ]);
    wrapperFixture.detectChanges();

    expect(takeLoadedPipelineIds()).toStrictEqual(['first']);
  });

  it('should keep the session state when the backend refuses the login', () => {
    const state = TestBed.inject(AnnotationPipelineStateService);
    const pipelines = [new Pipeline('id1', 'name1', 'content1', 'user', 'loaded')];
    const info = new PipelineInfo(20, 4, ['hg19_annotatable'], ['gene_list']);
    const infoRequest$ = of(info);
    state.pipelines.set(pipelines);
    state.selectedPipelineId.set('id1');
    state.currentPipelineText.set('edited content');
    state.currentTemporaryPipelineId.set('old-session');
    state.currentTemporaryPipelineStatus.set('loaded');
    state.pipelineInfo.set(info);
    state.isConfigValid.set(true);
    state.loadedWhileLoggedIn.set(true);
    state.setPendingPipelineInfoRequest('id1', infoRequest$);
    const onError = vi.fn();

    TestBed.inject(UsersService).loginUser('user@example.com', 'wrong').subscribe({ error: onError });
    httpMock.expectOne(`${environment.apiPath}/login`)
      .flush({ error: 'Invalid login credentials' }, { status: 400, statusText: 'Bad Request' });

    expect(onError).toHaveBeenCalledTimes(1);
    expect(state.pipelines()).toBe(pipelines);
    expect(state.selectedPipelineId()).toBe('id1');
    expect(state.currentPipelineText()).toBe('edited content');
    expect(state.currentTemporaryPipelineId()).toBe('old-session');
    expect(state.currentTemporaryPipelineStatus()).toBe('loaded');
    expect(state.pipelineInfo()).toBe(info);
    expect(state.isConfigValid()).toBe(true);
    expect(state.loadedWhileLoggedIn()).toBe(true);
    expect(state.getPendingPipelineInfoRequest('id1')).toBe(infoRequest$);
  });

  it('should reset the session state when the user_info request after the login fails', () => {
    const state = TestBed.inject(AnnotationPipelineStateService);
    state.currentTemporaryPipelineId.set('old-session');
    const onError = vi.fn();

    TestBed.inject(UsersService).loginUser('user@example.com', 'password').subscribe({ error: onError });
    httpMock.expectOne(`${environment.apiPath}/login`).flush({});
    httpMock.expectOne(`${environment.apiPath}/user_info`)
      .flush({}, { status: 500, statusText: 'Internal Server Error' });

    expect(onError).toHaveBeenCalledTimes(1);
    expect(state.currentTemporaryPipelineId()).toBe('');
  });

  it('should send one login request when the user clicks the button again during the login', () => {
    const loginFixture = TestBed.createComponent(LoginComponent);
    loginFixture.detectChanges();
    const button = (loginFixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('#login-button');

    button.click();
    loginFixture.detectChanges();
    button.click();

    expect(httpMock.match(`${environment.apiPath}/login`)).toHaveLength(1);
  });

  it('should enable the login button again when the backend refuses the login', () => {
    const loginFixture = TestBed.createComponent(LoginComponent);
    loginFixture.detectChanges();
    const button = (loginFixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('#login-button');
    button.click();
    loginFixture.detectChanges();
    expect(button.disabled).toBe(true);

    httpMock.expectOne(`${environment.apiPath}/login`)
      .flush({ error: 'Invalid login credentials' }, { status: 400, statusText: 'Bad Request' });
    loginFixture.detectChanges();

    expect(button.disabled).toBe(false);
  });

  it('should cancel the pending login request when the component is destroyed without the router', () => {
    const loginFixture = TestBed.createComponent(LoginComponent);
    loginFixture.detectChanges();
    loginFixture.componentInstance.login();
    const loginRequest = httpMock.expectOne(`${environment.apiPath}/login`);

    loginFixture.destroy();

    expect(loginRequest.cancelled).toBe(true);
  });

  it('should show the logged-in user when the user leaves the login page after the login succeeded', () => {
    const loginFixture = TestBed.createComponent(LoginComponent);
    loginFixture.detectChanges();
    loginFixture.componentInstance.login();
    httpMock.expectOne(`${environment.apiPath}/login`).flush({});
    const userInfoRequest = httpMock.expectOne(`${environment.apiPath}/user_info`);
    const user = { email: 'user@example.com', loggedIn: true, isAdmin: false };

    loginFixture.destroy();

    expect(userInfoRequest.cancelled).toBe(false);
    userInfoRequest.flush(user);
    expect(TestBed.inject(UsersService).userData.value).toStrictEqual(user);
  });
});
