// The type import declares the global `MonacoEnvironment`.
import type {} from 'monaco-editor';

/**
 * Cancels each `error` event of a worker that Monaco already terminated.
 *
 * Monaco terminates a worker when the last editor closes. If the script of the
 * worker still loads, Chromium cancels the load and raises an `error` event,
 * which the global error listener of Angular would report (gain#2772). The
 * message is the same as for a script that is missing, so the terminated
 * worker identifies the event, not the message.
 *
 * Run it after Monaco loads and before the first editor exists. It must not
 * throw, because an exception stops the editor.
 */
export function ignoreErrorsOfTerminatedWorkers(): void {
  const environment = window.MonacoEnvironment;
  if (!environment?.getWorker) {
    return;
  }
  // The type also allows a Promise, but the Monaco bundle returns a Worker.
  const createWorker = environment.getWorker.bind(environment) as (moduleId: string, label: string) => Worker;
  environment.getWorker = (moduleId: string, label: string): Worker => {
    const worker = createWorker(moduleId, label);
    const terminate = worker.terminate.bind(worker);
    worker.terminate = (): void => {
      worker.addEventListener('error', cancelEvent);
      terminate();
    };
    return worker;
  };
}

function cancelEvent(event: Event): void {
  event.preventDefault();
}
