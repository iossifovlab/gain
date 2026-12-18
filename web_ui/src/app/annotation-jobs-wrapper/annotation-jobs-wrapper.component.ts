import {
  Component,
  ViewChild,
  OnInit,
  OnDestroy,
  HostListener,
  effect,
  inject,
  ChangeDetectionStrategy
} from '@angular/core';
import { JobsTableComponent } from '../jobs-table/jobs-table.component';
import { filter, Observable, Subscription, switchMap, take } from 'rxjs';
import { JobsService } from '../job-creation/jobs.service';
import { AnnotationPipelineComponent } from '../annotation-pipeline/annotation-pipeline.component';
import { getStatusClassName, Job, JobStatus } from '../job-creation/jobs';
import { JobCreationComponent } from '../job-creation/job-creation.component';
import { CommonModule } from '@angular/common';
import { UsersService } from '../users.service';
import {
  resubscribeThenAwaitOpen,
  SocketNotificationsService,
} from '../socket-notifications/socket-notifications.service';
import { JobNotification } from '../socket-notifications/socket-notifications';
import { AnnotationPipelineService } from '../annotation-pipeline.service';
import { AnnotationPipelineStateService } from '../annotation-pipeline/annotation-pipeline-state.service';
import { PipelineColumnHeightDirective } from '../pipeline-column-height.directive';

@Component({
  selector: 'app-annotation-jobs-wrapper',
  imports: [
    CommonModule,
    JobsTableComponent,
    AnnotationPipelineComponent,
    JobCreationComponent,
    PipelineColumnHeightDirective,
  ],
  templateUrl: './annotation-jobs-wrapper.component.html',
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrls: ['../annotation-wrapper-layout.css', './annotation-jobs-wrapper.component.css']
})

export class AnnotationJobsWrapperComponent implements OnInit, OnDestroy {
  public file: File = null;
  public fileSeparator: string = null;
  public fileHeader: Map<string, string> = null;
  public creationError = '';
  public selectedGenome = '';
  public isCreationFormVisible = true;
  @ViewChild(AnnotationPipelineComponent) public pipelinesComponent: AnnotationPipelineComponent;
  @ViewChild(JobCreationComponent) public createJobComponent: JobCreationComponent;
  @ViewChild(JobsTableComponent) public jobsTableComponent: JobsTableComponent;
  public downloadLink = '';
  public currentJob: Job = null;
  public currentJobId: number = null;
  public hideHistory = false;

  @HostListener('window:resize')
  public onWindowResize(): void {
    if (window.innerWidth <= 1200) {
      this.hideHistory = false;
    }
  }
  public isUserLoggedIn = false;
  public blockCreate: boolean = false;
  public socketNotificationSubscription: Subscription = new Subscription();
  private reconnectionSubscription: Subscription = new Subscription();

  private readonly jobsService = inject(JobsService);
  private readonly userService = inject(UsersService);
  private readonly socketNotificationsService = inject(SocketNotificationsService);
  private readonly annotationPipelineService = inject(AnnotationPipelineService);
  public readonly pipelineStateService = inject(AnnotationPipelineStateService);

  public constructor() {
    effect(() => {
      const id = this.pipelineStateService.currentTemporaryPipelineId() ||
        this.pipelineStateService.selectedPipelineId();
      if (id) {
        this.annotationPipelineService.loadPipeline(id).pipe(take(1)).subscribe();
      }
    });
  }

  public ngOnInit(): void {
    this.setupJobWebSocketConnection();
    this.userService.userData.pipe(
      filter((userData) => userData !== null),
    ).subscribe((userData) => {
      this.isUserLoggedIn = userData.loggedIn;
    });
  }

  @HostListener('window:beforeunload', ['$event'])
  public beforeUnload(event: BeforeUnloadEvent): void {
    if (this.hasUnsavedChanges()) {
      event.preventDefault(); // display the confirmation dialog
    }
  }

  private hasUnsavedChanges(): boolean {
    if (this.pipelinesComponent.isPipelineChanged()) {
      return true;
    }

    if (this.file) {
      return true;
    }
    return false;
  }


