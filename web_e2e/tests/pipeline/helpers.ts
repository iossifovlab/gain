import { expect, Page, Response } from '@playwright/test';
import { PipelineEditor } from '../../pages/pipeline-editor.page';
import * as utils from '../../utils';

/**
 * Match a `pipeline_status` response that reports a loaded pipeline.
 *
 * The endpoint answers at once while the build runs, with the body
 * `{"status": "loading"}` (gain#2654). Only a body with `"status": "loaded"`
 * means that the status bar has its counts.
 */
export async function isLoadedPipelineStatus(resp: Response): Promise<boolean> {
  if (!resp.url().includes('api/editor/pipeline_status') || resp.status() !== 200) {
    return false;
  }
  try {
    const body = await resp.json() as { status?: unknown };
    return body.status === 'loaded';
  } catch {
    return false;
  }
}

export async function customDefaultPipeline(page: Page): Promise<void> {
  const editor = new PipelineEditor(page);
  await editor.newPipeline();
  await expect(editor.pipelineInput).toBeEmpty();
  await expect(editor.monacoEditor.nth(0)).toBeEmpty();

  const saveResponse = page.waitForResponse(
    resp => resp.url().includes('api/pipelines/user'), {timeout: 30000}
  );

  await utils.typeInPipelineEditor(
    page,
    'preamble:\n' +
    '   input_reference_genome: hg38/genomes/GRCh38-hg38\n' +
    'annotators:\n' +
    '- allele_score:\n' +
    '    resource_id: hg38/scores/CADD_v1.7\n'
  );

  await saveResponse;

  await PipelineEditor.waitForLoaded(page);
}
