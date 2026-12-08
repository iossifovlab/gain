
import { TestBed } from '@angular/core/testing';
import { Observable, Subject, firstValueFrom } from 'rxjs';
import {
  SocketNotificationsService,
  WEB_SOCKET_FACTORY,
  resubscribeThenAwaitOpen,
} from './socket-notifications.service';
import { JobNotification, PipelineNotification } from './socket-notifications';

// The fake of the `webSocket()` of rxjs that each service of this spec calls.
const webSocket = vi.fn();

function createService(): SocketNotificationsService {
  return TestBed.runInInjectionContext(() => new SocketNotificationsService());
}

describe('SocketNotificationsService', () => {
  let subject: Subject<object>;
  let service: SocketNotificationsService;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [{ provide: WEB_SOCKET_FACTORY, useValue: webSocket }],
    });
    subject = new Subject<object>();
    webSocket.mockReturnValue(subject);
    service = createService();
    service.ensureConnected();
  });

  afterEach(() => {
    vi.resetAllMocks();
    vi.useRealTimers();
  });

  it('should get job failed notification', async() => {
    // eslint-disable-next-line camelcase
    const payloadJobFail = { type: 'job_status', job_id: 123, status: 4 };
    const convertedFail = new JobNotification(123, 'failed');
    const spy = vi.spyOn(JobNotification, 'fromJson').mockReturnValue(convertedFail);

    const resultPromise = firstValueFrom(service.getJobNotifications());
    subject.next(payloadJobFail);
    const result = await resultPromise;

    expect(spy).toHaveBeenCalledWith(payloadJobFail);
    expect(result).toBe(convertedFail);
  });


  it('should get job notifications only', async() => {
    const payloadIgnored = { type: 'other', foo: 'bar' };
    // eslint-disable-next-line camelcase
    const payloadJobSuccess = { type: 'job_status', job_id: 122, status: 3 };

    const convertedSuccess = new JobNotification(122, 'success');
    const spy = vi.spyOn(JobNotification, 'fromJson').mockReturnValue(convertedSuccess);

    const resultPromise = firstValueFrom(service.getJobNotifications());

    // push an ignored message first
    subject.next(payloadIgnored);
    // push a job message which should be emitted
    subject.next(payloadJobSuccess);
    const result = await resultPromise;

    expect(spy).toHaveBeenCalledWith(payloadJobSuccess);
    expect(result).toBe(convertedSuccess);
  });

  it('gets pipeline notifications', async() => {
    const payloadIgnored = { type: 'whatever' };
    // eslint-disable-next-line camelcase
    const payloadPipeline = { type: 'pipeline_status', status: 'loading', pipeline_id: 'p1' };

    const converted = new PipelineNotification('p1', 'loading');
    const spy = vi.spyOn(PipelineNotification, 'fromJson').mockReturnValue(converted);

    const resultPromise = firstValueFrom(service.getPipelineNotifications());

    subject.next(payloadIgnored);
    subject.next(payloadPipeline);

    const result = await resultPromise;

    expect(spy).toHaveBeenCalledWith(payloadPipeline);
    expect(result).toBe(converted);
  });

  it('should propagate non-retryable errors for job notifications', async() => {
    const error = new Error('connection error');
    const resultPromise = firstValueFrom(service.getJobNotifications());
    subject.error(error);
    await expect(resultPromise).rejects.toThrow('connection error');
  });

  it('should propagate non-retryable errors for pipeline notifications', async() => {
    const error = new Error('connection error');
    const resultPromise = firstValueFrom(service.getPipelineNotifications());
    subject.error(error);
    await expect(resultPromise).rejects.toThrow('connection error');
  });

  describe('retry behavior', () => {
    function makeMultiSubscriptionWs(): { subjects: Subject<object>[] } {
      const subjects: Subject<object>[] = [];
      const mockWs = new Observable<object>(subscriber => {
        const s = new Subject<object>();
        subjects.push(s);
        const sub = s.subscribe(subscriber);
        return (): void => sub.unsubscribe();
      });
      webSocket.mockReturnValue(mockWs);
      service = createService();
      service.ensureConnected();
      return { subjects: subjects };
    }

    const calls = (): number => webSocket.mock.calls.length;

    function connectWithFakeTimers(): void {
      vi.useFakeTimers();
      webSocket.mockReturnValue(new Subject<object>());
      service = createService();
      service.ensureConnected();
    }

    it('should propagate CloseEvent for job notifications', () => {
      const { subjects } = makeMultiSubscriptionWs();
      const errorSpy = vi.fn();

      service.getJobNotifications().subscribe({ error: errorSpy });
      const closeEvent = new CloseEvent('close');
      subjects[0].error(closeEvent);

      expect(errorSpy).toHaveBeenCalledWith(closeEvent);
    });

    it('should propagate CloseEvent for pipeline notifications', () => {
      const { subjects } = makeMultiSubscriptionWs();
      const errorSpy = vi.fn();

      service.getPipelineNotifications().subscribe({ error: errorSpy });
      const closeEvent = new CloseEvent('close');
      subjects[0].error(closeEvent);

      expect(errorSpy).toHaveBeenCalledWith(closeEvent);
    });

    it('propagates an Event error to the consumer instead of retrying internally', () => {
      const { subjects } = makeMultiSubscriptionWs();
      const errorSpy = vi.fn();

      service.getJobNotifications().subscribe({ error: errorSpy });
      const event = new Event('error');
      subjects[0].error(event);

      // The service no longer swallows Event errors: a single consumer-driven
      // backoff owns reconnection, so the Event surfaces to the consumer and
      // no internal re-subscribe happens.
      expect(errorSpy).toHaveBeenCalledWith(event);
      expect(subjects).toHaveLength(1);
    });

    it('turns a clean socket completion into a reconnect trigger', () => {
      const { subjects } = makeMultiSubscriptionWs();
      vi.spyOn(JobNotification, 'fromJson')
        .mockReturnValue(new JobNotification(1, 'success'));
      const nextSpy = vi.fn();
      const errorSpy = vi.fn();

      service.getJobNotifications().subscribe({ next: nextSpy, error: errorSpy });

      // eslint-disable-next-line camelcase
      subjects[0].next({ type: 'job_status', job_id: 1, status: 3 });
      expect(nextSpy).toHaveBeenCalledWith(expect.any(JobNotification));

      // A graceful server close completes the inner socket. switchMap would
      // swallow that completion, silently stopping notifications. The service
      // must convert it into the same close signal the error path emits so the
      // consumer drives a reconnect.
      subjects[0].complete();
      expect(errorSpy).toHaveBeenCalledWith(expect.any(CloseEvent));
    });

    it('does not treat a consumer unsubscribe as a reconnect trigger', () => {
      const { subjects } = makeMultiSubscriptionWs();
      const errorSpy = vi.fn();

      const sub = service.getJobNotifications().subscribe({ error: errorSpy });
      sub.unsubscribe();
      // A late completion after teardown must not resurface as a reconnect.
      subjects[0].complete();

      expect(errorSpy).not.toHaveBeenCalled();
    });

    it('recovers on its own once the server returns after exceeding the cap', () => {
      vi.useFakeTimers();
      // Server down: every socket subscription drops with a CloseEvent.
      const serverDown = (): Observable<object> =>
        new Observable<object>(subscriber => subscriber.error(new CloseEvent('close')));
      // Server up: a subscription confirms a real open (resets the backoff).
      const serverBack = (config: { openObserver: { next: () => void } }): Observable<object> =>
        new Observable<object>(() => config.openObserver.next());
      webSocket.mockImplementation(serverDown);
      service = createService();

      // A consumer that reconnects on every close, exactly like the real
      // components -- no manual openObserver call anywhere.
      const resubscribe = (): void => {
        service.getJobNotifications().subscribe({
          error: () => {
            service.reopenConnection().subscribe({ next: () => resubscribe() });
          }
        });
      };
      resubscribe();

      // Server stays down long past maxReconnectionAttempts.
      vi.advanceTimersByTime(200000);

      // Server returns: the next scheduled reconnect opens a live socket.
      webSocket.mockImplementation(serverBack);
      vi.advanceTimersByTime(60000);

      // A confirmed open reset the backoff: the next reconnect uses the 200ms
      // fast path again -- the system recovered without a page reload and
      // without ever manually invoking openObserver.
      const before = webSocket.mock.calls.length;
      service.reopenConnection().subscribe();
      vi.advanceTimersByTime(199);
      expect(webSocket.mock.calls).toHaveLength(before);
      vi.advanceTimersByTime(1);
      expect(webSocket.mock.calls).toHaveLength(before + 1);
    });

    it('uses increasing backoff delays across reconnect attempts without a successful open', () => {
      vi.useFakeTimers();
      webSocket.mockReturnValue(new Subject<object>());
      service = createService();
      service.ensureConnected();

      // 200ms first (fast retry for CI session sync), then exponential
      // backoff 1s, 2s, 4s, 8s, then the 30s cooldown once 5 attempts ran.
      for (const delayMs of [200, 1000, 2000, 4000, 8000, 30000]) {
        service.reopenConnection().subscribe();
        const before = calls();
        vi.advanceTimersByTime(delayMs - 1);
        expect(calls()).toBe(before);
        vi.advanceTimersByTime(1);
        expect(calls()).toBe(before + 1);
      }
    });

    it('keeps retrying at a capped cooldown after the cap instead of refusing', () => {
      vi.useFakeTimers();
      webSocket.mockReturnValue(new Subject<object>());
      service = createService();
      service.ensureConnected();

      for (let i = 0; i < 5; i++) {
        service.reopenConnection().subscribe({ error: () => { /* ignore */ } });
        vi.advanceTimersByTime(30000);
      }

      // Past the cap the service must NOT permanently refuse (old behavior:
      // throwError). It keeps retrying on a longer cooldown so a real open can
      // still reset the backoff. The next reconnect fires after the cooldown.
      const errorSpy = vi.fn();
      const before = webSocket.mock.calls.length;
      service.reopenConnection().subscribe({ error: errorSpy });
      vi.advanceTimersByTime(30000);
      expect(errorSpy).not.toHaveBeenCalled();
      expect(webSocket.mock.calls).toHaveLength(before + 1);
    });

    it('shares a single reconnection across concurrent callers', () => {
      vi.useFakeTimers();
      webSocket.mockReturnValue(new Subject<object>());
      service = createService();
      service.ensureConnected();

      const before = webSocket.mock.calls.length;
      const obs1 = service.reopenConnection();
      const obs2 = service.reopenConnection();

      obs1.subscribe();
      obs2.subscribe();
      vi.advanceTimersByTime(200);

      // Only one socket recreation despite two concurrent callers.
      expect(webSocket.mock.calls).toHaveLength(before + 1);
    });

    it('resets the backoff to the 200ms branch once a socket confirms open', () => {
      vi.useFakeTimers();
      let openObserver: { next: () => void } = { next: () => { /* replaced on socket creation */ } };
      webSocket.mockImplementation(
        (config: { openObserver: { next: () => void } }) => {
          openObserver = config.openObserver;
          return new Subject<object>();
        }
      );
      service = createService();
      service.ensureConnected();

      // A few failed attempts advance the backoff off the 200ms branch.
      for (let i = 0; i < 3; i++) {
        service.reopenConnection().subscribe();
        vi.advanceTimersByTime(10000);
      }

      // Server comes back: the live socket confirms it has opened.
      openObserver.next();

      // Reconnection works again from the 200ms branch.
      const before = webSocket.mock.calls.length;
      service.reopenConnection().subscribe();
      vi.advanceTimersByTime(199);
      expect(webSocket.mock.calls).toHaveLength(before);
      vi.advanceTimersByTime(1);
      expect(webSocket.mock.calls).toHaveLength(before + 1);
    });

    it('signals a confirmed open, not the elapsed reconnect timer', () => {
      vi.useFakeTimers();
      let openObserver!: { next: () => void };
      webSocket.mockImplementation(
        (config: { openObserver: { next: () => void } }) => {
          openObserver = config.openObserver;
          return new Subject<object>();
        }
      );
      service = createService();
      service.ensureConnected();
      const openedSpy = vi.fn();
      service.connectionOpened$.subscribe(openedSpy);

      service.reopenConnection().subscribe();
      vi.advanceTimersByTime(200);
      expect(openedSpy).not.toHaveBeenCalled();

      openObserver.next();
      expect(openedSpy).toHaveBeenCalledTimes(1);
    });

    it('ignores a late open of a socket that a reconnect replaced', () => {
      vi.useFakeTimers();
      const openObservers: { next: () => void }[] = [];
      webSocket.mockImplementation(
        (config: { openObserver: { next: () => void } }) => {
          openObservers.push(config.openObserver);
          return new Subject<object>();
        }
      );
      service = createService();
      service.ensureConnected();
      const openedSpy = vi.fn();
      service.connectionOpened$.subscribe(openedSpy);

      service.reopenConnection().subscribe();
      vi.advanceTimersByTime(200);
      openObservers[0].next();

      expect(openedSpy).not.toHaveBeenCalled();
    });

    it('picks the reconnect delay when subscribed, not when called', () => {
      vi.useFakeTimers();
      let openObserver!: { next: () => void };
      webSocket.mockImplementation(
        (config: { openObserver: { next: () => void } }) => {
          openObserver = config.openObserver;
          return new Subject<object>();
        }
      );
      service = createService();
      service.ensureConnected();
      for (let i = 0; i < 3; i++) {
        service.reopenConnection().subscribe();
        vi.advanceTimersByTime(10000);
      }

      // Called while backed off, never subscribed; then the server confirms
      // an open, which resets the backoff.
      service.reopenConnection();
      openObserver.next();

      // The next subscribed reconnect uses the fresh 200ms first attempt.
      const before = calls();
      service.reopenConnection().subscribe();
      vi.advanceTimersByTime(199);
      expect(calls()).toBe(before);
      vi.advanceTimersByTime(1);
      expect(calls()).toBe(before + 1);
    });

    it('backs off to the next delay after a failed attempt', () => {
      connectWithFakeTimers();
      webSocket.mockImplementationOnce(() => {
        throw new Error('socket creation failed');
      });
      const errorSpy = vi.fn();
      service.reopenConnection().subscribe({ error: errorSpy });
      vi.advanceTimersByTime(200);
      expect(errorSpy).toHaveBeenCalledWith(new Error('socket creation failed'));

      const before = calls();
      service.reopenConnection().subscribe({ error: () => { /* ignore */ } });
      vi.advanceTimersByTime(999);
      expect(calls()).toBe(before);
      vi.advanceTimersByTime(1);
      expect(calls()).toBe(before + 1);
    });

    it('neither reconnects nor advances the backoff for a call that is never subscribed', () => {
      connectWithFakeTimers();
      const before = calls();

      service.reopenConnection();
      vi.advanceTimersByTime(60000);
      expect(calls()).toBe(before);

      // The next subscribed attempt is still the 200ms first attempt.
      service.reopenConnection().subscribe();
      vi.advanceTimersByTime(199);
      expect(calls()).toBe(before);
      vi.advanceTimersByTime(1);
      expect(calls()).toBe(before + 1);
    });

    it('starts a fresh backed-off attempt when reconnecting from the next handler', () => {
      connectWithFakeTimers();
      const before = calls();

      service.reopenConnection().subscribe(() => service.reopenConnection().subscribe());
      vi.advanceTimersByTime(200);
      expect(calls()).toBe(before + 1);
      vi.advanceTimersByTime(999);
      expect(calls()).toBe(before + 1);
      vi.advanceTimersByTime(1);
      expect(calls()).toBe(before + 2);
    });

    it('should allow manual reconnection after CloseEvent', () => {
      const { subjects } = makeMultiSubscriptionWs();
      const job1 = new JobNotification(1, 'success');
      vi.spyOn(JobNotification, 'fromJson')
        .mockReturnValueOnce(job1);

      const values: JobNotification[] = [];
      const errorSpy = vi.fn();
      service.getJobNotifications().subscribe({
        next: v => values.push(v),
        error: errorSpy
      });

      // eslint-disable-next-line camelcase
      subjects[0].next({ type: 'job_status', job_id: 1, status: 3 });
      const closeEvent = new CloseEvent('close');
      subjects[0].error(closeEvent);

      expect(values).toStrictEqual([job1]);
      expect(errorSpy).toHaveBeenCalledWith(closeEvent);
    });
  });
});

