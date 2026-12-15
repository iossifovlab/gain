import { ComponentFixture, TestBed } from '@angular/core/testing';
import { SingleAnnotationComponent } from './single-annotation.component';
import { provideRouter } from '@angular/router';
import { JobsService } from '../job-creation/jobs.service';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { SingleAnnotationService } from '../single-annotation.service';
import { BehaviorSubject, NEVER, Observable, of, throwError } from 'rxjs';
import { Annotator, AnnotatorDetails, Resource, SingleAnnotationReport, Annotatable } from '../single-annotation';
import { UserData } from '../users';
import { UsersService } from '../users.service';
import { MatTooltip } from '@angular/material/tooltip';
import { AnnotationPipelineStateService } from '../annotation-pipeline/annotation-pipeline-state.service';

const mockReport = new SingleAnnotationReport(
  new Annotatable('chr14', 204000100, 'A', 'AA', 'ins', null, null),
  [
    new Annotator(new AnnotatorDetails('allele_score', 'desc', [new Resource('resourceId', 'resourceUrl')]), [])
  ],
);
class MockSingleAnnotationService {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  public getReport(annotatable: Annotatable, pipeline: string): Observable<SingleAnnotationReport> {
    return of(mockReport);
  }
}

const mockUser: UserData = {
  email: 'mockEmail',
  loggedIn: true,
  isAdmin: false,
  limitations: {
    dailyJobs: 10,
    filesize: '10MB',
    todayJobsCount: 10,
    diskSpace: '100'
  }
};
class MockUsersService {
  public userData = new BehaviorSubject<UserData>(mockUser);
}

