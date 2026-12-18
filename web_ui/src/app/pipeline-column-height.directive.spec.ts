import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { PIPELINE_COLUMN_HEIGHT_PROPERTY, PipelineColumnHeightDirective } from './pipeline-column-height.directive';

@Component({
  imports: [PipelineColumnHeightDirective],
  template: `
    <div id="target" #target>
      <div id="column" [appPipelineColumnHeight]="target"></div>
    </div>`,
})
class HostComponent {}

describe('PipelineColumnHeightDirective', () => {
  let resizeCallback: ResizeObserverCallback;
  let disconnectCount: number;

  beforeEach(() => {
    disconnectCount = 0;
    // eslint-disable-next-line @typescript-eslint/no-unsafe-member-access, @typescript-eslint/no-explicit-any
    (global as any).ResizeObserver = class {
      public constructor(callback: ResizeObserverCallback) {
        resizeCallback = callback;
      }
      public observe(): void {}
      public unobserve(): void {}
      public disconnect(): void {
        disconnectCount += 1;
      }
    };
  });

  it('should write the height of the column to the target on a resize', () => {
    const fixture = TestBed.createComponent(HostComponent);
    fixture.detectChanges();
    const element = fixture.nativeElement as HTMLElement;
    const column = element.querySelector<HTMLElement>('#column');
    const target = element.querySelector<HTMLElement>('#target');
    vi.spyOn(column, 'getBoundingClientRect').mockReturnValue({ height: 864 } as DOMRect);

    resizeCallback([], null);

    expect(target.style.getPropertyValue(PIPELINE_COLUMN_HEIGHT_PROPERTY)).toBe('864px');
  });

  it('should stop to observe the column when the host is destroyed', () => {
    const fixture = TestBed.createComponent(HostComponent);
    fixture.detectChanges();

    fixture.destroy();

    expect(disconnectCount).toBe(1);
  });
});
