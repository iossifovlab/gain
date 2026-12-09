// Jenkins Job DSL definition for the gain-release pipeline.
// Consumed by the seed job on the Jenkins controller; the script
// path below loads this repo's `Jenkinsfile.release` and runs it
// against the tag passed as the TAG_NAME parameter.
//
// The operator starts the job by hand from the Jenkins UI, with
// TAG_NAME set to a CalVer tag (^\d{4}\.\d+\.\d+$), after the
// release notes of the tag are on master. A rerun with the same
// tag retries a release after a transient publish failure. The
// organization folder builds no tags, so the `Dispatch release`
// stage of the root Jenkinsfile does not start the job.
//
// See docs/2026-04-27-phase-10-release-pipeline.md "Addendum:
// extraction" for the rationale behind extracting Release out of
// the root Jenkinsfile.

// Declared at the Jenkins root (not under `iossifovlab/`): that
// path is a GitHub Organization Folder and rejects Job-DSL-managed
// children. Sibling of `gain-seed`, `gain-web-e2e`, and
// `gain-vep-integration`.
pipelineJob('gain-release') {
    description(
        'Tag-driven release pipeline for the gain monorepo. ' +
        'Builds wheels, sdists, conda packages, and digest-pinned ' +
        'production Docker images for a CalVer tag, then publishes ' +
        'to wheels.seqpipe.org, anaconda.org/iossifovlab, and ' +
        'registry.seqpipe.org. The operator starts it by hand ' +
        'with TAG_NAME set to the tag to release, after the ' +
        'release notes of the tag are on master.')

    logRotator {
        numToKeep(40)
    }

    parameters {
        stringParam(
            'TAG_NAME',
            '',
            'CalVer tag to release (e.g. 2026.4.27). Must match ' +
            '^\\d{4}\\.\\d+\\.\\d+$. Pre-release suffixes are ' +
            'deferred to V2.',
        )
        stringParam(
            'UPSTREAM_PROJECT',
            'iossifovlab/gain/master',
            'Multibranch path used to locate the master CI build ' +
            'whose GIT_COMMIT matches the tagged commit. Override ' +
            'only if the multibranch folder layout has changed.',
        )
        // Both booleans default to the gating, publishing release:
        // the dispatcher in the root Jenkinsfile passes only
        // TAG_NAME. Descriptions mirror Jenkinsfile.release.
        booleanParam(
            'SKIP_CONDA_GATE',
            false,
            'Release even though the gain-conda-integration run for ' +
            'the tagged commit is red or missing. For a known ' +
            'ecosystem-drift red only: the gate still reports what ' +
            'it found, the skip is logged in the console and ' +
            'announced in the Zulip release notification.',
        )
        booleanParam(
            'DRY_RUN',
            false,
            'Run every pre-flight (tag checkout, release notes, ' +
            'master CI gate, conda integration gate, tag freshness, ' +
            'credentials), then skip the build and publish stages: ' +
            'nothing is built past the conda-builder image and ' +
            'nothing is published. The dry run renders the release ' +
            'notes as GitHub Markdown and archives them as ' +
            'release-notes.md. An already-published tag is ' +
            'reported, not rejected.',
        )
    }

    definition {
        cpsScm {
            scm {
                git {
                    remote {
                        url('https://github.com/iossifovlab/gain.git')
                    }
                    branch('master')
                }
            }
            // Jenkinsfile.release is loaded from master tip so
            // pipeline fixes (typos, credential renames, etc.) can
            // ship without retagging. The pipeline itself does an
            // explicit `checkout refs/tags/${TAG_NAME}` for the
            // workspace so hatch-vcs / Dockerfiles / recipes match
            // the tagged commit.
            scriptPath('Jenkinsfile.release')
            lightweight()
        }
    }
}