  private setupJobWebSocketConnection(): void {
    this.socketNotificationSubscription = this.socketNotificationsService.getJobNotifications().pipe(
    ).subscribe({
      next: (notification: JobNotification) => {
        this.userService.refreshUserData();
        if (notification.jobId === this.currentJobId) {
          this.getCurrentJobDetails(notification.jobId);
        }
        if (this.isUserLoggedIn) {
          this.jobsTableComponent.refreshTable();
        }
      },
      error: err => {
        console.error('Socket notifications error:', err);
        // Every disconnect signal now surfaces here: a CloseEvent (unclean
        // drop or graceful close resurfaced by the service) or an Event (the
        // common abnormal-drop path). Both mean the socket is gone -- drive the
        // single consumer-owned reconnect.
        if (err instanceof CloseEvent || err instanceof Event) {
          this.socketNotificationSubscription.unsubscribe();
          // Subscribe to reopenConnection to wait for it to complete
          this.reconnectionSubscription.unsubscribe();
          this.reconnectionSubscription = this.socketNotificationsService.reopenConnection().pipe(
            switchMap(() => resubscribeThenAwaitOpen(
              this.socketNotificationsService.connectionOpened$,
              () => this.setupJobWebSocketConnection()
            ))
          ).subscribe({
            next: () => {
              // The new socket is open - refetch jobs to catch up on
              // notifications missed while it was down.
              if (this.jobsTableComponent) {
                this.jobsTableComponent.refreshTable();
              }
              if (this.currentJobId) {
                this.getCurrentJobDetails(this.currentJobId);
              }
            },
            error: (e) => console.error('Reconnection failed:', e)
          });
        }
      }
    });
  }

  public autoSavePipeline(): void {
    if (!this.pipelineStateService.isConfigValid()) {
      return;
    }
    if (this.pipelinesComponent.isPipelineChanged()) {
      this.pipelinesComponent.autoSave().pipe(take(1)).subscribe(() => {
        this.create();
      });
    } else {
      this.create();
    }
  }

  private create(): void {
    if (this.file) {
      let createObservable: Observable<number>;
      if (this.file.type === 'text/vcard') {
        createObservable = this.jobsService.createVcfJob(
          this.file,
          this.pipelineStateService.currentTemporaryPipelineId() ||
            this.pipelineStateService.selectedPipelineId() ||
            '',
          this.selectedGenome,
        );
      } else {
        createObservable = this.jobsService.createNonVcfJob(
          this.file,
          this.pipelineStateService.currentTemporaryPipelineId() ||
            this.pipelineStateService.selectedPipelineId() ||
            '',
          this.selectedGenome,
          this.fileSeparator,
          this.fileHeader
        );
      }

      this.blockCreate = true;
      createObservable.pipe(
        take(1),
      ).subscribe({
        next: (jobId: number) => {
          this.isCreationFormVisible = false;
          this.currentJobId = jobId;
          this.getCurrentJobDetails(jobId);
        },
        complete: () => {
          this.blockCreate = false;
        },
        error: (err: Error) => {
          this.creationError = err.message;
          this.blockCreate = false;
        }
      });
    }
  }

  private getCurrentJobDetails(jobId: number): void {
    this.jobsService.getJobDetails(jobId).subscribe({
      next: (job: Job) => {
        if (!this.currentJob || this.currentJob.status !== job.status) {
          this.currentJob = job;
          this.downloadLink = this.jobsService.getDownloadJobResultLink(job.id);
        }
      },
      error: (err: Error) => {
        this.creationError = err.message;
      }
    });
  }

  public showCreateMode(): void {
    this.isCreationFormVisible = true;
    this.creationError = '';
    this.resetJobState();
  }

  private resetJobState(): void {
    this.currentJob = null;
    this.downloadLink = '';
    this.file = null;
    this.fileHeader = null;
  }

  public setGenome(genome: string): void {
    this.selectedGenome = genome;
  }

  public setFile(newFile: File): void {
    this.file = newFile;
    this.creationError = '';
    this.disableCreate();
  }

  public setFileSeparator(newSeparator: string): void {
    this.fileSeparator = newSeparator;
  }

  public setUpdatedFileHeader(newHeader: Map<string, string>): void {
    this.fileHeader = newHeader;
    this.disableCreate();
  }

  public isGenomeValid(): boolean {
    const genomeRequired = this.fileHeader.has('location') || this.fileHeader.has('variant');
    if (genomeRequired && this.selectedGenome === '') {
      return false;
    }
    return true;
  }

  public getStatusClass(): string {
    return getStatusClassName(this.currentJob.status);
  }

  public disableCreate(): boolean {
    return this.blockCreate
      || this.creationError !== ''
      || !this.file
      || (this.file.type !== 'text/vcard' && !this.fileHeader)
      || !(this.pipelineStateService.currentTemporaryPipelineId() || this.pipelineStateService.selectedPipelineId())
      || !this.pipelineStateService.isConfigValid()
      || (this.file.type !== 'text/vcard' && !this.isGenomeValid());
  }

  public isJobFinished(status: JobStatus): boolean {
    return status === 'success' || status === 'failed';
  }

  public showComponents(): void {
    this.hideHistory = false;
    this.pipelinesComponent.shrinkTextarea();
  }

  public refreshUserQuota(): void {
    this.userService.refreshUserData();
  }

  public ngOnDestroy(): void {
    this.socketNotificationSubscription.unsubscribe();
    this.reconnectionSubscription.unsubscribe();
  }
}

