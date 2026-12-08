import { inject, Injectable, InjectionToken } from '@angular/core';
import {
  BehaviorSubject,
  concatWith,
  defer,
  filter,
  map,
  Observable,
  shareReplay,
  Subject,
  switchMap,
  take,
  tap,
  throwError,
  timer,
} from 'rxjs';
import { webSocket, WebSocketSubject } from 'rxjs/webSocket';
import { environment } from '../../../environments/environment';
import { JobNotification, PipelineNotification } from './socket-notifications';

/**
 * Creates the socket of `SocketNotificationsService`. The default is the
 * `webSocket()` of rxjs. A spec provides a fake factory in its place.
 */
export const WEB_SOCKET_FACTORY = new InjectionToken<typeof webSocket>('WEB_SOCKET_FACTORY', {
  providedIn: 'root',
  factory: (): typeof webSocket => webSocket,
});

/**
 * Run `resubscribe` and emit once, on the next signal of `opened$`.
 *
 * A consumer calls this after `reopenConnection()` emits. The consumer
 * subscribes to its notifications again at once, because `webSocket()`
 * opens the socket only on the first subscription. The consumer runs its
 * catch-up refetch when the returned observable emits. Thus a failed
 * reconnect sends no refetch, and no notification is lost between the
 * refetch and the open. Unsubscribe to release the wait for the open.
 */
export function resubscribeThenAwaitOpen(
  opened$: Observable<void>,
  resubscribe: () => void,
): Observable<void> {
  return new Observable<void>(subscriber => {
    // Listen first: a socket can confirm its open while resubscribe() runs.
    const opened = opened$.pipe(take(1)).subscribe(subscriber);
    resubscribe();
    return opened;
  });
}

@Injectable({
  providedIn: 'root'
})
export class SocketNotificationsService {
  public constructor() { }

  private readonly webSocketFactory = inject(WEB_SOCKET_FACTORY);
  private readonly socketNotificationsUrl = `${environment.socketPath}/notifications`;
  private socketNotifications: WebSocketSubject<object> | null = null;
  private readonly socket$ = new BehaviorSubject<WebSocketSubject<object> | null>(null);
  private reconnectionAttempts = 0;
  // Attempts up to this many ramp through exponential backoff; beyond it the
  // service keeps retrying on a longer cooldown (never permanently refuses) so
  // a server that eventually returns still triggers a real open that resets
  // the counter -- no page reload required.
  private readonly maxReconnectionAttempts = 5;
  private readonly reconnectionCooldownMs = 30000;
  private pendingReconnection$: Observable<void> | null = null;
  private readonly connectionOpenedSubject = new Subject<void>();

  /**
   * Emits each time the current socket confirms an open. A consumer that
   * reconnects runs its catch-up refetch on this signal, not on the
   * emission of `reopenConnection()`, which only creates the socket.
   * An open of a socket that a reconnect has already replaced is ignored.
   */
  public readonly connectionOpened$: Observable<void> =
    this.connectionOpenedSubject.asObservable();

  public ensureConnected(): void {
    if (!this.socketNotifications) {
      const socket: WebSocketSubject<object> = this.webSocketFactory({
        url: this.socketNotificationsUrl,
        openObserver: {
          // Only a confirmed connection resets the backoff counter.
          // webSocket() connects lazily, so resetting anywhere else
          // (e.g. on socket creation) would defeat the backoff entirely.
          next: () => {
            this.reconnectionAttempts = 0;
            if (this.socketNotifications === socket) {
              this.connectionOpenedSubject.next();
            }
          },
        },
      });
      this.socketNotifications = socket;
      this.socket$.next(socket);
    }
  }

  private reconnectOnClose<T>(): (source: Observable<T>) => Observable<T> {
    return source => source.pipe(
      // Every disconnect signal is routed to the single consumer-driven
      // reconnect backoff. Error closes (CloseEvent for an unclean drop, Event
      // for the common abnormal-drop path) propagate untouched. A GRACEFUL
      // server close instead completes the inner socket -- switchMap over the
      // socket$ BehaviorSubject would swallow that completion and silently stop
      // notifications, so convert it into the same CloseEvent the error path
      // emits. A genuine consumer unsubscribe tears the source down without
      // completing, so concatWith does not fire spuriously.
      concatWith(throwError(() => new CloseEvent('close')))
    );
  }

  public getJobNotifications(): Observable<JobNotification> {
    return this.socket$.pipe(
      filter((ws): ws is WebSocketSubject<object> => ws !== null),
      switchMap(ws => ws.pipe(
        filter(n => n['type'] === 'job_status'),
        map((n: object) => JobNotification.fromJson(n)),
        this.reconnectOnClose()
      ))
    );
  }

  public getPipelineNotifications(): Observable<PipelineNotification> {
    return this.socket$.pipe(
      filter((ws): ws is WebSocketSubject<object> => ws !== null),
      switchMap(ws => ws.pipe(
        filter(n => n['type'] === 'pipeline_status'),
        map((n: object) => PipelineNotification.fromJson(n)),
        this.reconnectOnClose()
      ))
    );
  }

  public reopenConnection(): Observable<void> {
    // Lazy: an attempt -- and its backoff delay -- starts only on subscribe.
    return defer(() => {
      // A reconnection is already in flight: share it so concurrent callers
      // wait for the same attempt instead of spawning parallel ones.
      if (this.pendingReconnection$) {
        return this.pendingReconnection$;
      }

      const delayMs = this.nextReconnectDelayMs();
      this.reconnectionAttempts++;

      this.pendingReconnection$ = timer(delayMs).pipe(
        tap(() => {
          // Release the slot first, before subscribers are notified and before
          // ensureConnected() can throw, so any reconnect from here on --
          // including after a failed attempt -- starts a fresh, backed-off one.
          this.pendingReconnection$ = null;
          // Create a new WebSocket without force-closing the old one; let the
          // old connection die naturally to avoid a "closed before connection
          // established" error. Only a confirmed open (openObserver) resets
          // reconnectionAttempts, so a down server keeps backing off.
          this.socketNotifications = null;
          this.ensureConnected();
        }),
        map(() => undefined as void), // Convert timer output to void
        // Share the attempt among its joiners and keep the timer running even
        // if they all unsubscribe, so the slot is always released.
        shareReplay(1)
      );
      return this.pendingReconnection$;
    });
  }

  private nextReconnectDelayMs(): number {
    // Delay sequence: 200ms, 1s, 2s, 4s, 8s, then 30s for every later attempt.
    // The first attempt is fast to allow session sync in CI; the next ones
    // back off exponentially. Once maxReconnectionAttempts have run, keep
    // retrying on the cooldown rather than refusing, so a server that
    // eventually returns still yields a real open that resets the counter.
    if (this.reconnectionAttempts === 0) {
      return 200;
    }
    if (this.reconnectionAttempts >= this.maxReconnectionAttempts) {
      return this.reconnectionCooldownMs;
    }
    return 1000 * Math.pow(2, this.reconnectionAttempts - 1);
  }
}
