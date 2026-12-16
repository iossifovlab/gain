/**
 * The build state that `pipeline_status` reports for a pipeline.
 *
 * The endpoint does not wait for the build of the pipeline: it answers
 * `loading` while the build runs, and `loaded` with the counts after it.
 */
export type PipelineInfoStatus = 'loading' | 'loaded';

/**
 * The delay before the editor asks `pipeline_status` again after a `loading`
 * answer. The endpoint does not wait for the build of the pipeline
 * (iossifovlab/gain#2654), so the editor polls. Each poll doubles the delay,
 * up to `PIPELINE_INFO_POLL_MAX_DELAY_MS`.
 */
export const PIPELINE_INFO_POLL_FIRST_DELAY_MS = 1000;
export const PIPELINE_INFO_POLL_MAX_DELAY_MS = 8000;

export class PipelineInfo {
  public constructor(
    public attributesCount: number,
    public annotatorsCount: number,
    public annotatables: string[],
    public geneLists: string[],
    public status: PipelineInfoStatus = 'loaded',
  ) {}

  public static fromJson(json: object): PipelineInfo {
    if (!json) {
      return undefined;
    }

    return new PipelineInfo(
      json['attributes_count'] as number,
      json['annotators_count'] as number,
      json['annotatables'] as string[],
      json['gene_lists'] as string[],
      PipelineInfo.statusOf(json),
    );
  }

  // A backend from before iossifovlab/gain#2654 sends the counts and no
  // `status` key: the counts mean that the pipeline is loaded.
  private static statusOf(json: object): PipelineInfoStatus {
    if (json['status'] === 'loaded') {
      return 'loaded';
    }
    if (json['status'] === undefined && json['attributes_count'] !== undefined) {
      return 'loaded';
    }
    return 'loading';
  }
}
