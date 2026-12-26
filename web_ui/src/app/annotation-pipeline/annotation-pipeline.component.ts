import { CommonModule } from '@angular/common';
import {
  AfterViewInit,
  Component,
  effect,
  ElementRef,
  HostListener,
  inject,
  NgZone,
  OnDestroy,
  OnInit,
  TemplateRef,
  ViewChild,
  ChangeDetectionStrategy
} from '@angular/core';
import {
  catchError, debounceTime, EMPTY, filter, map, Observable, of, startWith, Subject, Subscription, switchMap, take,
  tap, timer
} from 'rxjs';
import { HttpErrorResponse } from '@angular/common/http';
import { JobsService } from '../job-creation/jobs.service';
import { Pipeline } from '../job-creation/pipelines';
import { FormControl, FormsModule, ReactiveFormsModule } from '@angular/forms';
import { MatAutocompleteModule, MatAutocompleteTrigger } from '@angular/material/autocomplete';
import { MatFormFieldModule } from '@angular/material/form-field';
import { AnnotationPipelineService } from '../annotation-pipeline.service';
import { MatDialog } from '@angular/material/dialog';
import { EditorComponent, MonacoEditorModule } from 'ngx-monaco-editor-v2';
import { editorConfig, initEditor } from './annotation-pipeline-editor.config';
import { UsersService } from '../users.service';
import {
  resubscribeThenAwaitOpen,
  SocketNotificationsService,
} from '../socket-notifications/socket-notifications.service';
import { PipelineNotification, PipelineStatus } from '../socket-notifications/socket-notifications';
import { NewAnnotatorComponent } from '../new-annotator/new-annotator.component';
import {
  PIPELINE_INFO_POLL_FIRST_DELAY_MS, PIPELINE_INFO_POLL_MAX_DELAY_MS, PipelineInfo
} from '../annotation-pipeline';
import type * as Monaco from 'monaco-editor';
import { MatTooltip } from '@angular/material/tooltip';
import { OverlayModule } from '@angular/cdk/overlay';
import { AnnotationPipelineStateService } from './annotation-pipeline-state.service';
import { ViewportService } from '../viewport.service';

/**
 * How long the editor waits after the last keystroke before validating.
 *
 * The editor used to POST /api/pipelines/validate on every ngModelChange,
 * i.e. once per character typed (iossifovlab/gain#635). That floods an
 * anonymous endpoint and, more to the point, makes it impossible to put a
 * rate limit on it at any value a real user would not trip.
 *
 * 400ms is below the threshold where validation feedback stops feeling
 * immediate, and it bounds the request rate a human can produce to well
 * under the endpoint's budget.
 */
export const VALIDATE_DEBOUNCE_MS = 400;

/**
 * The reason of a failed build from the 400 of `pipeline_status`.
 *
 * The backend sends the reason as a list of one string.
 */
function buildErrorOf(err: HttpErrorResponse): string | undefined {
  const body: unknown = err.error;
  if (Array.isArray(body) && typeof body[0] === 'string') {
    return body[0];
  }
  return undefined;
}

/** The text shown for a refused save whose body names no cause. */
export const SAVE_ERROR_GENERIC = 'Could not save the pipeline.';

/**
 * The text to show for a refused save of a pipeline.
 *
 * The backend names the cause in the `reason` string of the body, or in
 * the `errors` string for a config that does not parse. Any other answer
 * gets the generic text, so the editor never shows a raw body or the
 * `message` of the `HttpErrorResponse`.
 */
function saveErrorOf(err: unknown): string {
  const body: unknown = err instanceof HttpErrorResponse ? err.error : null;
  if (body !== null && typeof body === 'object') {
    const { reason, errors } = body as { reason?: unknown; errors?: unknown };
    if (typeof reason === 'string' && reason) {
      return reason;
    }
    if (typeof errors === 'string' && errors) {
      return errors;
    }
  }
  return SAVE_ERROR_GENERIC;
}

/**
 * The change a successful write made to the pipeline list.
 *
 * `apply` returns the list with the change in it and leaves its input
 * unchanged. `selectId` names the pipeline to select afterwards; an empty
 * id selects as the initial load does.
 */
interface PipelineListPatch {
  apply: (pipelines: Pipeline[]) => Pipeline[];
  selectId: string;
}

/**
 * The patch a save makes: `saved` in place of the entry with its id, or
 * added, and selected.
 *
 * The status and error come from the list the patch applies to, because
 * `pipeline_status` frames that arrive after the save update that list.
 * When the list has no entry with the id, `frameFor` gives the last frame
 * for the id, if any; without one the patch keeps the status of `saved`.
 *
 * With no frame, the status shown is the last one known and may be stale
 * until the next `pipeline_status` frame. A later successful reload
 * replaces it with the server copy.
 */
function savedPipelinePatch(
  saved: Pipeline,
  frameFor: (id: string) => PipelineNotification | undefined = () => undefined,
): PipelineListPatch {
  const withStatus = (status: PipelineStatus, error?: string): Pipeline => new Pipeline(
    saved.id, saved.name, saved.content, saved.type, status, error,
  );
  return {
    apply: (pipelines: Pipeline[]): Pipeline[] => {
      const live = pipelines.find(p => p.id === saved.id);
      if (live) {
        return pipelines.map(p => p === live ? withStatus(live.status, live.error) : p);
      }
      const frame = frameFor(saved.id);
      return [...pipelines, frame ? withStatus(frame.status, frame.error) : saved];
    },
    selectId: saved.id,
  };
}

