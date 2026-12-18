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
  let observedElements: Element[];
  let disconnectCount: number;

  beforeEach(() => {
    observedElements = [];
    disconnectCount = 0;
    vi.stubGlobal('ResizeObserver', class {
      public constructor(callback: ResizeObserverCallback) {
        resizeCallback = callback;
      }
      public observe(element: Element): void {
        observedElements.push(element);
      }
      public unobserve(): void {}
      public disconnect(): void {
        disconnectCount += 1;
      }
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('should observe only the column, not the target', () => {
    const fixture = TestBed.createComponent(HostComponent);
    fixture.detectChanges();
    const element = fixture.nativeElement as HTMLElement;
    const column = element.querySelector<HTMLElement>('#column');

    expect(observedElements).toStrictEqual([column]);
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
