import { Directive, ElementRef, OnDestroy, OnInit, inject, input } from '@angular/core';

/** The CSS custom property that holds the height of the pipeline column. */
export const PIPELINE_COLUMN_HEIGHT_PROPERTY = '--pipeline-column-height';

/**
 * Writes the height of the host element, the pipeline column of a wrapper
 * page, to `--pipeline-column-height` on the target element. The History
 * panel reads the property in its `max-height`, so the panel is never taller
 * than the pipeline column, also when the content column is taller.
 */
@Directive({
  selector: '[appPipelineColumnHeight]',
})
export class PipelineColumnHeightDirective implements OnInit, OnDestroy {
  public readonly appPipelineColumnHeight = input.required<HTMLElement>();
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private observer: ResizeObserver = null;

  public ngOnInit(): void {
    this.observer = new ResizeObserver(() => this.writeHeight());
    this.observer.observe(this.host.nativeElement);
  }

  public ngOnDestroy(): void {
    this.observer?.disconnect();
  }

  private writeHeight(): void {
    const height = this.host.nativeElement.getBoundingClientRect().height;
    this.appPipelineColumnHeight().style.setProperty(PIPELINE_COLUMN_HEIGHT_PROPERTY, `${height}px`);
  }
}