@Component({
  selector: 'app-annotation-pipeline',
  imports: [
    CommonModule,
    FormsModule,
    MatAutocompleteModule,
    MatFormFieldModule,
    ReactiveFormsModule,
    FormsModule,
    MonacoEditorModule,
    MatTooltip,
    OverlayModule
  ],
  templateUrl: './annotation-pipeline.component.html',
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrl: './annotation-pipeline.component.css'
})

export class AnnotationPipelineComponent implements OnInit, OnDestroy, AfterViewInit {
  public pipelines : Pipeline[] = [];
  public currentPipelineText = '';
  public currentTemporaryPipelineId = '';
  public currentTemporaryPipelineStatus: PipelineStatus;
  public selectedPipeline: Pipeline = null;
  public configError = '';
  // Set when the validation request itself failed, which says nothing about
  // the config -- kept apart from configError so the two never read as the
  // same thing to the user.
  public validationUnavailable = '';
  // The cause of the last refused save, save-as or autosave. It is shown in
  // the .error-message div with configError and loadError.
  public saveError = '';
  // Bumped when a save starts and when another pipeline is selected. A
  // refusal shows only if no newer save or selection came after its save.
  private saveGeneration = 0;
  public currentTemporaryPipelineError: string | undefined;
  public filteredPipelines: Pipeline[] = null;
  public dropdownControl = new FormControl<string>('');
  @ViewChild('nameInput') public nameInputTemplateRef: TemplateRef<ElementRef>;
  @ViewChild('pipelineEditor') public pipelineEditorRef: EditorComponent;
  @ViewChild('pipelineInput') public pipelineInputRef: MatAutocompleteTrigger;
  public resizeObserver: ResizeObserver = null;
  public yamlEditorOptions = {};
  public isUserLoggedIn = false;
  public showConfimDeletePopup = false;
  public showConfimPipelineChangePopup = false;
  public showConfimPipelineCreatePopup = false;
  public showMobileActions = false;
  public socketNotificationSubscription: Subscription = new Subscription();
  public pipelineValidationSubscription: Subscription = new Subscription();
  private readonly configChanged = new Subject<void>();
  private readonly configChangedSubscription: Subscription =
    this.configChanged.pipe(
      debounceTime(VALIDATE_DEBOUNCE_MS),
    ).subscribe(() => this.isConfigValid());
  private reconnectionSubscription: Subscription = new Subscription();
  public pipelineInfo: PipelineInfo;
  // True while a pipeline_status request for the current pipeline is in
  // flight. pipelineInfo is also null for an empty or a failed pipeline, so
  // it cannot tell "not loaded yet" from "no counts".
  public pipelineInfoLoading = false;
  // Sequence number of the latest pipeline_status request. Two requests can
  // be in flight for the same id (an auto-save refetches), so the id alone
  // cannot tell the latest response from an older one.
  private pipelineInfoRequestSeq = 0;
  // The timer of the next pipeline_status poll, while the build of the
  // current pipeline runs.
  private pipelineInfoPoll: Subscription = new Subscription();
  // Sends the pending poll at once. Set only while a poll is pending: a
  // websocket frame that says the build ended calls it, to end the wait early.
  private pipelineInfoPollNow: (() => void) | null = null;
  public disableActions: boolean;
  public invalidPipelineName = false;
  public pipelinesLoaded = false;
  // Set when isConfigValid ran while the pipeline list was loading and so
  // sent nothing; the load's completion validates the editor's text then.
  private validationPendingOnLoad = false;
  // Set once a pipeline list has been loaded (from the server or the cache).
  // Until then a refetch is still the initial load and selects as one.
  private pipelineListEverLoaded = false;
  // Set while the GET after a save-as is in flight: the last
  // pipeline_status frame for each id that has no list entry. The save-as
  // patch reads it if that GET fails.
  private saveAsFrames: Map<string, PipelineNotification> | null = null;
  public editorInstance: Monaco.editor.IStandaloneCodeEditor;
  public editorWidth: number;
  public downloadDocLink: string;

  private readonly jobsService = inject(JobsService);
  private readonly annotationPipelineService = inject(AnnotationPipelineService);
  private readonly dialog = inject(MatDialog);
  private readonly userService = inject(UsersService);
  private readonly socketNotificationsService = inject(SocketNotificationsService);
  private readonly ngZone = inject(NgZone);
  private readonly pipelineStateService = inject(AnnotationPipelineStateService);
  private readonly viewportService = inject(ViewportService);

  public constructor() {
    effect(() => {
      this.editorWidth = this.pipelineStateService.editorWidth();
    });

    effect(() => {
      this.pipelineStateService.currentTemporaryPipelineId();
      this.pipelineStateService.selectedPipelineId();
      this.getPipelineInfo();
    });

    effect(() => {
      this.pipelineStateService.currentPipelineText();
      const pipelineId = this.currentTemporaryPipelineId || this.selectedPipeline?.id;
      if (pipelineId) {
        this.annotationPipelineService.invalidateCache(pipelineId);
      }
    });
  }

  // Reason for a deferred background-load failure (#155), shown alongside
  // configError in the .error-message div. Derived from the displayed
  // pipeline (selected first, else the temporary one — same precedence as the
  // editor border class) so it can never go stale across pipeline switches.
  public get loadError(): string {
    if (this.selectedPipeline) {
      return this.selectedPipeline.status === 'failed'
        ? this.selectedPipeline.error ?? '' : '';
    }
    return this.currentTemporaryPipelineStatus === 'failed'
      ? this.currentTemporaryPipelineError ?? '' : '';
  }

