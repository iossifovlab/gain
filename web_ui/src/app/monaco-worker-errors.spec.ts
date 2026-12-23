import { ignoreErrorsOfTerminatedWorkers } from './monaco-worker-errors';

class FakeWorker extends EventTarget {
  public terminated = false;

  public terminate(): void {
    this.terminated = true;
  }
}

/** Sets the `MonacoEnvironment` of the window, and removes it after the test. */
function setMonacoEnvironment(environment: unknown): void {
  vi.stubGlobal('MonacoEnvironment', environment);
  onTestFinished(() => {
    vi.unstubAllGlobals();
  });
}

function getWorker(moduleId = 'workerMain.js', label = 'editorWorkerService'): Worker {
  return window.MonacoEnvironment.getWorker(moduleId, label) as Worker;
}

function dispatchError(worker: Worker): Event {
  const event = new Event('error', { cancelable: true });
  worker.dispatchEvent(event);
  return event;
}

describe('ignoreErrorsOfTerminatedWorkers', () => {
  it('cancels an error event of a terminated worker', () => {
    setMonacoEnvironment({ getWorker: () => new FakeWorker() });
    ignoreErrorsOfTerminatedWorkers();
    const worker = getWorker();
    worker.terminate();

    const event = dispatchError(worker);

    expect(event.defaultPrevented).toBe(true);
  });

  it('does not cancel an error event of a worker that still runs', () => {
    setMonacoEnvironment({ getWorker: () => new FakeWorker() });
    ignoreErrorsOfTerminatedWorkers();
    const worker = getWorker();

    const event = dispatchError(worker);

    expect(event.defaultPrevented).toBe(false);
  });

  it('does not cancel an error event of a second worker after the first one terminates', () => {
    setMonacoEnvironment({ getWorker: () => new FakeWorker() });
    ignoreErrorsOfTerminatedWorkers();
    const terminatedWorker = getWorker();
    const runningWorker = getWorker();
    terminatedWorker.terminate();

    const event = dispatchError(runningWorker);

    expect(event.defaultPrevented).toBe(false);
  });

  it('returns the worker that the original getWorker creates for the same arguments', () => {
    const original = vi.fn(() => new FakeWorker());
    setMonacoEnvironment({ getWorker: original });
    ignoreErrorsOfTerminatedWorkers();

    const worker = getWorker('module.js', 'yaml');

    expect(original.mock.calls).toStrictEqual([['module.js', 'yaml']]);
    expect(worker).toBe(original.mock.results[0].value);
  });

  it('still terminates the worker', () => {
    const fakeWorker = new FakeWorker();
    setMonacoEnvironment({ getWorker: () => fakeWorker });
    ignoreErrorsOfTerminatedWorkers();

    getWorker().terminate();

    expect(fakeWorker.terminated).toBe(true);
  });

  it.each([
    ['MonacoEnvironment', undefined],
    ['getWorker', {}],
  ])('does nothing when %s is missing', (_missing, environment) => {
    setMonacoEnvironment(environment);

    expect(() => {
      ignoreErrorsOfTerminatedWorkers();
    }).not.toThrow();

    expect(window.MonacoEnvironment?.getWorker).toBeUndefined();
  });
});
