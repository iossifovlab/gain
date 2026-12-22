import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { PipelineInfo } from '../annotation-pipeline';
import { Pipeline } from '../job-creation/pipelines';
import { AnnotationPipelineStateService } from './annotation-pipeline-state.service';

describe('AnnotationPipelineStateService', () => {
  let service: AnnotationPipelineStateService;

  beforeEach(() => {
    service = TestBed.inject(AnnotationPipelineStateService);
  });

  it('should reset the session state and keep the layout', () => {
    const info = new PipelineInfo(20, 4, ['hg19_annotatable'], ['gene_list']);
    service.pipelines.set([new Pipeline('id1', 'name1', 'content1', 'user', 'loaded')]);
    service.selectedPipelineId.set('id1');
    service.currentPipelineText.set('edited content');
    service.currentTemporaryPipelineId.set('old-session');
    service.currentTemporaryPipelineStatus.set('loaded');
    service.pipelineInfo.set(info);
    service.isConfigValid.set(true);
    service.loadedWhileLoggedIn.set(true);
    service.setPendingPipelineInfoRequest('id1', of(info));
    service.editorWidth.set(55);
    service.hideComponents.set(true);

    service.resetSessionState();

    expect(service.pipelines()).toStrictEqual([]);
    expect(service.selectedPipelineId()).toBe('');
    expect(service.currentPipelineText()).toBe('');
    expect(service.currentTemporaryPipelineId()).toBe('');
    expect(service.currentTemporaryPipelineStatus()).toBeNull();
    expect(service.pipelineInfo()).toBeNull();
    expect(service.isConfigValid()).toBe(false);
    expect(service.loadedWhileLoggedIn()).toBe(false);
    expect(service.getPendingPipelineInfoRequest('id1')).toBeUndefined();
    expect(service.editorWidth()).toBe(55);
    expect(service.hideComponents()).toBe(true);
  });
});