  public onEditorInit(editor: Monaco.editor.IStandaloneCodeEditor): void {
    this.editorInstance = editor;
    initEditor();
  }

  public ngOnInit(): void {
    this.userService.userData.pipe(
      filter((userData) => userData !== null),
    ).subscribe((userData) => {
      this.isUserLoggedIn = userData.loggedIn;
    });

    this.yamlEditorOptions = editorConfig;
    this.getPipelines();
    this.dropdownControl.valueChanges.pipe(
      startWith(''),
      map(value => this.filter(value || '')),
    ).subscribe(filtered => {
      this.filteredPipelines = filtered;
    });

    this.setupPipelineWebSocketConnection();
  }

  public ngAfterViewInit(): void {
    const editorElement = this.pipelineEditorRef['editorContainer']().nativeElement;

    this.resizeObserver = new ResizeObserver(() => {
      const currentVw = (editorElement.clientWidth / window.innerWidth) * 100;
      if (this.editorWidth !== null) {
        // null = CSS mode (40vw)
        if (Math.abs(currentVw - this.editorWidth) > 2) {
          this.editorWidth = currentVw;
        }
      } else if (Math.abs(currentVw - 40) > 2) {
        this.editorWidth = currentVw;
      }
      if (!this.isEditorMaximized(editorElement) && !this.isEditorMinimized(editorElement)) {
        if (window.innerWidth <= 1200) {
          this.shrinkTextarea();
        } else {
          this.resolveComponentsVisibility(editorElement);
        }
      }
    });

    this.resizeObserver.observe(editorElement);
  }