describe('resubscribeThenAwaitOpen', () => {
  it('catches an open that fires while resubscribe() runs', () => {
    const opened$ = new Subject<void>();
    const emitted = vi.fn();

    resubscribeThenAwaitOpen(opened$, () => opened$.next()).subscribe(emitted);

    expect(emitted).toHaveBeenCalledTimes(1);
  });

  it('emits only once for several opens', () => {
    const opened$ = new Subject<void>();
    const emitted = vi.fn();

    resubscribeThenAwaitOpen(opened$, () => { /* no synchronous open */ }).subscribe(emitted);
    opened$.next();
    opened$.next();

    expect(emitted).toHaveBeenCalledTimes(1);
  });

  it('does not emit for an open after the caller unsubscribes', () => {
    const opened$ = new Subject<void>();
    const emitted = vi.fn();

    const subscription = resubscribeThenAwaitOpen(opened$, () => { /* no synchronous open */ })
      .subscribe(emitted);
    subscription.unsubscribe();
    opened$.next();

    expect(emitted).not.toHaveBeenCalled();
  });
});

describe('JobNotification', () => {
  beforeAll(() => {
    vi.restoreAllMocks();
  });

  it('should return undefined when fromJson is called with null', () => {
    expect(JobNotification.fromJson(null)).toBeUndefined();
  });

  it('should create a JobNotification from valid json', () => {
    // eslint-disable-next-line camelcase
    const result = JobNotification.fromJson({job_id: 42, status: 'success'});
    expect(result).toStrictEqual(new JobNotification(42, 'success'));
  });
});

describe('PipelineNotification', () => {
  beforeAll(() => {
    vi.restoreAllMocks();
  });

  it('should return undefined when fromJson is called with null', () => {
    expect(PipelineNotification.fromJson(null)).toBeUndefined();
  });

  it('should create a PipelineNotification from valid json', () => {
    // eslint-disable-next-line camelcase
    const result = PipelineNotification.fromJson({pipeline_id: 7, status: 'loaded'});
    expect(result).toStrictEqual(new PipelineNotification('7', 'loaded'));
  });

  it('should carry the failure reason for a failed status', () => {
    const result = PipelineNotification.fromJson(
      // eslint-disable-next-line camelcase
      {pipeline_id: 7, status: 'failed', error: 'Invalid configuration, reason: boom'});
    expect(result.status).toBe('failed');
    expect(result.error).toBe('Invalid configuration, reason: boom');
  });
});