describe('SingleAnnotationComponent', () => {
  let component: SingleAnnotationComponent;
  let fixture: ComponentFixture<SingleAnnotationComponent>;
  let pipelineStateService: AnnotationPipelineStateService;
  const mockSingleAnnotationService = new MockSingleAnnotationService();
  const mockUsersService = new MockUsersService();


  beforeEach(async() => {
    await TestBed.configureTestingModule({
      imports: [SingleAnnotationComponent],
      providers: [
        {
          provide: SingleAnnotationService,
          useValue: mockSingleAnnotationService
        },
        {
          provide: UsersService,
          useValue: mockUsersService
        },
        provideRouter([]),
        JobsService,
        MatTooltip,
        provideHttpClient(),
        provideHttpClientTesting(),
      ],
    }).compileComponents();

    fixture = TestBed.createComponent(SingleAnnotationComponent);

    pipelineStateService = TestBed.inject(AnnotationPipelineStateService);
    pipelineStateService.selectedPipelineId.set('pipelineId');
    pipelineStateService.isConfigValid.set(true);
    component = fixture.componentInstance;
    fixture.detectChanges();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('should not show error message for valid alleles', () => {
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 100 GTT A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('  chr1 11796321 G A ');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1:11796321:G:A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1:11796321');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11796321');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1:11796321:G>A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1:11796321-11800000');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11796321 11800000');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1:11796321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1\t11796321\tG\tA');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1\t11796321\t\tG A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr7 1     GTT A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1:11796321:G::A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1  11796321      G   ::A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);
  });

  it('should show error message for invalid alleles', () => {
    component.annotatableInput.setValue('chr1 GTT A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1:aaaa');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11796321aaa');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11796321 Gav\'>\'A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1:-11796321');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1:11796321-111');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1:11796321:G > A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11796321 G\'>\'A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1:11796321:G\'>\'A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1:11796321--11800000');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);
  });

  it('should check if position of an annotatable is valid', () => {
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11,796,321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11,796,321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1:796,321-11,800,000');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11796321 11796321');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 117,963,21 11,800,000');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11,,796,321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11,0,796,321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 ,796,321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 pos:11796321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);
  });

  it('should check if reference of an annotatable is valid', () => {
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11796321 GT A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11796321 ZZ A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11796321 GT,N A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11796321 aaa A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11796321  A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);
  });

  it('should check if alternative of an annotatable is valid', () => {
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11796321 G GT');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(true);

    component.annotatableInput.setValue('chr1 11796321 G GT,N');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11796321 G gt,a');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11796321 G A,NN,NNP');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);

    component.annotatableInput.setValue('chr1 11796321 G  ');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);
  });

  it('should get report when clicking go button and input is valid', () => {
    component.annotatableInput.setValue('chr1 11796321 G GT');
    const getReportSpy = vi.spyOn(mockSingleAnnotationService, 'getReport');

    component.annotate();
    expect(component.report).toBe(mockReport);
    expect(getReportSpy).toHaveBeenCalledWith(new Annotatable(
      'chr1',
      11796321,
      'G',
      'GT',
      null,
      null,
      null
    ), 'pipelineId');
  });

  it('should set report to null when input is not valid', () => {
    component.annotatableInput.setValue('chr1 11796321 G NNP');
    component.annotate();
    expect(component.report).toBeNull();
  });

  it('should trigger update table in parent after getting the report', () => {
    component.annotatableInput.setValue('chr1 11796321 G GT');
    const emitSpy = vi.spyOn(component.annotatableUpdateEmit, 'emit');

    component.annotate();
    expect(emitSpy).toHaveBeenCalledWith();
  });

  it('should not trigger update table in parent after getting the report when user is anonymous', () => {
    component.annotatableInput.setValue('chr1 11796321 G GT');
    const emitSpy = vi.spyOn(component.annotatableUpdateEmit, 'emit');

    mockUsersService.userData = null;

    component.annotate();
    expect(emitSpy).not.toHaveBeenCalledWith();
  });

  it('should disable Go button when no pipeline is selected', () => {
    pipelineStateService.selectedPipelineId.set('');
    pipelineStateService.currentTemporaryPipelineId.set('');
    component.annotatableInput.setValue('chr1 11796321 G A');
    expect(component.disableGo()).toBe(true);
  });

  it('should disable Go button when pipeline config is invalid', () => {
    pipelineStateService.isConfigValid.set(false);
    component.annotatableInput.setValue('chr1 11796321 G A');
    expect(component.disableGo()).toBe(true);
  });

  it('should disable Go button when annotatable input is empty', () => {
    component.annotatableInput.setValue('');
    expect(component.disableGo()).toBe(true);
  });

  it('should set annotatable input value and reset report', () => {
    component.report = mockReport;
    component.setAnnotatable('chr1 11796321 G A');
    expect(component.annotatableInput.value).toBe('chr1 11796321 G A');
    expect(component.report).toBeNull();
  });

  it('should emit autoSaveTrigger when triggering pipeline auto save', () => {
    const emitSpy = vi.spyOn(component.autoSaveTrigger, 'emit');
    component.triggerPipelineAutoSave();
    expect(emitSpy).toHaveBeenCalledWith();
  });

  it('should set loading to false and keep report null when annotation fails', () => {
    vi.spyOn(mockSingleAnnotationService, 'getReport').mockReturnValueOnce(throwError(new Error('error')));
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotate();
    expect(component.loading).toBe(false);
    expect(component.report).toBeNull();
  });

  it('should surface the error message when annotation fails', () => {
    vi.spyOn(mockSingleAnnotationService, 'getReport')
      .mockReturnValueOnce(throwError(new Error('Bad Gateway')));
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotate();
    expect(component.annotateErrorMessage).toBe('Bad Gateway');
  });

  it('should clear a previous annotation error when a new annotation starts', () => {
    vi.spyOn(mockSingleAnnotationService, 'getReport')
      .mockReturnValueOnce(throwError(new Error('Bad Gateway')));
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotate();
    expect(component.annotateErrorMessage).toBe('Bad Gateway');

    // A stale error must not survive into the next attempt: it would render
    // alongside the new report, and the e2e error-race would fail on it.
    component.annotatableInput.setValue('chr1 11796321 G T');
    component.annotate();
    expect(component.annotateErrorMessage).toBe('');
    expect(component.report).toStrictEqual(mockReport);
  });

  it('should show error for input with only chromosome and no position', () => {
    component.annotatableInput.setValue('chr1');
    component.annotate();
    expect(component.annotatableInput.valid).toBe(false);
  });

  it('should not call annotation service when pipeline config is invalid', () => {
    pipelineStateService.isConfigValid.set(false);
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotate();
    expect(component.report).toBeNull();
  });

  it('should keep a repeated invalid annotatable invalid after an annotate', () => {
    const getReportSpy = vi.spyOn(mockSingleAnnotationService, 'getReport');
    component.annotatableInput.setValue('not an allele');
    component.annotate();
    getReportSpy.mockClear();
    // A report that never arrives keeps `loading` true if the service is called.
    getReportSpy.mockReturnValue(NEVER);
    onTestFinished(() => getReportSpy.mockRestore());

    component.annotatableInput.setValue('not an allele');
    component.annotate();

    expect(component.annotatableInput.valid).toBe(false);
    expect(component.disableGo()).toBe(true);
    expect(getReportSpy).toHaveBeenCalledTimes(0);
    expect(component.loading).toBe(false);
  });

  it('should not call the annotation service for a repeated invalid annotatable', () => {
    const getReportSpy = vi.spyOn(mockSingleAnnotationService, 'getReport');
    component.annotatableInput.setValue('not an allele');
    component.annotatableInput.setValue('not an allele');
    getReportSpy.mockClear();

    component.annotate();

    expect(getReportSpy).toHaveBeenCalledTimes(0);
  });

  it('should annotate a repeated valid annotatable built from the current value', () => {
    const getReportSpy = vi.spyOn(mockSingleAnnotationService, 'getReport');
    component.annotatableInput.setValue('chr1 11796321 G A');
    component.annotatableInput.setValue('chr1 11796321 G A');
    getReportSpy.mockClear();

    component.annotate();

    expect(getReportSpy).toHaveBeenCalledTimes(1);
    expect(getReportSpy).toHaveBeenCalledWith(
      new Annotatable('chr1', 11796321, 'G', 'A', null, null, null),
      'pipelineId'
    );
  });

  it('should keep an empty annotatable valid and Go disabled', () => {
    component.annotatableInput.setValue('');

    expect(component.annotatableInput.valid).toBe(true);
    expect(component.disableGo()).toBe(true);
  });
});