  private setupPipelineWebSocketConnection(): void {
    this.socketNotificationSubscription = this.socketNotificationsService.getPipelineNotifications().subscribe({
      next: (notification: PipelineNotification) => {
        // A frame that says the build of the current pipeline ended sends the
        // pending pipeline_status poll at once. The poll alone also reaches
        // the end, because the frame can be lost (#160).
        if ((notification.status === 'loaded' || notification.status === 'failed')
          && notification.pipelineId === this.currentPipelineInfoId()) {
          this.pipelineInfoPollNow?.();
        }
        if (this.currentTemporaryPipelineId === notification.pipelineId) {
          this.currentTemporaryPipelineStatus = notification.status;
          this.currentTemporaryPipelineError = notification.error;
          this.pipelineStateService.currentTemporaryPipelineStatus.set(notification.status);
          return;
        }
        // Adopt an unknown pipelineId as the temporary pipeline only while the
        // user is actively editing a loaded pipeline (unsaved changes) and thus
        // awaiting a temp id from an in-flight autoSave whose POST may not have
        // returned yet. On (re)connect the backend resyncs the session's
        // temporary pipeline status (consumers.py _resync_pipeline_status, added
        // for #160). On a page refresh that frame can arrive BEFORE getPipelines
        // resolves -- while selectedPipeline is null and currentPipelineText is
        // '' -- where isPipelineChanged() is spuriously true (undefined !== '').
        // Gating on pipelinesLoaded (the same precondition isConfigValid uses)
        // ignores the resync frame during that initial-load window, so the stale
        // temp id is not resurrected and does not hijack the status-bar query
        // (getPipelineInfo uses currentTemporaryPipelineId() || selectedPipelineId()).
        // An 'unloaded' frame never announces the awaited pipeline. It can name
        // the temporary pipeline of another session of the user, which the
        // backend dropped at the idle limit (#2791).
        if (
          notification.status !== 'unloaded' &&
          !this.currentTemporaryPipelineId &&
          this.pipelinesLoaded &&
          this.isPipelineChanged() &&
          !this.pipelines.find(p => p.id === notification.pipelineId)
        ) {
          this.currentTemporaryPipelineId = notification.pipelineId;
          this.currentTemporaryPipelineStatus = notification.status;
          this.currentTemporaryPipelineError = notification.error;
          this.pipelineStateService.currentTemporaryPipelineId.set(this.currentTemporaryPipelineId);
          this.pipelineStateService.currentTemporaryPipelineStatus.set(notification.status);
          return;
        }

        const pipeline = this.pipelines.find(p => p.id === notification.pipelineId);
        if (pipeline) {
          pipeline.status = notification.status;
          pipeline.error = notification.error;
        } else {
          this.saveAsFrames?.set(notification.pipelineId, notification);
        }
      },
      error: err => {
        console.error('Pipeline socket notifications error:', err);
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
              () => this.setupPipelineWebSocketConnection()
            ))
          ).subscribe({
            next: () => {
              // The new socket is open - refetch pipelines to catch up on
              // missed notifications, keeping whatever the editor holds.
              this.refreshPipelines();
            },
            error: (e) => console.error('Reconnection failed:', e)
          });
        }
      }
    });
  }

  private isEditorMaximized(editorElement: HTMLElement): boolean {
    // editor's max-width is 95% of window width
    if (editorElement.clientWidth === Math.round(window.innerWidth * 0.95)) {
      this.expandTextarea();
      return true;
    }
    return false;
  }

  private isEditorMinimized(editorElement: HTMLElement): boolean {
    // editor's min-width is 40% of window width
    if (editorElement.clientWidth === Math.round(window.innerWidth * 0.40)) {
      this.shrinkTextarea();
      return true;
    }
    return false;
  }

  private resolveComponentsVisibility(editorElement: HTMLElement): void {
    const remainingWidth = window.innerWidth - editorElement.clientWidth;
    if (remainingWidth < 750) {
      this.hideParentComponents();
    } else if (remainingWidth > 750) {
      this.showParentComponents();
    }
  }

  /**
   * Reload the pipeline list without touching the editor: its text, the
   * selected pipeline and the temporary pipeline stay as they are, whether
   * the user cleared the editor, typed into it, or left a pipeline selected.
   * If no list had loaded by the time the refetch answers (the initial GET
   * failed), this is still the initial load and selects the first pipeline
   * as one. That is decided when the answer lands, not when it is sent: a
   * refetch sent during the initial load can answer after it.
   * If the refetch fails after a list has loaded, the component keeps working
   * on that list: the editor and selection stay as they are, and a validation
   * deferred while the GET was in flight is sent with the current text.
   */
  private refreshPipelines(): void {
    this.getPipelines('', true);
  }

  /**
   * Load the pipeline list from the server and select as the caller asks.
   *
   * `patchOnFailure` is the change a write just made to the list. A write
   * that succeeded passes it, so that a failed reload still leaves the list
   * and the selection as the write left them on the server: the error
   * branch applies it to the list already loaded and selects from the
   * patched list as a successful reload would. A later successful reload
   * replaces the patched entries with the server copies.
   */
  private getPipelines(
    defaultPipelineId: string = '',
    isRefresh = false,
    patchOnFailure: PipelineListPatch | null = null,
  ): void {
    if (
      this.pipelineStateService.loadedWhileLoggedIn() === this.isUserLoggedIn &&
      !defaultPipelineId &&
      this.pipelineStateService.pipelines().length
    ) {
      this.pipelines = this.pipelineStateService.pipelines();
      this.filteredPipelines = this.pipelines;
      this.pipelinesLoaded = true;
      this.pipelineListEverLoaded = true;
      this.restoreState();
      return;
    }

    this.pipelinesLoaded = false;
    this.jobsService.getAnnotationPipelines().pipe(take(1)).subscribe({
      next: pipelines => {
        if (patchOnFailure) {
          this.saveAsFrames = null;
        }
        this.pipelineStateService.loadedWhileLoggedIn.set(this.isUserLoggedIn);
        this.applyPipelineList(pipelines, defaultPipelineId, isRefresh);
      },
      error: () => {
        this.disableActions = false;
        if (patchOnFailure) {
          this.saveAsFrames = null;
        }
        if (this.pipelineListEverLoaded) {
          if (patchOnFailure) {
            this.applyPipelineList(
              patchOnFailure.apply(this.pipelines),
              patchOnFailure.selectId,
              false,
            );
            return;
          }
          // A failed refetch: keep working on the list already loaded.
          this.pipelinesLoaded = true;
          this.runValidationPendingOnLoad();
        }
      }});
  }

  /** Take `pipelines` as the current list and select from it. */
  private applyPipelineList(
    pipelines: Pipeline[],
    defaultPipelineId: string,
    isRefresh: boolean,
  ): void {
    this.pipelines = pipelines;
    this.filteredPipelines = this.pipelines;
    this.pipelineStateService.pipelines.set(pipelines);
    const keepEditorState = isRefresh && this.pipelineListEverLoaded;
    this.pipelinesLoaded = true;
    this.pipelineListEverLoaded = true;
    if (keepEditorState) {
      this.rebindSelectedPipeline();
    } else if (defaultPipelineId) {
      // Post-saveAs path. onPipelineClick would reset
      // currentPipelineText to the GET-response's stale (pre-edit)
      // content, silently dropping any user edits that landed in
      // the gap between the save POST returning and this GET
      // response (tb-348). Select without resetting the buffer so
      // displayUnsavedPipelineIndication picks up edits as a real
      // diff and adds the * indicator.
      const pipeline = this.pipelines.find(p => p.id === defaultPipelineId);
      if (pipeline) {
        this.selectPipelineAfterSave(pipeline);
      }
    } else {
      // Initial-load path. If the user navigated mid-flight (e.g.
      // clicked Annotation Jobs while the first GET /api/pipelines
      // was still pending), a SECOND GET fires from the new
      // component's ngOnInit and its late response can clobber any
      // text the user typed in the meantime — same race family as
      // tb-348 but triggered by navigation, not save (tb-l7c, CI
      // gain-web-e2e #158). Preserve the buffer when it carries
      // user content that differs from the default pipeline's
      // saved content.
      const firstPipeline = this.pipelines[0];
      const userHasTyped = this.currentPipelineText.trim() !== ''
        && this.currentPipelineText.trim() !== firstPipeline?.content.trim();
      if (!firstPipeline) {
        this.clearSelection();
      } else if (userHasTyped) {
        this.selectPipelineAfterSave(firstPipeline);
      } else {
        this.onPipelineClick(firstPipeline);
      }
    }
    this.runValidationPendingOnLoad();
  }

  private runValidationPendingOnLoad(): void {
    if (this.validationPendingOnLoad) {
      this.validationPendingOnLoad = false;
      this.isConfigValid();
    }
  }

  /** Select no pipeline. The editor keeps its text. */
  private clearSelection(): void {
    this.selectedPipeline = null;
    this.updateDownloadLink();
    this.pipelineStateService.selectedPipelineId.set('');
    this.dropdownControl.setValue('');
    this.disableActions = false;
  }

  /** Point the selection at the freshly loaded copy of the same pipeline. */
  private rebindSelectedPipeline(): void {
    if (!this.selectedPipeline) {
      return;
    }
    const reloaded = this.pipelines.find(p => p.id === this.selectedPipeline.id);
    if (reloaded) {
      this.selectedPipeline = reloaded;
    }
  }

  /**
   * Select a freshly loaded pipeline without replacing the editor's text.
   *
   * The config is marked valid, and its error cleared, when the editor still
   * holds the pipeline's content. Text typed since then keeps the validity
   * and the error message its own validation gave it: each keystroke
   * marked it not valid, and only an answer for that text (already received,
   * or still to come from the debounce or the deferral from the load) marks
   * it valid again.
   */
  private selectPipelineAfterSave(pipeline: Pipeline): void {
    this.selectedPipeline = pipeline;
    if (!this.isPipelineChanged()) {
      this.configError = '';
      this.pipelineStateService.isConfigValid.set(true);
    }
    this.updateDownloadLink();
    this.pipelineStateService.selectedPipelineId.set(pipeline.id);
    this.dropdownControl.setValue(pipeline.name);
    this.displayUnsavedPipelineIndication();
    this.clearTemporaryPipeline();
    this.disableActions = false;
  }

  private restoreState(): void {
    const pipeline = this.pipelines.find(p => p.id === this.pipelineStateService.selectedPipelineId());
    this.currentTemporaryPipelineId = this.pipelineStateService.currentTemporaryPipelineId();
    this.currentTemporaryPipelineStatus = this.pipelineStateService.currentTemporaryPipelineStatus();
    this.currentPipelineText = this.pipelineStateService.currentPipelineText();

    if (pipeline) {
      this.selectedPipeline = pipeline;
      this.updateDownloadLink();
      const name = this.isPipelineChanged() ? `${pipeline.name} *` : pipeline.name;
      this.dropdownControl.setValue(name);
      this.clearTemporaryPipeline();
    }
  }

  private filter(value: string): Pipeline[] {
    const filterValue = this.normalizeValue(value);
    return this.pipelines.filter(p => this.normalizeValue(p.name).includes(filterValue));
  }

  private normalizeValue(value: string): string {
    return value.toLowerCase().replace(/\s/g, '');
  }

  public resetState(): void {
    this.onPipelineClick(this.pipelines[0]);
  }

  /**
   * Called by the editor on every change; validates once the typing settles.
   *
   * Kept separate from isConfigValid so that the callers who need to
   * validate *now* -- loading a pipeline, switching pipelines -- are not
   * delayed by a debounce meant for keystrokes.
   *
   * Only the *request* is debounced. Everything that tells the rest of the
   * app "this text is not known to be valid" happens on the keystroke: the
   * Annotate and Create buttons, and autoSavePipeline, gate on
   * isConfigValid, so leaving it true for the length of the debounce would
   * let a click inside that window act on text nothing had validated.
   */
  public onConfigChanged(): void {
    this.markConfigDirty();
    this.configChanged.next();
  }

  /**
   * Tell the rest of the app that the editor text is not known to be valid.
   *
   * Runs whatever the pipeline-list load state: only the validate request
   * waits for a load (isConfigValid defers it), the dirty mark does not.
   * A validate request already in flight is dropped: its answer is about
   * text the editor no longer holds.
   */
  private markConfigDirty(): void {
    this.pipelineValidationSubscription.unsubscribe();
    this.unselectPublicPipeline();
    this.displayUnsavedPipelineIndication();

    this.pipelineStateService.currentPipelineText.set(this.currentPipelineText);
    this.pipelineStateService.isConfigValid.set(false);
  }

  public isConfigValid(): void {
    if (!this.pipelinesLoaded) {
      this.validationPendingOnLoad = true;
      return;
    }
    this.validationPendingOnLoad = false;
    this.markConfigDirty();

    this.pipelineValidationSubscription = this.jobsService.validatePipelineConfig(this.currentPipelineText).pipe(
      take(1)
    ).subscribe({
      next: (errorReason: string) => {
        this.validationUnavailable = '';
        this.configError = errorReason;
        if (!this.configError) {
          this.pipelineStateService.isConfigValid.set(true);
          if (this.isPipelineChanged()) {
            // For new temp pipeline: autoSave sets ID
            this.autoSave().subscribe(() => this.getPipelineInfo());
          }
        } else {
          this.pipelineStateService.isConfigValid.set(false);
        }
      },
      // A request that never got an answer is not an answer about the
      // config. The server sheds validations when its bounded pool is full
      // (iossifovlab/gain#659), so this is a statement about the server, and
      // the same text will validate once the backlog drains. Reporting it
      // through configError would say "your pipeline is wrong" -- the wrong
      // thing to tell the user, and it would disable the editing actions
      // that gate on it. isConfigValid still goes false, because nothing
      // confirmed the config either.
      error: (error: Error) => {
        this.validationUnavailable = error.message;
        this.configError = '';
        this.pipelineStateService.isConfigValid.set(false);
      }
    });
  }

  private displayUnsavedPipelineIndication(): void {
    if (!this.selectedPipeline) {
      return;
    }

    if (this.isPipelineChanged() && !this.dropdownControl.value.includes(' *')) {
      this.dropdownControl.setValue(this.dropdownControl.value + ' *');
    } else if (!this.isPipelineChanged() && this.dropdownControl.value.includes(' *')) {
      this.dropdownControl.setValue(this.dropdownControl.value.replace(' *', ''));
      this.pipelineStateService.selectedPipelineId.set(this.selectedPipeline?.id || '');
      this.clearTemporaryPipeline();
    }
  }

  private unselectPublicPipeline(): void {
    if (this.selectedPipeline && this.selectedPipeline.type === 'default' && this.isPipelineChanged()) {
      this.selectedPipeline = null;
      this.updateDownloadLink();
      this.pipelineStateService.selectedPipelineId.set('');
      this.dropdownControl.setValue('');
    }
  }

  public onPipelineClick(pipeline: Pipeline): void {
    if (!pipeline) {
      return;
    }
    this.configError = '';
    this.validationUnavailable = '';
    this.clearSaveError();
    // The text a pending validation was for is being replaced.
    this.validationPendingOnLoad = false;
    this.pipelineStateService.isConfigValid.set(true);
    this.selectedPipeline = pipeline;
    this.pipelineStateService.selectedPipelineId.set(pipeline.id);
    this.currentPipelineText = pipeline.content;
    this.pipelineStateService.currentPipelineText.set(pipeline.content);

    this.dropdownControl.setValue(this.selectedPipeline.name);
    this.clearTemporaryPipeline();
    this.updateDownloadLink();
    this.disableActions = false;
  }

  private currentPipelineInfoId(): string {
    return this.pipelineStateService.currentTemporaryPipelineId()
      || this.pipelineStateService.selectedPipelineId();
  }

  private getPipelineInfo(): void {
    this.cancelPipelineInfoPoll();
    const seq = ++this.pipelineInfoRequestSeq;
    this.pipelineInfoLoading = false;
    this.pipelineInfo = null;
    this.pipelineStateService.pipelineInfo.set(null);
    const tempId = this.pipelineStateService.currentTemporaryPipelineId();
    const selectedId = this.pipelineStateService.selectedPipelineId();
    const id = tempId || selectedId;
    if (!id) {
      return;
    }
    this.pipelineInfoLoading = true;
    this.requestPipelineInfo(id, tempId, seq, PIPELINE_INFO_POLL_FIRST_DELAY_MS);
  }

  // A response is stale when its pipeline is no longer current, or when a
  // newer request for the same pipeline was sent.
  private isPipelineInfoStale(id: string, seq: number): boolean {
    return this.currentPipelineInfoId() !== id
      || seq !== this.pipelineInfoRequestSeq;
  }

  private requestPipelineInfo(id: string, tempId: string, seq: number, pollDelayMs: number): void {
    this.annotationPipelineService.getPipelineInfo(id).pipe(
      take(1)
    ).subscribe({
      next: res => {
        // Ignore a stale response for a pipeline that is no longer current. A
        // request can still be in flight when the user clears (New pipeline) or
        // switches pipelines. Without this guard the late response overwrites
        // the freshly-cleared status bar, leaving stale counts (e.g. 13->0->13).
        if (this.isPipelineInfoStale(id, seq)) {
          return;
        }
        // The endpoint does not wait for the build (gain#2654): while the
        // build runs, the status bar keeps its loading state and the editor
        // asks again.
        if (res?.status === 'loading') {
          this.schedulePipelineInfoPoll(id, tempId, seq, pollDelayMs);
          return;
        }
        this.pipelineInfoLoading = false;
        this.pipelineInfo = res;
        this.pipelineStateService.pipelineInfo.set(res);
        // A `loaded` answer means that the GRR build finished, i.e. the
        // temporary pipeline is loaded. Treat it as the authoritative 'loaded'
        // signal so the editor converges even when the one-shot WS
        // 'pipeline_status: loaded' frame was missed (#160): the shared
        // multicast socket can hand that frame to the job_status stream --
        // which discards it -- before the editor's pipeline_status stream
        // attaches to an already-open socket that never re-connects.
        if (tempId && id === tempId) {
          this.currentTemporaryPipelineStatus = 'loaded';
          this.currentTemporaryPipelineError = undefined;
          this.pipelineStateService.currentTemporaryPipelineStatus.set('loaded');
        }
      },
      error: (err: unknown) => {
        // Same staleness guard: a late failure for a superseded pipeline must
        // not wipe the current pipeline's info.
        if (this.isPipelineInfoStale(id, seq)) {
          return;
        }
        this.pipelineInfoLoading = false;
        this.pipelineInfo = null;
        this.pipelineStateService.pipelineInfo.set(null);
        // A 400 means that the build of the pipeline failed.
        if (tempId && id === tempId && err instanceof HttpErrorResponse && err.status === 400) {
          this.currentTemporaryPipelineStatus = 'failed';
          this.currentTemporaryPipelineError = buildErrorOf(err);
          this.pipelineStateService.currentTemporaryPipelineStatus.set('failed');
        }
      }
    });
  }

  private schedulePipelineInfoPoll(id: string, tempId: string, seq: number, delayMs: number): void {
    this.cancelPipelineInfoPoll();
    const pollNow = (): void => {
      this.cancelPipelineInfoPoll();
      if (this.isPipelineInfoStale(id, seq)) {
        return;
      }
      this.requestPipelineInfo(
        id, tempId, seq, Math.min(delayMs * 2, PIPELINE_INFO_POLL_MAX_DELAY_MS)
      );
    };
    this.pipelineInfoPollNow = pollNow;
    this.pipelineInfoPoll = timer(delayMs).subscribe(pollNow);
  }

  private cancelPipelineInfoPoll(): void {
    this.pipelineInfoPoll.unsubscribe();
    this.pipelineInfoPollNow = null;
  }

  public selectPipelineByName(pipelineName: string): void {
    const pipeline = this.pipelines.find(p => p.name === pipelineName);
    if (pipeline) {
      this.onPipelineClick(pipeline);
    }
  }

  public clearTemporaryPipeline(): void {
    this.currentTemporaryPipelineId = '';
    this.currentTemporaryPipelineStatus = null;
    this.currentTemporaryPipelineError = undefined;
    this.pipelineStateService.currentTemporaryPipelineId.set('');
    this.pipelineStateService.currentTemporaryPipelineStatus.set(null);
  }

  public clearPipelineInput(): void {
    if (this.areThereUnsavedChanges()) {
      this.pipelineInputRef.setDisabledState(true);
      this.showConfimPipelineChangePopup = true;
    } else {
      this.dropdownControl.setValue('');
      this.pipelineInputRef.openPanel();
    }
  }

  public confirmChange(confirm: boolean): void {
    this.showConfimPipelineChangePopup = false;
    this.pipelineInputRef.setDisabledState(false);
    if (confirm) {
      this.dropdownControl.setValue('');

      // open dropdown after Angular is done updating the view
      this.ngZone.onStable.pipe(take(1)).subscribe(() => {
        this.pipelineInputRef.openPanel();
      });
    }
  }

  public confirmCreate(confirm: boolean): void {
    this.showConfimPipelineCreatePopup = false;
    if (confirm) {
      this.doClear();
    }
  }

  public displayPipelineNameInInput(): void {
    if (!this.selectedPipeline || this.dropdownControl.value) {
      return;
    }

    this.dropdownControl.setValue(this.selectedPipeline.name);
    this.displayUnsavedPipelineIndication();
  }

  public get editorPipelineId(): string {
    return this.currentTemporaryPipelineId || this.selectedPipeline?.id;
  }

  public openAnnotatorFormModal(isResourceWorkflow = false): void {
    const pipelineId = this.editorPipelineId;
    if (!pipelineId) {
      return;
    }
    const isMobile = this.viewportService.isMobile();
    const newAnnotatorModal = this.dialog.open(NewAnnotatorComponent, {
      id: 'newAnnotator',
      data: {
        pipelineId: pipelineId,
        isResourceWorkflow: isResourceWorkflow
      },
      height: isMobile ? '85vh' : '70vh',
      width: isMobile ? '95vw' : '80vw',
      maxWidth: isMobile ? '95vw' : '1500px',
      minWidth: isMobile ? 'unset' : '500px',
    });

    newAnnotatorModal.afterClosed().subscribe((result: string) => {
      if (result) {
        this.currentPipelineText += result;
        this.pipelineStateService.currentPipelineText.set(this.currentPipelineText);
        this.autoScroll();
      }
    });
  }

  private autoScroll(): void {
    const editor = this.editorInstance;
    if (!editor) {
      return;
    }
    const contentChangeDisposable = editor.onDidChangeModelContent(() => {
      editor.revealLine(editor.getModel().getLineCount(), 1);
      contentChangeDisposable.dispose();
    });
  }

  public clearPipeline(): void {
    if (!this.currentPipelineText && !this.selectedPipeline) {
      return;
    }

    if (this.areThereUnsavedChanges()) {
      this.showConfimPipelineCreatePopup = true;
    } else {
      this.doClear();
    }
  }

  public doClear(): void {
    // A request in flight is now stale and its response is dropped, so the
    // loading state ends here.
    this.pipelineInfoLoading = false;
    this.pipelineInfo = null;
    this.pipelineStateService.pipelineInfo.set(null);
    this.selectedPipeline = null;
    this.updateDownloadLink();
    this.pipelineStateService.selectedPipelineId.set('');
    this.currentPipelineText = '';
    this.pipelineStateService.currentPipelineText.set('');
    this.dropdownControl.setValue('');
    this.clearTemporaryPipeline();
    // Validate the cleared text directly. The editor reports the change
    // through ngModelChange only once monaco has loaded; a clear that lands
    // before then reaches the editor silently. When it does report, the
    // debounce folds both into one request.
    this.onConfigChanged();
  }

  private areThereUnsavedChanges(): boolean {
    return (
      this.dropdownControl.value.includes(' *') ||
      this.currentTemporaryPipelineId
    ) &&
      Boolean(this.currentPipelineText);
  }

  public saveAs(): void {
    this.disableActions = true;
    const newNameModalRef = this.dialog.open(this.nameInputTemplateRef, {
      id: 'setPipelineName',
      width: this.viewportService.isMobile() ? '90vw' : '30vw',
      maxWidth: this.viewportService.isMobile() ? '90vw' : '700px'
    });

    let savedName = '';
    let savedContent = '';
    let generation = 0;
    newNameModalRef.afterClosed().pipe(
      switchMap((name: string) => {
        if (name) {
          savedName = name;
          savedContent = this.currentPipelineText;
          generation = this.clearSaveError();
          return this.annotationPipelineService.savePipeline('', name, savedContent);
        }
        this.disableActions = false;
        return of(null);
      }),
    ).subscribe({
      next: (pipelineId: string) => {
        if (!pipelineId) {
          return;
        }
        const saved = new Pipeline(pipelineId, savedName, savedContent, 'user', 'loading');
        const frames = new Map<string, PipelineNotification>();
        this.saveAsFrames = frames;
        this.getPipelines(pipelineId, false, savedPipelinePatch(saved, id => frames.get(id)));
      },
      error: (err: unknown) => this.onSaveRefused(err, generation),
    });
  }

  /** Clear the shown save error, and return the new save generation. */
  private clearSaveError(): number {
    this.saveError = '';
    this.saveGeneration += 1;
    return this.saveGeneration;
  }

  /**
   * Show why the backend refused the save of `generation`. A newer save or
   * a newer pipeline selection hides the refusal of an older save.
   */
  private showSaveError(err: unknown, generation: number): void {
    if (generation === this.saveGeneration) {
      this.saveError = saveErrorOf(err);
    }
  }

  /** Show why the backend refused a save, and enable the actions again. */
  private onSaveRefused(err: unknown, generation: number): void {
    this.showSaveError(err, generation);
    this.disableActions = false;
  }

  public autoSave(): Observable<string> {
    const generation = this.clearSaveError();
    return this.annotationPipelineService.savePipeline(
      this.currentTemporaryPipelineId,
      '',
      this.currentPipelineText,
    ).pipe(
      tap((pipelineId: string) => {
        // Set what ID should be used for the next autosave
        // it's better to reuse the same temporary pipeline. The response
        // also replaces an id adopted from a frame of another session.
        if (this.currentTemporaryPipelineId !== pipelineId) {
          this.currentTemporaryPipelineId = pipelineId;
          this.pipelineStateService.currentTemporaryPipelineId.set(pipelineId);
          // Immediately mark as loading to prevent incoming notifications
          // from being misattributed to the previous pipeline
          this.currentTemporaryPipelineStatus = 'loading';
          this.pipelineStateService.currentTemporaryPipelineStatus.set('loading');
          this.updateDownloadLink();
        }
      }),
      // The editor shows the cause, and the callers get no id: a wrapper
      // must not annotate or create a job on a pipeline that is not saved.
      catchError((err: unknown) => {
        this.showSaveError(err, generation);
        return EMPTY;
      }),
    );
  }

  public save(): void {
    if (!this.isPipelineChanged() || !this.selectedPipeline) {
      return;
    }

    this.disableActions = true;
    const generation = this.clearSaveError();

    const target = this.selectedPipeline;
    const savedContent = this.currentPipelineText;
    this.annotationPipelineService.savePipeline(
      target.id,
      target.name,
      savedContent,
    ).subscribe({
      next: (pipelineId: string) => {
        if (!pipelineId) {
          return;
        }
        const saved = new Pipeline(
          pipelineId, target.name, savedContent, target.type, target.status, target.error,
        );
        this.getPipelines(pipelineId, false, savedPipelinePatch(saved));
      },
      error: (err: unknown) => this.onSaveRefused(err, generation),
    });
  }

  public delete(): void {
    if (!this.selectedPipeline?.id) {
      return;
    }
    const deletedId = this.selectedPipeline.id;
    this.annotationPipelineService.deletePipeline(deletedId).subscribe(() => {
      // Reset the editor buffer before the post-delete getPipelines().
      // Otherwise the no-arg branch's userHasTyped heuristic (tb-l7c) sees
      // the deleted pipeline's content as "user-typed" and routes through
      // selectPipelineAfterSave + displayUnsavedPipelineIndication, which
      // appends a stray * to the default pipeline that takes its place.
      this.currentPipelineText = '';
      this.pipelineStateService.currentPipelineText.set('');
      this.pipelineStateService.pipelines.set([]);
      this.getPipelines('', false, {
        apply: pipelines => pipelines.filter(p => p.id !== deletedId),
        selectId: '',
      });
    });
    this.showConfimDeletePopup = false;
  }

  public saveName(name: string): void {
    if (this.pipelines.some(p => p.name === name)) {
      this.invalidPipelineName = true;
      return;
    }
    this.invalidPipelineName = false;
    this.dialog.getDialogById('setPipelineName').close(name);
  }

  public cancel(): void {
    this.invalidPipelineName = false;
    this.dialog.getDialogById('setPipelineName').close();
  }

  public isPipelineChanged(): boolean {
    return this.selectedPipeline?.content.trim() !== this.currentPipelineText.trim();
  }

  @HostListener('window:keydown.meta.s', ['$event'])
  @HostListener('document:keydown.control.s', ['$event'])
  public onKeydownHandler(event: Event): void {
    event.preventDefault();
    if (this.selectedPipeline && this.selectedPipeline.type === 'user' && !this.configError && this.isUserLoggedIn) {
      this.save();
    }
  }

  public expandTextarea(): void {
    this.editorWidth = 95; // 95vw
    this.hideParentComponents();
  }

  public shrinkTextarea(): void {
    this.editorWidth = null; // null lets CSS width: 40vw take over
    this.showParentComponents();
  }

  @HostListener('document:click')
  public onDocumentClick(): void {
    this.showMobileActions = false;
  }

  @HostListener('window:resize')
  public onWindowResize(): void {
    if (window.innerWidth <= 1200) {
      this.shrinkTextarea();
    }
  }

  private showParentComponents(): void {
    this.pipelineStateService.hideComponents.set(false);
  }

  private hideParentComponents(): void {
    if (window.innerWidth > 1200) {
      this.pipelineStateService.hideComponents.set(true);
    }
  }

  public ngOnDestroy(): void {
    this.pipelineStateService.editorWidth.set(this.editorWidth);

    if (this.resizeObserver) {
      this.resizeObserver.disconnect();
    }
    this.socketNotificationSubscription.unsubscribe();
    this.pipelineValidationSubscription.unsubscribe();
    this.configChangedSubscription.unsubscribe();
    this.reconnectionSubscription.unsubscribe();
    this.cancelPipelineInfoPoll();
    // Makes each pipeline_status response still in flight stale, so a late
    // `loading` answer schedules no poll on the destroyed editor.
    this.pipelineInfoRequestSeq++;
    this.saveAsFrames = null;
  }

  private updateDownloadLink(): void {
    const id = this.currentTemporaryPipelineId || this.selectedPipeline?.id;
    this.downloadDocLink = id
      ? this.annotationPipelineService.getDownloadAnnotateDocumentationUrl(id)
      : '';
  }
}

