// Jenkins Job DSL definition for the gain-vep-annotator integration
// pipeline. Consumed by a seed job on the Jenkins controller; the
// script path below loads this repo's `vep_annotator/Jenkinsfile.
// integration` and runs it against master.
//
// The job is kicked off downstream from `iossifovlab/gain/master`'s
// `Trigger VEP integration` stage whenever `vep_annotator/**` changes,
// and is safe to trigger manually. gain-nightly runs it each night,
// from its `Run gain-vep-integration` stage, with UPSTREAM_BUILD
// pinned to the master rebuild of the nightly (gain#2412).
//
// No timer trigger here (gain#2649): a timer run would duplicate the
// nightly run, and with no UPSTREAM_BUILD it copies the wheel from
// the last successful master build, which can be a docs-only build
// that archives no vep wheel. gain-spliceai-integration has no timer
// trigger for the same reason.

// Declared at the Jenkins root (not under `iossifovlab/`): that path
// is a GitHub Organization Folder and rejects Job-DSL-managed
// children. Sibling of the `gain-seed` seed job.
pipelineJob('gain-vep-integration') {
    description(
        'Integration tests for gain-vep-annotator against a real VEP ' +
        'stack. Triggered downstream of iossifovlab/gain/master when ' +
        'vep_annotator/** changes; runs nightly; safe to trigger ' +
        'manually as well.')

    logRotator {
        numToKeep(20)
    }

    parameters {
        stringParam(
            'COMMIT_SHA',
            '',
            'Commit of master to test. Empty = the master tip. Pass the ' +
            'commit of UPSTREAM_BUILD, so that the recipe and the wheel ' +
            'come from one commit.',
        )
        stringParam(
            'UPSTREAM_PROJECT',
            '',
            'Root gain build job whose archived vep wheel and gain-core .conda ' +
            'the Conda package stage uses. Empty = iossifovlab/gain/master.',
        )
        stringParam(
            'UPSTREAM_BUILD',
            '',
            'Build number of UPSTREAM_PROJECT. Empty = its last successful ' +
            'build.',
        )
        booleanParam(
            'PUBLISH_DEV_CHANNEL',
            false,
            'Publish the .conda files of the Conda package stage to the dev ' +
            'conda channel. Takes effect only when UPSTREAM_PROJECT is ' +
            'iossifovlab/gain/master.',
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
            scriptPath('vep_annotator/Jenkinsfile.integration')
            lightweight()
        }
    }
}
