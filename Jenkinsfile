// Jenkins pipeline for the GAIn monorepo.
//
// Runs per-sub-project CI in parallel. Each project:
//   1. Builds its Dockerfile image from the repo root build context.
//   2. Inside the container, runs ruff, mypy, pylint, and pytest with JUnit
//      output, plus Cobertura coverage for pytest.
//   3. Publishes JUnit + coverage reports to Jenkins.
//
// Lint / type-check tools (ruff, mypy, pylint) only report via their JUnit
// XML and don't gate the build. Pytest, however, propagates its exit code
// out of the container so test failures fail the build (the post.always
// hook still publishes the JUnit + coverage reports either way, and
// publishReports() gates a second time on the published failure count).
// The web_ui stage follows the same pattern with Vitest as the gating tool,
// and info_pages_e2e with Playwright.

def runProject(Map args) {
    String name           = args.name                          // dir name, e.g. "demo_annotator"
    String pkg            = args.pkg                           // importable Python package, e.g. "demo_annotator"
    String tests          = args.tests                         // pytest target relative to project dir
    String mypyTarget     = args.mypyTarget ?: pkg
    String mypyExtra      = args.mypyExtra ?: ''               // e.g. "--config-file /workspace/mypy.ini"
    String pytestArgs     = args.pytestArgs ?: ''              // e.g. "-n auto"
    String dockerRunExtra = args.dockerRunExtra ?: ''          // extra flags for `docker run` (network, -v, -e, ...)
    String lintExtra      = args.lintExtra ?: ''               // paths outside the project dir that ruff/mypy/pylint also cover, e.g. "/workspace/scripts"
    String distName       = name.replace('_', '-')
    String distPkg        = args.distPkg ?: "gain-${distName}" // PyPI-style name, e.g. "gain-demo-annotator"
    // The core stage builds core/Dockerfile.conda, the image of
    // conda-lock.yml (#2391). Every other caller builds the uv image of
    // ${name}/Dockerfile, which takes the PYTHON_IMAGE build arg.
    String dockerfile     = args.dockerfile ?: "${name}/Dockerfile"
    String imageName      = args.imageName ?: "gain-${distName}-ci"
    String imageTag       = "${imageName}:${env.CI_TAG}"
    String buildArgs      = args.dockerfile ? '' :
        "--build-arg PYTHON_IMAGE=${env.PYTHON_IMAGE}"
    // Shell lines that run in the container before the linters. A
    // non-zero exit there fails the stage before any test runs. Keep
    // them free of apostrophes, as the comment on crapStep says.
    String preRun         = args.preRun ?: ''
    // gain-web-api is BSD-3-Clause and ships no repository LICENSE (#1961).
    boolean shipsLicense  = distPkg != 'gain-web-api'
    // CRAP table of ${pkg} from crapper (#2061) and the CRAP gate on
    // the changed files (#2123). Off by default: only the core image
    // carries crapper. The LCOV report comes from the same pytest run as
    // the Cobertura one, at the path that crapper reads under its project
    // root.
    boolean crap          = args.crap ?: false
    String crapRoot       = "/workspace/${name}"
    String lcovReport     = crap ?
        "--cov-report=lcov:${crapRoot}/target/coverage/python/lcov.info" : ''
    // Keep this text free of apostrophes: it lands inside the
    // single-quoted sh -c string below (#1403). The Python files of the
    // package are named one by one, because crapper has no exclude
    // option and a walk of the package reaches the vendored sqlite-wasm
    // JavaScript. The list leaves out _version.py, which coverage omits
    // too, so it would show as a row at 0%. The exit code of this
    // whole-package call does not reach pytest_exit. The echo also prints
    // the line count of crap.txt. The count includes the header lines of
    // crapper, so it is not the number of function rows: zero lines
    // means no report.
    // scripts/crap_report_html.py renders crap.txt as crap.html, which
    // the top-level post block publishes as the CRAP report page. The
    // page also ranks the functions by CRAP times the churn of their
    // file, from the git log that the Prepare workspace stage writes
    // (#2250). The source root maps each namespace to its file.
    // scripts/crap_gate.sh then runs crapper with --threshold 10 on the
    // changed files that the Prepare workspace stage lists (#2123). A
    // function above 10.0 in a changed file sets pytest_exit=1 and the
    // build becomes FAILURE. The gate passes when the list is missing or
    // when crapper has a tool fault. The gate call rewrites the
    // .metrics/crap.edn of the whole-package call, and no other step
    // reads that file.
    // core/tests/small/test_crap_gate.py tests the script and this text.
    String crapStep       = !crap ? '' : """
                crap_start=\$(date +%s)
                crapper --use-existing-coverage --root ${crapRoot} \\
                    \$(find ${pkg} -name "*.py" ! -name _version.py | sort) \\
                    > /reports/crap.txt
                crap_exit=\$?
                crap_lines=\$(wc -l < /reports/crap.txt)
                echo "crapper: exit \$crap_exit, took \$((\$(date +%s) - crap_start)) s, \$crap_lines lines in crap.txt"
                python /workspace/scripts/crap_report_html.py \\
                    /reports/crap.txt /reports/crap.html \\
                    /reports/crap_churn_log.txt ${crapRoot}
                bash /workspace/scripts/crap_gate.sh \\
                    /reports/crap_changed_files.txt ${crapRoot} || pytest_exit=1
"""

    sh label: "Build ${name} image", script: """
        docker build -f ${dockerfile} ${buildArgs} \\
            -t ${imageTag} .
    """

    // Mount .git read-only so hatch-vcs can derive the version during
    // `uv build`. .git is excluded from the Docker build context via
    // .dockerignore, which keeps the test image small and cacheable;
    // it's only needed at distribution-build time.
    //
    // --name/--label are what let post.cleanup reap this container.
    // Aborting the build (timeout, or a user cancel) sends SIGTERM to
    // this `sh` step, which kills the docker *client* — dockerd keeps
    // the container running, and `--rm` only fires on an exit that
    // never comes. Unnamed, it survives under a random moniker that
    // nothing can target: four such orphans from four timed-out builds
    // were still running 90 minutes later, holding ~2900% CPU of the
    // agent's 32 cores between them and starving every subsequent
    // build into the same timeout. The label is the handle cleanup
    // sweeps by; the name is so `docker ps` says which build it
    // belongs to while that is happening.
    sh label: "Run ${name} CI", script: """
        mkdir -p reports/${name} dist/${name}
        docker run --rm \\
            --name gain-${distName}-ci-${env.CI_TAG} \\
            --label ci-tag=${env.CI_TAG} \\
            -v \$PWD/reports/${name}:/reports \\
            -v \$PWD/dist/${name}:/dist \\
            -v \$PWD/.git:/workspace/.git:ro \\
            ${dockerRunExtra} \\
            ${imageTag} \\
            sh -c '
                set +e
${preRun}                # The scripts/ dir of a project is a sibling of its
                # package, so the package-name targets mypy and pylint
                # get below would skip it while the `.` ruff gets does
                # cover it (#1327). Add it explicitly whenever it
                # exists; both tools take a bare directory next to a
                # package name. Keep these comments apostrophe-free:
                # this whole block is one single-quoted sh -c string,
                # and an apostrophe ends it there. Everything after
                # then runs in the OUTER Jenkins shell — which is how
                # the exit at the bottom was a no-op from the day it
                # was added until #1403: the container always exited 0,
                # and failing tests were caught by nothing at all until
                # the publishReports gate arrived, then by that alone.
                scripts_dir=
                if [ -d scripts ]; then
                    scripts_dir=scripts
                fi
                ruff check --output-format=junit --output-file=/reports/ruff.xml \\
                    . ${lintExtra}
                mypy ${mypyExtra} ${mypyTarget} \$scripts_dir ${lintExtra} \\
                    --junit-xml=/reports/mypy.xml
                # Prefer a per-project pylintrc when one exists (e.g. web_api
                # ships its own to load pylint_django). Falls back to the
                # repo-root pylintrc otherwise.
                pylint_rcfile=/workspace/${name}/pylintrc
                if [ ! -f "\$pylint_rcfile" ]; then
                    pylint_rcfile=/workspace/pylintrc
                fi
                pylint --rcfile="\$pylint_rcfile" \\
                       --load-plugins=pylint_junit \\
                       --output-format=pylint_junit.JUnitReporter \\
                       --exit-zero ${pkg} \$scripts_dir ${lintExtra} \\
                       > /reports/pylint.xml
                pytest ${pytestArgs} \\
                    --junitxml=/reports/pytest.xml \\
                    --cov=${pkg} --cov-branch \\
                    --cov-report=xml:/reports/coverage.xml ${lcovReport} \\
                    ${tests}
                pytest_exit=\$?
                # Rewrite container-absolute <source>/workspace/...</source> to a
                # path relative to the Jenkins workspace so recordCoverage can
                # resolve source files.
                sed -i "s#<source>/workspace/\\([^<]*\\)</source>#<source>\\1</source>#g" \\
                    /reports/coverage.xml 2>/dev/null || true
${crapStep}                # Build wheel + sdist for this project. hatch-vcs reads the
                # mounted .git to produce a proper PEP 440 version.
                uv build --package ${distPkg} --out-dir /dist
                # The sdist must hold LICENSE as a regular file and the
                # wheel must hold it under dist-info/licenses (#1961).
                # A missing LICENSE fails the build.
                if [ "${shipsLicense}" = "true" ]; then
                    tar tvzf /dist/*.tar.gz | grep -qE "^-.* [^/]+/LICENSE\$" \\
                        && python -m zipfile -l /dist/*.whl \\
                            | grep -q "[.]dist-info/licenses/LICENSE " \\
                        || { echo "LICENSE is missing from the sdist or the wheel"; pytest_exit=1; }
                fi
                chmod -R a+rw /reports /dist
                # Propagate the pytest exit code so test failures fail the
                # build (FAILURE) instead of just being logged via JUnit
                # (UNSTABLE). The post.always publishReports hook still
                # uploads the XML reports either way. Lint / type-check
                # failures from the steps above do not gate here — they
                # surface via their JUnit XMLs only.
                exit \$pytest_exit
            '
    """
}

def publishReports(String name) {
    // Test failures must FAIL the build; lint/type findings only mark it
    // UNSTABLE.
    //
    // The `exit $pytest_exit` / `exit $vitest_exit` at the end of each
    // container script is the primary gate: a failing run makes `docker run`
    // exit non-zero, which fails the `sh` step. (Until #1403 an apostrophe in
    // the script's own comments cut the sh -c string short and left that exit
    // to the outer shell, where it was a no-op; before this gate existed,
    // builds therefore only ever went UNSTABLE and kept going — e.g. still
    // pushing images.) This is the second, complementary gate: it reports
    // the failure count, and it still runs from post.always after the step
    // has failed. Publish the test report with skipMarkingBuildUnstable (junit
    // doesn't touch the result), capture its failure count, and error() ->
    // FAILURE if anything failed. Publish the lint/type reports separately
    // with the default marking so ruff/mypy/pylint findings still surface as
    // UNSTABLE (non-gating). Note allowEmptyResults: a runner that died
    // without writing its XML counts as zero failures here — only the
    // in-container exit catches that.
    def testResults = junit(
        allowEmptyResults: true,
        skipMarkingBuildUnstable: true,
        // junit-report.xml is Playwright's (info_pages_e2e); the other
        // two are pytest's and Vitest's (web_ui keeps the file name
        // jest.xml from its former runner). Each project writes exactly one of
        // the three, and allowEmptyResults covers the other two.
        testResults: "reports/${name}/pytest.xml," +
                     "reports/${name}/jest.xml," +
                     "reports/${name}/junit-report.xml",
    )
    junit allowEmptyResults: true,
          testResults: "reports/${name}/ruff.xml," +
                       "reports/${name}/mypy.xml," +
                       "reports/${name}/pylint.xml"
    // Coverage is NOT recorded here. It's all recorded in the top-level
    // post.always instead, so we control the ORDER in which the actions
    // register: the multibranch "Coverage" column (Coverage plugin's
    // CoverageMetricColumn) shows the *first-registered*
    // CoverageBuildAction and has no id selector, so the combined report
    // must register first to own the column. Recording per-project here
    // (in parallel post blocks) would register them in stage-completion
    // order — the fastest stage (web_ui) first — and the column would
    // show that instead of the combined number.
    if (testResults != null && testResults.failCount > 0) {
        error("${name}: ${testResults.failCount} test(s) failed")
    }
}

// Branch-derived component of this build's Docker / Compose namespace.
//
// BUILD_NUMBER is unique within a *job*, not across the Docker daemon
// that every job on an agent shares. This is a multibranch pipeline, so
// every branch job and every PR job (PR-<n>-head, PR-<n>-merge) carries
// its own counter starting at 1 — scoping by build number alone means
// two branches building concurrently share every image tag and compose
// project name, and tear each other's down (#478).
//
// The token has to satisfy the intersection of two rule sets:
//   - Docker: repository names are lowercase; tags allow [A-Za-z0-9_.-],
//     must not lead with '.' or '-', and cap at 128 characters.
//   - Compose: project names must match [a-z0-9][a-z0-9_-]* — note this
//     EXCLUDES '.', which a Docker tag would happily accept, and
//     requires an alphanumeric first character.
// Folding to [a-z0-9_-] with an alphanumeric lead satisfies both, so a
// single token can name images and compose projects alike. Truncation
// keeps the longest realistic branch name well inside the tag limit.
@NonCPS
String ciScope(String branch) {
    String raw = branch ?: 'nobranch'
    String scope = raw.toLowerCase()
    scope = scope.replaceAll('[^a-z0-9_-]+', '-')  // '/' and '.' both fold
    scope = scope.replaceAll('^[_-]+', '')         // compose: alphanumeric lead
    if (scope.length() > 32) {
        scope = scope.substring(0, 32)
    }
    scope = scope.replaceAll('[_-]+$', '')         // no trailing separator
    // Folding and truncation are both lossy: `fix/460-x` and `fix-460-x`
    // collapse to one string, and two branches sharing a 32-character
    // prefix truncate to one — and our branch names run long enough for
    // that to be reachable (`fix/461-top-level-repo-id-synthesis` is 35).
    // A silent collision here would reproduce the exact failure this
    // scoping exists to prevent, so pin the token to the *raw* name with
    // a hash suffix. String.hashCode() is specified by the Java language
    // spec, so it is stable across JVMs and controller restarts.
    //
    // Rendered with an operator and an instance toString() rather than
    // Integer.toHexString()/Math.abs()/String.format(): the Groovy
    // sandbox rejects *static* calls until an administrator approves the
    // signature, and @NonCPS does not exempt a method from script
    // security. Masking off the sign bit keeps the token free of a
    // leading '-', which Compose project names forbid.
    String suffix = (raw.hashCode() & 0x7fffffff).toString()
    return scope ? "${scope}-${suffix}" : "h${suffix}"
}

// Whether the branch this build is testing still exists on the remote.
//
// The two branch-scoped downstream jobs (gain-web-e2e,
// gain-core-integration) are triggered from this pipeline's last stages
// with `wait: false`, i.e. 9-25 minutes after the build began, and they
// resolve BRANCH_NAME / COMMIT_SHA at their own start time. A branch
// merged-and-deleted in the meantime therefore hands them a ref that no
// longer exists. gain-web-e2e loads its pipeline *definition* from
// ${BRANCH_NAME} — deliberately, so that a Jenkinsfile.e2e change is
// testable on the branch introducing it (#272) — so a deleted branch
// kills it inside CpsScmFlowDefinition.create, before any stage exists:
// a ~1s FAILURE that ran nothing and cannot classify itself (#489).
//
// This guard does not close that race — the branch can still vanish
// between this check and the downstream job leaving the queue — but it
// covers the window that is already open when we trigger, which is the
// larger of the two: the merge usually lands while this build is still
// grinding through its long stages. Deliberately NOT applied to the
// spliceai / VEP triggers: those are gated on `branch 'master'`, and
// master is never the deleted branch.
//
// Fails OPEN. Only a positive "the remote does not have this ref"
// suppresses the trigger; a network or git failure is reported and then
// treated as present, so a broken lookup can never silently drop a
// legitimate downstream run.
//
// Not @NonCPS (unlike ciScope above): it calls the `sh` step, and a
// @NonCPS method may not invoke pipeline steps.
boolean branchStillOnRemote() {
    if (!env.BRANCH_NAME) {
        return true
    }
    // Single-quoted, so Groovy interpolates nothing: BRANCH_NAME is
    // already in the build environment and the shell reads it directly.
    // No branch name is ever pasted into the script text, so branch
    // names containing shell metacharacters cannot break the lookup.
    // The repo is public, so ls-remote needs no credential.
    String verdict = sh(
        script: '''
            if out=$(git ls-remote --heads \
                     https://github.com/iossifovlab/gain.git \
                     "refs/heads/$BRANCH_NAME" 2>/dev/null); then
                if [ -n "$out" ]; then echo PRESENT; else echo GONE; fi
            else
                echo UNKNOWN
            fi
        ''',
        returnStdout: true,
    ).trim()
    if (verdict == 'UNKNOWN') {
        echo "Could not reach the remote to check whether " +
             "${env.BRANCH_NAME} still exists — triggering anyway."
    }
    return verdict != 'GONE'
}

// Zulip failure alert (seqpipe/infra#105). Builds that pass say nothing.
//
// `build-status` used to receive a "Started build" message *and* a result
// message for every build of every job — 827 messages in 48h, of which 10 were
// failures — which made it unreadable, so nobody read it. Only FAILURE and
// UNSTABLE alert now, and they tag the channel so the alert actually pushes.
//
// UNSTABLE is included deliberately: ruff/mypy/pylint gate to UNSTABLE rather
// than FAILURE, so a failure-only rule would let a lint regression sit silent
// until the 09:00 digest (seqpipe/infra#110).
//
// Verbatim copy of the block proven in #809 — do not re-derive it.
def zulipAlert(String status, String emoji) {
    String suffix = ''
    try {
        def results = currentBuild.rawBuild.getAction(
            hudson.tasks.test.AbstractTestResultAction)
        if (results != null) {
            // failCount == 0 on a red build means nothing got as far as
            // failing a test — a teardown / sidecar / agent problem rather
            // than a code break. Saying which is what decides "re-run" vs
            // "investigate" without opening Jenkins.
            suffix = results.failCount > 0
                ? " — ${results.failCount} test(s) failed"
                : ' — no failing tests (infra/teardown)'
        }
    } catch (ignored) {
        // getAction() needs a one-time In-process Script Approval
        // (seqpipe/infra#106). Until that lands the alert still fires, just
        // without the count: the reporting must never break the report.
        suffix = ''
    }
    return "@**channel** ${emoji} " +
        "[${env.JOB_NAME} ${currentBuild.displayName}](${env.BUILD_URL}) " +
        "${status}${suffix}"
}

pipeline {
    // builder = general build agents; deploy targets don't carry it.
    //
    // dory is excluded from this job (#1071): its dual-socket
    // 2x10-core Xeon has the weakest single-core performance in the
    // pool — a permanent hardware trait, not an expiring exception —
    // and this pipeline is the latency-critical path (gpf CI consumes
    // the wheel it publishes). dory's storage-side slowness
    // (seqpipe/infra#206: writethrough dm-cache, unbounded BuildKit
    // cache) was fixed and is NOT the reason; the residual gap is
    // per-core throughput. One more job excludes dory:
    // gain-spliceai-integration (spliceai_annotator/
    // Jenkinsfile.integration, gain#2630), because dory cannot finish its
    // four backend tiers in the 4-hour timeout. The other gain jobs
    // (nightly, python-matrix, release, core-integration, web_e2e)
    // deliberately stay on plain `builder` — nobody waits on them, and
    // dory should keep working.
    agent { label 'builder && !dory' }

    environment {
        // The one token every shared Docker image tag and compose
        // project name in this file is scoped by. Unique per (branch,
        // build): the branch component isolates concurrent branches,
        // the build number still distinguishes reruns of the same
        // branch. Anything here scoped by BUILD_NUMBER alone
        // reintroduces #478 — including, critically, the rmi loop in
        // post.cleanup, which is why this is pipeline-level env rather
        // than a Groovy local (post blocks need it too).
        CI_TAG = "${ciScope(env.BRANCH_NAME)}-${env.BUILD_NUMBER}"
        // The one place that names the interpreter of the CI images.
        // Each CI `docker build` passes it as --build-arg, and the
        // default of each CI Dockerfile ARG PYTHON_IMAGE equals it
        // (core/tests/test_python_image_pin.py). The production image
        // build uses it too, so dist/base-images.lock records it for
        // Jenkinsfile.release and the staging deploy (gain#2389).
        PYTHON_IMAGE = 'python:3.13-slim'
    }

    options {
        timeout(time: 1, unit: 'HOURS')
        // Bumped from 20 → 100 to give the tag-driven release
        // pipeline (Phase 10) enough headroom to look up the
        // master build matching a tagged commit even after
        // months of master activity. The release pipeline
        // copies dist/base-images.lock from that upstream build.
        buildDiscarder(logRotator(numToKeepStr: '100'))
    }

    stages {
        stage('Dispatch release') {
            // The organization folder builds no tags, so this
            // stage does not run. The operator starts the
            // gain-release pipelineJob (DSL at
            // jenkins-jobs/release.groovy) by hand, after the
            // release notes of the tag are on master.
            //
            // The stage stays. If a tag build ever runs it, the
            // dispatched gain-release run aborts at
            // `Pre-flight: release notes` when the notes are not
            // on master yet, and its `post { failure }` block
            // posts a FAILED line to Zulip: a safe, visible
            // failure.
            //
            // wait:false,propagate:false matches the Trigger
            // web_e2e / Trigger VEP integration patterns: the
            // tag build exits SUCCESS once gain-release is
            // queued; the release outcome lives in gain-release's
            // own build history + Zulip notifications.
            //
            // The CalVer regex here mirrors the one in
            // Jenkinsfile.release for defense in depth (the
            // release pipeline re-validates TAG_NAME on entry).
            when {
                buildingTag()
                expression {
                    env.TAG_NAME ==~ /^\d{4}\.\d+\.\d+$/
                }
            }
            steps {
                build(
                    job: '/gain-release',
                    parameters: [
                        string(
                            name: 'TAG_NAME',
                            value: env.TAG_NAME,
                        ),
                    ],
                    wait: false,
                    propagate: false,
                )
            }
        }

        stage('CI') {
            // All per-branch CI work runs under this wrapper so a
            // single `not { buildingTag() }` guard replaces the
            // five guards we used to scatter across child stages.
            // On a tag build, only `Dispatch release` above runs.
            when { not { buildingTag() } }
            stages {
                stage('Start') {
                    steps {
                        // Grant any job permission to copy artefacts
                        // from this per-branch job. Without this,
                        // downstream `copyArtifacts(projectName:
                        // 'iossifovlab/gain/<branch>')` calls fail with
                        // "Unable to find project for artifact copy"
                        // (Jenkins's permission-denied disguise) — even
                        // when the consumer is named explicitly, if the
                        // consumer build's effective user lacks
                        // Item.Read on the iossifovlab folder the
                        // permission check fails before the name list
                        // is consulted. '*' sidesteps that by skipping
                        // the consumer-name match entirely. Idempotent
                        // — applied on every build. BranchJobProperty
                        // (set by the multibranch scan) is preserved.
                        script {
                            properties([
                                copyArtifactPermission('*'),
                            ])
                        }
                    }
                }
        
                stage('Prepare workspace') {
                    steps {
                        sh 'rm -rf reports dist conda && mkdir -p reports dist conda'
                        // The multibranch scan's implicit checkout does not
                        // recurse submodules, and gain acquired its first one
                        // with gain#991: test_fixtures/mini-GRR, the
                        // repository the onboarding docs hand to new users,
                        // which the info-page suite builds and validates.
                        // Without this the suite fails collection with
                        // instructions to run exactly this command.
                        //
                        // The .gitmodules URL is HTTPS on purpose — build
                        // agents carry no GitHub key, so an SSH URL fails
                        // here with `publickey`. Idempotent, and it must run
                        // before any `docker build ... .`, since the
                        // submodule reaches the CI images through the build
                        // context rather than through a clone of its own.
                        sh 'git submodule update --init test_fixtures/mini-GRR'
                        // The CRAP gate of the core stage scores the .py
                        // files of the gain package that this branch
                        // changes against master (#2123). A branch build
                        // fetches only its own branch, so the step fetches
                        // master here. Git on the agent reads its own .git,
                        // and the repo is public, so the fetch needs no
                        // credential. On master the diff is empty. A failed
                        // fetch or merge base leaves no list, and the gate
                        // then skips: a network fault never fails the build.
                        // core/tests/small/test_crap_gate.py reads this step.
                        sh label: 'List the changed files for the CRAP gate', script: '''
                            mkdir -p reports/core
                            list=reports/core/crap_changed_files.txt
                            if git fetch --no-tags origin \\
                                    +refs/heads/master:refs/remotes/origin/master \\
                                && base=$(git merge-base origin/master HEAD) \\
                                && git diff --name-only "$base" HEAD > "$list.tmp"; then
                                mv "$list.tmp" "$list"
                                echo "CRAP gate: $(wc -l < "$list") files changed against master"
                            else
                                rm -f "$list.tmp"
                                echo "CRAP gate: the fetch of master or the merge base failed, the gate skips"
                            fi
                        '''
                        // The hotspot table of the CRAP report ranks each
                        // function by CRAP times the number of commits in
                        // the last 12 months that changed its file (#2250).
                        // Git runs here on the agent, because the checkout
                        // in the container has another owner. The step
                        // writes the raw log under reports/core, and
                        // scripts/crap_report_html.py follows the renames
                        // in it. A failed git log leaves no file, and the
                        // page then says the churn count is missing: the
                        // step never fails the build.
                        // core/tests/small/test_crap_churn.py reads this step.
                        sh label: 'Write the git log for the CRAP hotspots', script: '''
                            mkdir -p reports/core
                            churn=reports/core/crap_churn_log.txt
                            if git log -M --name-status --since=12.months --format=@@commit:%H > "$churn.tmp"; then
                                mv "$churn.tmp" "$churn"
                                echo "CRAP hotspots: $(wc -l < "$churn") lines in the churn log"
                            else
                                rm -f "$churn.tmp"
                                echo "CRAP hotspots: git log failed, the page has no hotspot table"
                            fi
                        '''
                    }
                }

                stage('Detect change scope') {
                    // Sets env.DOCS_ONLY='true' iff every file in this
                    // build's changeset lives under docs/. Heavy stages
                    // (Conda builder image, Sub-projects, Conda packages,
                    // Build & push prod images, downstream triggers) gate
                    // on it and skip when only docs changed. Build docs is
                    // unconditional and Deploy docs is gated on master
                    // alone, so neither consults DOCS_ONLY or the
                    // changeset (gain#1139).
                    //
                    // Also publishes env.BUILD_COMMIT_SHA, which
                    // Jenkinsfile.nightly reads through buildVariables and
                    // passes as COMMIT_SHA to its pinned
                    // gain-conda-integration runs (gain#2411), so their
                    // tests come from the commit of the .conda they copy.
                    // Keep this stage free of a `when`: every non-tag build
                    // must set the variable, and a docs-only build archives
                    // a .conda too.
                    //
                    // Empty changeset (first build, manual rebuild, no
                    // commits since last build) → DOCS_ONLY='false' →
                    // full CI. Conservative default — only short-circuit
                    // when we positively know it's docs-only.
                    steps {
                        script {
                            def changedFiles = []
                            for (changeSet in currentBuild.changeSets) {
                                for (item in changeSet.items) {
                                    changedFiles.addAll(item.affectedPaths)
                                }
                            }
                            // docs/agents/ does not count as docs: the
                            // small test test_claude_md_size.py reads it
                            // (#2745), so a change there runs the core stage.
                            boolean isDocsOnly =
                                !changedFiles.isEmpty() &&
                                changedFiles.every {
                                    it.startsWith('docs/') &&
                                        !it.startsWith('docs/agents/')
                                }
                            env.DOCS_ONLY = isDocsOnly ? 'true' : 'false'
                            env.BUILD_COMMIT_SHA = env.GIT_COMMIT ?: ''
                            echo "Changeset: ${changedFiles.size()} file(s); " +
                                 "DOCS_ONLY=${env.DOCS_ONLY}; " +
                                 "BUILD_COMMIT_SHA=${env.BUILD_COMMIT_SHA}"
                        }
                    }
                }

                stage('Conda builder image') {
                    when { not { environment name: 'DOCS_ONLY', value: 'true' } }
                    steps {
                        sh '''
                            docker build -f conda-builder/Dockerfile \
                                -t gain-conda-builder-ci:${CI_TAG} conda-builder
                        '''
                    }
                }

                stage('Sub-projects') {
                    when { not { environment name: 'DOCS_ONLY', value: 'true' } }
                    parallel {
                        stage('core') {
                            environment {
                                COMPOSE_PROJECT = "gain-ci-${env.CI_TAG}"
                                COMPOSE_NETWORK = "gain-ci-${env.CI_TAG}_default"
                            }
                            steps {
                                // conda-lock.yml must match its three
                                // inputs (#2391, ADR 0049). With
                                // --check-input-hash, conda-lock skips the
                                // solve when the hash of the inputs is the
                                // hash in the lock. Otherwise it solves
                                // again and rewrites the lock, and the git
                                // diff fails the stage. The pinned
                                // conda-lock of the conda-builder image
                                // writes the same lock format as a
                                // developer refresh.
                                sh label: 'Check conda-lock.yml', script: '''
                                    lock_cmd="conda-lock lock --micromamba --check-input-hash -f environment.yml -f dev-environment.yml -f core/conda-lock-python.yml -p linux-64 -p osx-arm64 --lockfile conda-lock.yml"
                                    if ! docker run --rm \
                                            --name gain-conda-lock-check-${CI_TAG} \
                                            --label ci-tag=${CI_TAG} \
                                            -u "$(id -u):$(id -g)" -e HOME=/tmp \
                                            -v $PWD:/workspace -w /workspace \
                                            gain-conda-builder-ci:${CI_TAG} \
                                            $lock_cmd \
                                        || ! git diff --exit-code conda-lock.yml; then
                                        echo "conda-lock.yml does not match environment.yml, dev-environment.yml and core/conda-lock-python.yml."
                                        echo "Run this command in the conda-builder image (conda-lock 4.1.0) and commit conda-lock.yml:"
                                        echo "    $lock_cmd"
                                        exit 1
                                    fi
                                '''
                                script {
                                    // The cell and the apache + s3 fixture
                                    // stack come from ci/cells.groovy, shared
                                    // with Jenkinsfile.python-matrix (#1817).
                                    def cells = load 'ci/cells.groovy'
                                    Map cell = cells.cell('core')
                                    cells.withFixtures(env.COMPOSE_PROJECT) {
                                        runProject(
                                            name: 'core',
                                            // The environment of
                                            // conda-lock.yml (#2391).
                                            dockerfile: 'core/Dockerfile.conda',
                                            imageName: 'gain-core-conda-ci',
                                            // The bioconda pyBigWig opens
                                            // a bigWig over HTTPS, pip
                                            // check finds a dependency
                                            // that the lock lacks, and the
                                            // imports cover the pip
                                            // entries of the lock.
                                            preRun: '''
                                                remote=$(python -c "import pyBigWig; print(pyBigWig.remote)") || exit 1
                                                echo "pyBigWig.remote $remote"
                                                [ "$remote" = 1 ] || { echo "pyBigWig has no remote support"; exit 1; }
                                                pip check || exit 1
                                                python -c "import adrf, pylint_junit, pytestarch" || exit 1
''',
                                            pkg: cell.pkg,
                                            tests: cell.tests,
                                            mypyTarget: 'gain tests',
                                            mypyExtra: '--config-file /workspace/mypy.ini',
                                            // The repo-root scripts/ belongs to no
                                            // project, so no WORKDIR-relative `.`
                                            // reaches it; core lints it (#1327).
                                            lintExtra: '/workspace/scripts',
                                            pytestArgs: cell.pytestArgs,
                                            dockerRunExtra:
                                                '--network "$COMPOSE_NETWORK" ' +
                                                cell.dockerRunExtra,
                                            // CRAP table of gain (#2061), and the
                                            // gate on the changed files (#2123).
                                            crap: true,
                                        )
                                    }
                                }
                                // gpf CI installs the per-commit gain-core
                                // wheel into an env of this file
                                // (iossifovlab/gpf#1176).
                                sh 'cp environment.yml dist/core/environment.yml'
                            }
                            post { always { script { publishReports('core') } } }
                        }

                        stage('core (duckdb 1.5)') {
                            // gain-core supports DuckDB 1.5 and DuckDB 2
                            // (#2653). conda-lock.yml pins DuckDB 2, so
                            // the core stage tests DuckDB 2 (#2391). This
                            // stage tests the lower bound, DuckDB 1.5. It
                            // builds the uv core CI image under its own
                            // tag, installs duckdb>=1.5,<2 over uv.lock in
                            // the container and runs again the tests of
                            // the liftover block table, the one part of
                            // gain-core that uses DuckDB. It runs no
                            // linter and builds no wheel. The console log
                            // shows the DuckDB version of the run.
                            environment {
                                COMPOSE_PROJECT = "gain-ci-${env.CI_TAG}-duckdb15"
                                COMPOSE_NETWORK = "gain-ci-${env.CI_TAG}-duckdb15_default"
                            }
                            steps {
                                script {
                                    def cells = load 'ci/cells.groovy'
                                    String imageTag = "gain-core-duckdb15-ci:${env.CI_TAG}"
                                    sh label: 'Build core image for DuckDB 1.5', script: """
                                        docker build -f core/Dockerfile \\
                                            --build-arg PYTHON_IMAGE=${env.PYTHON_IMAGE} \\
                                            -t ${imageTag} .
                                    """
                                    cells.withFixtures(env.COMPOSE_PROJECT) {
                                        sh label: 'Run the block table tests on DuckDB 1.5', script: """
                                            mkdir -p reports/core_duckdb_1_5
                                            docker run --rm \\
                                                --name gain-core-duckdb15-ci-${env.CI_TAG} \\
                                                --label ci-tag=${env.CI_TAG} \\
                                                --network "\$COMPOSE_NETWORK" \\
                                                ${cells.fixtureEndpointEnv()} \\
                                                -v \$PWD/core/tests/.test_grr:/workspace/core/tests/.test_grr \\
                                                -v \$PWD/reports/core_duckdb_1_5:/reports \\
                                                ${imageTag} \\
                                                sh -c '
                                                    set +e
                                                    uv pip install --python /workspace/.venv/bin/python \\
                                                        "duckdb>=1.5,<2"
                                                    install_exit=\$?
                                                    echo "DuckDB version of this run:"
                                                    python -c "import duckdb; print(duckdb.__version__)"
                                                    pytest -n 2 --enable-http-testing --enable-s3-testing \\
                                                        --junitxml=/reports/pytest.xml \\
                                                        tests/small/genomic_resources/test_liftover_block_table.py
                                                    pytest_exit=\$?
                                                    chmod -R a+rw /reports
                                                    if [ \$install_exit -ne 0 ]; then
                                                        exit \$install_exit
                                                    fi
                                                    exit \$pytest_exit
                                                '
                                        """
                                    }
                                }
                            }
                            post { always { script { publishReports('core_duckdb_1_5') } } }
                        }

                        stage('demo_annotator') {
                            steps {
                                script {
                                    def cells = load 'ci/cells.groovy'
                                    Map cell = cells.cell('demo_annotator')
                                    runProject(
                                        name: 'demo_annotator',
                                        pkg: cell.pkg,
                                        tests: cell.tests,
                                        pytestArgs: cell.pytestArgs,
                                        dockerRunExtra: cell.dockerRunExtra,
                                    )
                                }
                            }
                            post { always { script { publishReports('demo_annotator') } } }
                        }
        
                        stage('vep_annotator') {
                            steps {
                                script {
                                    def cells = load 'ci/cells.groovy'
                                    Map cell = cells.cell('vep_annotator')
                                    runProject(
                                        name: 'vep_annotator',
                                        pkg: cell.pkg,
                                        tests: cell.tests,
                                        pytestArgs: cell.pytestArgs,
                                        dockerRunExtra: cell.dockerRunExtra,
                                    )
                                }
                            }
                            post { always { script { publishReports('vep_annotator') } } }
                        }
        
                        stage('spliceai_annotator') {
                            steps {
                                script {
                                    // Fast tier only. The slow differential
                                    // harness (~10 min under TensorFlow) is
                                    // marked `integration` and runs in the
                                    // downstream gain-spliceai-integration job
                                    // (see 'Trigger spliceai integration'),
                                    // keeping this per-PR step to a few minutes.
                                    //
                                    // The TensorFlow pass: ONNX Runtime is
                                    // the default backend (ADR 0042), so
                                    // this stage selects TensorFlow with
                                    // SPLICEAI_BACKEND=tensorflow. Its image
                                    // keeps the tensorflow extra (the
                                    // Dockerfile's TENSORFLOW=1 default).
                                    def cells = load 'ci/cells.groovy'
                                    Map cell = cells.cell('spliceai_annotator')
                                    runProject(
                                        name: 'spliceai_annotator',
                                        pkg: cell.pkg,
                                        tests: cell.tests,
                                        // mypy checks the tests too, as the
                                        // core stage does (#2444).
                                        mypyTarget: 'spliceai_annotator tests',
                                        pytestArgs: cell.pytestArgs,
                                        dockerRunExtra: cell.dockerRunExtra +
                                            ' -e SPLICEAI_BACKEND=tensorflow',
                                    )
                                }
                            }
                            post { always { script { publishReports('spliceai_annotator') } } }
                        }

                        stage('spliceai_annotator (onnx)') {
                            steps {
                                script {
                                    // Second pass of the same fast tier with
                                    // the ONNX Runtime backend selected (#297),
                                    // the default since ADR 0042; named
                                    // explicitly all the same.
                                    // Each annotator without a `backend:` key
                                    // takes its backend from SPLICEAI_BACKEND
                                    // when it is built, so "green on both
                                    // backends" is a second *run* with the
                                    // same tests -- only the env var differs.
                                    //
                                    // This stage is a *sibling* of the one
                                    // above inside `parallel`, so the two run
                                    // at the same time and this build is not
                                    // a cache hit off it -- docker dedupes
                                    // the layers, not the concurrent work.
                                    // It runs pytest only: ruff/mypy/pylint
                                    // and `uv build` are backend-independent
                                    // and would just duplicate that stage's
                                    // reports.
                                    sh label: 'Build spliceai_annotator image', script: """
                                        docker build -f spliceai_annotator/Dockerfile \\
                                            --build-arg PYTHON_IMAGE=${env.PYTHON_IMAGE} \\
                                            -t gain-spliceai-annotator-ci:${env.CI_TAG} .
                                    """
                                    sh label: 'Run spliceai_annotator CI (onnx backend)', script: """
                                        mkdir -p reports/spliceai_annotator_onnx
                                        docker run --rm \\
                                            --name gain-spliceai-annotator-onnx-ci-${env.CI_TAG} \\
                                            --label ci-tag=${env.CI_TAG} \\
                                            -v \$PWD/reports/spliceai_annotator_onnx:/reports \\
                                            -e SPLICEAI_BACKEND=onnx \\
                                            gain-spliceai-annotator-ci:${env.CI_TAG} \\
                                            sh -c '
                                                set +e
                                                pytest -n 5 -m "not integration" \\
                                                    --junitxml=/reports/pytest.xml \\
                                                    tests
                                                pytest_exit=\$?
                                                chmod -R a+rw /reports
                                                exit \$pytest_exit
                                            '
                                    """
                                }
                            }
                            post { always { script { publishReports('spliceai_annotator_onnx') } } }
                        }

                        stage('web_api') {
                            steps {
                                script {
                                    def cells = load 'ci/cells.groovy'
                                    Map cell = cells.cell('web_api')
                                    runProject(
                                        name: 'web_api',
                                        pkg: cell.pkg,
                                        tests: cell.tests,
                                        mypyTarget: 'web_annotation',
                                        mypyExtra: '--config-file /workspace/web_api/mypy.ini',
                                        pytestArgs: cell.pytestArgs,
                                        distPkg: 'gain-web-api',
                                        dockerRunExtra: cell.dockerRunExtra,
                                    )
                                }
                            }
                            post { always { script { publishReports('web_api') } } }
                        }
        
                        stage('web_ui') {
                            steps {
                                script {
                                    String imageTag =
                                        "gain-web-ui-ci:${env.CI_TAG}"
                                    sh label: 'Build web_ui image', script: """
                                        docker build -f web_ui/Dockerfile \
                                            -t ${imageTag} .
                                    """
                                    // ESLint + Stylelint + Vitest run inline because
                                    // runProject() is Python-specific (uv build,
                                    // pylint, mypy, pytest). Single sh -c so all
                                    // four reports land in one bind mount.
                                    sh label: 'Run web_ui CI', script: """
                                        mkdir -p reports/web_ui
                                        docker run --rm \\
                                            --name gain-web-ui-ci-${env.CI_TAG} \\
                                            --label ci-tag=${env.CI_TAG} \\
                                            -v \$PWD/reports/web_ui:/reports \\
                                            ${imageTag} \\
                                            sh -c '
                                                set +e
                                                # Keep these comments apostrophe-free:
                                                # same single-quoted sh -c string as
                                                # runProject, same #1403 failure mode.
                                                mkdir -p /reports/coverage
                                                npx eslint "**/*.{html,ts}" \\
                                                    --format checkstyle \\
                                                    > /reports/ts-lint-report.xml
                                                # Stylelint 16 prints its report to
                                                # stderr, so write it with --output-file.
                                                npx stylelint \\
                                                    --custom-formatter \\
                                                    stylelint-checkstyle-formatter \\
                                                    --output-file \\
                                                    /reports/css-lint-report.xml \\
                                                    "**/*.css"
                                                # The unit-test builder of Angular runs
                                                # Vitest. Its JUnit report keeps the
                                                # name jest.xml, which publishReports
                                                # reads. The builder writes the coverage
                                                # to coverage/frontend, so copy it.
                                                # A missing coverage report fails the
                                                # stage, so a moved report is seen.
                                                npx ng test --watch=false \\
                                                    --coverage \\
                                                    --reporters=default \\
                                                    --reporters=junit \\
                                                    --output-file=/reports/jest.xml
                                                vitest_exit=\$?
                                                if ! cp -R /app/coverage/frontend/. \\
                                                    /reports/coverage/; then
                                                    echo "web_ui: no coverage report in /app/coverage/frontend" >&2
                                                    [ \$vitest_exit -ne 0 ] || vitest_exit=1
                                                fi
                                                # Rewrite container-absolute /app
                                                # paths to web_ui/ so Jenkins coverage
                                                # source mapping resolves files. This
                                                # mirrors the runProject() sed for the
                                                # python projects.
                                                sed -i \\
                                                    "s#<source>/app</source>#<source>web_ui</source>#g" \\
                                                    /reports/coverage/cobertura-coverage.xml \\
                                                    2>/dev/null || true
                                                cp /reports/coverage/cobertura-coverage.xml \\
                                                    /reports/coverage.xml \\
                                                    2>/dev/null || true
                                                chmod -R a+rw /reports
                                                # Propagate the Vitest exit code so test
                                                # failures fail the build (mirrors the
                                                # pytest gating in runProject).
                                                # eslint / stylelint failures do not
                                                # gate; they surface through their
                                                # report XMLs only.
                                                exit \$vitest_exit
                                            '
                                    """
                                }
                            }
                            post {
                                always {
                                    script {
                                        publishReports('web_ui')
                                        recordIssues(
                                            enabledForFailure: true,
                                            aggregatingResults: false,
                                            tools: [
                                                checkStyle(
                                                    pattern: 'reports/web_ui/ts-lint-report.xml',
                                                    reportEncoding: 'UTF-8',
                                                    id: 'web_ui-eslint',
                                                    name: 'web_ui ESLint'),
                                                checkStyle(
                                                    pattern: 'reports/web_ui/css-lint-report.xml',
                                                    reportEncoding: 'UTF-8',
                                                    id: 'web_ui-stylelint',
                                                    name: 'web_ui Stylelint'),
                                            ],
                                            qualityGates: [[threshold: 1, type: 'DELTA', unstable: true]]
                                        )
                                    }
                                }
                            }
                        }

                        stage('info_pages_e2e') {
                            steps {
                                script {
                                    String imageTag =
                                        "gain-info-pages-e2e-ci:${env.CI_TAG}"
                                    // Two-stage build: a python stage
                                    // generates the GRR info pages with
                                    // gain-core, and the playwright stage
                                    // that runs the tests carries only the
                                    // generated HTML. See the Dockerfile.
                                    sh label: 'Build info_pages_e2e image', script: """
                                        docker build \
                                            -f info_pages_e2e/Dockerfile \
                                            --build-arg PYTHON_IMAGE=${env.PYTHON_IMAGE} \
                                            -t ${imageTag} .
                                    """
                                    // `--network none` is an assertion, not
                                    // a precaution: the suite answers every
                                    // request from the generated fixtures
                                    // and aborts anything else, so a test
                                    // that grew a dependency on the network
                                    // must fail here rather than pass
                                    // slowly. It also stops the sort
                                    // indicator's webfont being fetched
                                    // from fonts.googleapis.com on a build
                                    // agent.
                                    sh label: 'Run info_pages_e2e CI', script: """
                                        mkdir -p reports/info_pages_e2e
                                        docker run --rm \\
                                            --name gain-info-pages-e2e-ci-${env.CI_TAG} \\
                                            --label ci-tag=${env.CI_TAG} \\
                                            --network none \\
                                            -e CI=1 \\
                                            -e PLAYWRIGHT_REPORT_DIR=/reports \\
                                            -v \$PWD/reports/info_pages_e2e:/reports \\
                                            ${imageTag} \\
                                            sh -c '
                                                set +e
                                                # Reports, does not gate --
                                                # the same treatment mypy
                                                # gets in the stages above,
                                                # and for the same reason:
                                                # it is a type checker, not
                                                # a test. Playwright
                                                # transpiles the specs
                                                # without type-checking
                                                # them, so this is the only
                                                # thing that reads their
                                                # types at all; it just is
                                                # not the thing that decides
                                                # whether the build is good.
                                                # A type error that matters
                                                # breaks an assertion, and
                                                # then playwright fails.
                                                npx tsc --noEmit
                                                npx playwright test
                                                playwright_exit=\$?
                                                chmod -R a+rw /reports
                                                exit \$playwright_exit
                                            '
                                    """
                                }
                            }
                            post {
                                always {
                                    script {
                                        publishReports('info_pages_e2e')
                                    }
                                }
                            }
                        }
                    }
                }

                stage('Core wheel (docs-only)') {
                    when { environment name: 'DOCS_ONLY', value: 'true' }
                    // Invariant: every green iossifovlab/gain/master
                    // build must carry dist/core/*.whl. gpf's root
                    // Jenkinsfile "Fetch gain wheel" copyArtifacts the
                    // wheel from gain/master's lastSuccessful build; a
                    // docs-only commit skips Sub-projects (where
                    // runProject builds the wheel), so without this the
                    // build is a wheel-less green and breaks EVERY gpf
                    // build on every branch until a non-docs gain build
                    // supersedes it. Build just the gain-core wheel
                    // (pure-Python, seconds; no lint/pytest) into
                    // dist/core/ so it matches this exact commit and
                    // the post archiveArtifacts picks it up. Mirrors
                    // runProject()'s wheel recipe; the gain-core-ci
                    // image build is a near-instant cache hit shared
                    // with the Build docs stage below.
                    steps {
                        sh '''
                            docker build -f core/Dockerfile \
                                --build-arg PYTHON_IMAGE=${PYTHON_IMAGE} \
                                -t gain-core-ci:${CI_TAG} .
                            mkdir -p dist/core
                            docker run --rm \
                                --name gain-core-wheel-${CI_TAG} \
                                --label ci-tag=${CI_TAG} \
                                -v $PWD/dist/core:/dist \
                                -v $PWD/.git:/workspace/.git:ro \
                                gain-core-ci:${CI_TAG} \
                                sh -c 'uv build --package gain-core --out-dir /dist && chmod -R a+rw /dist'
                            # The env file next to the wheel, as the
                            # core stage archives it (#2391).
                            cp environment.yml dist/core/environment.yml
                        '''
                    }
                }

                stage('Core conda (docs-only)') {
                    when { environment name: 'DOCS_ONLY', value: 'true' }
                    // Invariant companion to 'Core wheel (docs-only)':
                    // every green iossifovlab/gain/master build must also
                    // carry dist/conda/gain-core-*.conda. gpf-docs-e2e
                    // (iossifovlab/gpf#916) copyArtifacts the gain-core
                    // conda from gain/master's lastSuccessful build; a
                    // docs-only commit skips 'Conda builder image' +
                    // 'Conda packages', so without this the build is a
                    // conda-less green and breaks gpf-docs-e2e until a
                    // non-docs gain build supersedes it (iossifovlab/gain#116).
                    // Build just gain-core (mirrors the docs-only wheel's
                    // scope); the wheel built above supplies VCS_VERSION.
                    // The conda-builder image build is a near-instant cache
                    // hit shared with the non-docs 'Conda builder image'
                    // stage; re-issued here so the stage is self-contained.
                    steps {
                        sh '''
                            docker build -f conda-builder/Dockerfile \
                                -t gain-conda-builder-ci:${CI_TAG} conda-builder
                            # Derive the hatch-vcs PEP 440 version from the
                            # gain-core wheel built by 'Core wheel (docs-only)'
                            # so the conda version matches it (same recipe as
                            # the 'Conda packages' stage).
                            VCS_VERSION=$(ls dist/core/*.whl | head -1 \
                                | sed 's#.*gain_core-##' \
                                | sed 's#-py3-none-any.whl$##')
                            echo "VCS_VERSION=$VCS_VERSION"
                            mkdir -p dist/conda conda/core
                            # Run as the Jenkins user (not the image's default
                            # mambauser) so rattler-build's 0600 output is
                            # host-readable; HOME=/tmp because /home/mambauser
                            # is not writable by an arbitrary UID. Mirrors the
                            # 'Conda packages' stage.
                            DOCKER_USER="$(id -u):$(id -g)"
                            docker run --rm \
                                --name gain-core-conda-${CI_TAG} \
                                --label ci-tag=${CI_TAG} \
                                --user "$DOCKER_USER" \
                                -e HOME=/tmp \
                                -v $PWD:/workspace \
                                -w /workspace \
                                -e VCS_VERSION="$VCS_VERSION" \
                                gain-conda-builder-ci:${CI_TAG} \
                                rattler-build build \
                                    --recipe core/conda-recipe/recipe.yaml \
                                    --output-dir conda/core \
                                    -c conda-forge -c bioconda
                            cp conda/core/noarch/*.conda dist/conda/
                        '''
                        // Publish gain-core to the dev conda channel, as
                        // 'Conda packages' does (#2602).
                        script {
                            if (env.BRANCH_NAME == 'master') {
                                catchError(
                                    buildResult: 'UNSTABLE',
                                    stageResult: 'UNSTABLE',
                                    message: 'dev conda channel publish failed',
                                ) {
                                    sshagent(credentials: ['wheels-seqpipe-ssh-key']) {
                                        sh 'bash scripts/conda_dev_channel_publish.sh dist/conda/gain-core-*.conda'
                                    }
                                }
                            }
                        }
                    }
                }

                stage('Build docs') {
                    // Migrated from iossifovlab/gpf_documentation
                    // (iossifovlab/gain#6). The Sphinx source tree now
                    // lives in docs/. Build runs inside the core CI image
                    // with the checkout bind-mounted over /workspace; the
                    // docs dependency group from the root pyproject.toml
                    // is layered on top at run-time.
                    //
                    // Unconditional: runs on every build of the CI
                    // wrapper — every branch, every PR, and builds with
                    // an empty changeset (a first build, or a manual
                    // rebuild of master). It used to carry
                    // `when { changeset 'docs/**' }`, but the rendered
                    // development section is sphinx-apidoc output over
                    // core/gain, so its prose lives in docstrings that
                    // the changeset clause does not watch: a docstring
                    // commit refreshed nothing, and `changeset` is false
                    // on an empty changeset, so a rebuild refreshed
                    // nothing either (gain#1139). Building always also
                    // turns a docs-breaking PR red before merge instead
                    // of after. Costs ~90s per build.
                    //
                    // Keep this stage a SIBLING of Sub-projects, not a
                    // child of it: Sub-projects is gated
                    // `not DOCS_ONLY`, so nesting this inside it would
                    // silently stop docs building on the docs-only
                    // commits that need it most.
                    //
                    // When DOCS_ONLY=true the Sub-projects > core stage
                    // is skipped, so we build the core CI image inline
                    // here. Idempotent — when Sub-projects did run, the
                    // image already exists and the docker build is a
                    // near-instant cache hit; we still re-issue it so the
                    // stage is self-contained and runnable in either mode.
                    //
                    // The docs container runs as the Jenkins user, like
                    // the conda stages: the checkout is bind-mounted over
                    // /workspace, which shadows the image's own .venv, so
                    // `uv sync` builds a fresh venv INSIDE the checkout
                    // and autodoc's imports drop __pycache__ into
                    // core/gain. Running as root (the image default)
                    // left ~7 900 root-owned directories per workspace,
                    // and the jenkins user cannot delete the contents of
                    // a root-owned directory: a later workspace wipe
                    // died with `Operation not permitted`, whether in
                    // `Checkout SCM` of another build that landed in the
                    // slot (seqpipe/infra#295) or when Jenkins reaped a
                    // deleted branch's workspace — ~130 undeletable
                    // husks on one agent (gain#1552). HOME=/tmp because
                    // uv's cache and any dotfiles land under $HOME, and
                    // the image's /root is not writable by an arbitrary
                    // UID.
                    //
                    // Reclaim first, permanently. Every workspace that
                    // ran the root-owned stage still holds its root
                    // .venv, docs/build and apidoc tree; a jenkins-UID
                    // `uv sync` cannot write into that .venv and
                    // build_docs.sh cannot `rm -rf` those trees, so the
                    // agent-UID run would fail on its first build in
                    // every existing workspace. A short root container
                    // (same image, same mount) hands everything the
                    // agent does not own back to it and PRINTS each
                    // path. On the first build after the fix that list
                    // is the inherited residue. On a full build it also
                    // carries the reports and wheels the Sub-projects
                    // stages wrote as root moments earlier — those are
                    // deletable (`chmod -R a+rw`, 777 trees) and only a
                    // docs-only build prints nothing — so the line to
                    // watch is the count of entries that would have
                    // blocked a workspace wipe: directories not owned
                    // by the agent and not world-writable. That count
                    // must be 0 on every build after the first, and a
                    // non-zero one is the regression signal for any
                    // stage that starts leaving undeletable trees
                    // again. Not transitional — it is the pipeline's
                    // backstop and costs seconds.
                    // `chown -h` so a .venv symlink (bin/python → the
                    // image's interpreter) is reowned itself rather than
                    // followed. .git is mounted read-only and pruned.
                    //
                    // After the docs container the stage asserts the
                    // invariant — nothing under the workspace (bar .git)
                    // is owned by another UID — and fails loudly here
                    // rather than in `Checkout SCM` weeks later. $PWD is
                    // exactly what was bind-mounted, so it is exactly
                    // what the check covers.
                    steps {
                        sh '''
                            docker build -f core/Dockerfile \
                                --build-arg PYTHON_IMAGE=${PYTHON_IMAGE} \
                                -t gain-core-ci:${CI_TAG} .
                            mkdir -p dist/docs
                            DOCKER_USER="$(id -u):$(id -g)"
                            docker run --rm \
                                --name gain-docs-reclaim-${CI_TAG} \
                                --label ci-tag=${CI_TAG} \
                                -e DOCKER_USER="$DOCKER_USER" \
                                -v $PWD:/workspace \
                                -v $PWD/.git:/workspace/.git:ro \
                                -w /workspace \
                                gain-core-ci:${CI_TAG} \
                                sh -c '
                                    set -eu
                                    undeletable=$(find /workspace -path /workspace/.git -prune \
                                        -o ! -user "${DOCKER_USER%:*}" -type d ! -perm -o+w -print \
                                        | wc -l)
                                    find /workspace -path /workspace/.git -prune \
                                        -o ! -user "${DOCKER_USER%:*}" -print \
                                        -exec chown -h "$DOCKER_USER" {} + \
                                        > /tmp/reclaimed
                                    cat /tmp/reclaimed
                                    echo "Build docs: reclaimed $(wc -l < /tmp/reclaimed) workspace entries for uid ${DOCKER_USER%:*}, of which $undeletable directories would have blocked a workspace wipe"
                                '
                            docker run --rm \
                                --name gain-docs-build-${CI_TAG} \
                                --label ci-tag=${CI_TAG} \
                                --user "$DOCKER_USER" \
                                -e HOME=/tmp \
                                -v $PWD:/workspace \
                                -v $PWD/.git:/workspace/.git:ro \
                                -w /workspace \
                                gain-core-ci:${CI_TAG} \
                                sh -c '
                                    set -eu
                                    # The `docs` group is defined on the
                                    # root virtual workspace, so install
                                    # without --package: this installs
                                    # gain-core + gain-web-api (the root
                                    # deps) plus the sphinx toolchain.
                                    uv sync --group docs
                                    bash docs/build_docs.sh
                                '
                            foreign="$(find "$PWD" -path "$PWD/.git" -prune \
                                -o ! -user "$(id -u)" -print)"
                            if [ -n "$foreign" ]; then
                                echo "Build docs: workspace entries left owned by another uid (gain#1552):" >&2
                                echo "$foreign" >&2
                                exit 1
                            fi
                            cp docs/gaindocs-html.tar.gz dist/docs/
                        '''
                    }
                }

                stage('Deploy docs') {
                    when {
                        // beforeOptions: decide the branch gate before
                        // taking the lock, so branch and PR builds never
                        // contend for it (they skip the stage anyway).
                        beforeOptions true
                        branch 'master'
                    }
                    options {
                        // Serialise the deploy across concurrent master
                        // builds — a docs-only build overtaking a full one
                        // (#1047 and #1048 on 2026-09-04) puts two of them
                        // in this stage at once.
                        //
                        // This originally stopped the play failing with
                        // "dest must be an existing dir" (gain#1188), when
                        // it was rm → mkdir → unarchive on one shared
                        // directory. gain#1191 rebuilt it as a per-deploy
                        // directory plus a symlink flip, so that failure
                        // no longer reproduces and two concurrent runs
                        // both succeed. Keep the lock anyway: it is what
                        // stops them interleaving the one-time migration
                        // step, and it is what makes the play's ordering
                        // guard sound (gain#1190): the play reads which
                        // build is published and declines to publish an
                        // older one, which only holds if no other deploy
                        // runs between that read and the symlink flip.
                        // Ephemeral resource: created on first use,
                        // nothing to configure on the controller.
                        lock(resource: 'gain-docs-deploy')
                    }
                    environment {
                        // Names the release directory the play unpacks
                        // into and flips the published symlink onto, so
                        // what is live on the docs host is traceable to
                        // the build that put it there (gain#1191).
                        // Derived here rather than in the shell below:
                        // `sh` is /bin/sh, where ${VAR:0:8} is not
                        // available, and this matches how the Docker
                        // images stage builds its GIT_SHORT.
                        DOCS_STAMP = "${env.BUILD_NUMBER}-" +
                            "${env.GIT_COMMIT?.take(8) ?: 'unknown'}"
                    }
                    // Master-only ansible push to iossifovlab.com, on
                    // EVERY master build. Still skipped on every branch
                    // and PR build, so only master ever publishes; the
                    // `changeset 'docs/**'` half of this gate was dropped
                    // with the one on Build docs above, so that the
                    // published site always reflects the current master
                    // commit rather than the last one that happened to
                    // touch the docs tree (gain#1139).
                    //
                    // Consequences accepted with that: the nightly job
                    // rebuilds master with an empty changeset, so the
                    // site is now republished nightly; and this stage's
                    // apt-get install of ansible + openssh-client (~70s,
                    // the bulk of its runtime) is now on the critical
                    // path of every master build. Baking those into the
                    // CI image would reclaim most of it.
                    //
                    // Reuses the `gpf-docs-deploy` Jenkins SSH credential
                    // (same SSH login + target host as gpf docs; one key
                    // to rotate, not two).
                    steps {
                        withCredentials([sshUserPrivateKey(
                            credentialsId: 'gpf-docs-deploy',
                            keyFileVariable: 'SSH_KEY',
                            usernameVariable: 'SSH_USER',
                        )]) {
                            sh '''
                                docker run --rm \
                                    --name gain-docs-deploy-${CI_TAG} \
                                    --label ci-tag=${CI_TAG} \
                                    -v $PWD:/workspace \
                                    -v $SSH_KEY:/deploy.key:ro \
                                    -e SSH_USER \
                                    -e DOCS_STAMP \
                                    -w /workspace \
                                    gain-core-ci:${CI_TAG} \
                                    sh -c '
                                        set -eu
                                        apt-get update
                                        apt-get install -y --no-install-recommends \
                                            ansible openssh-client
                                        mkdir -p /root/.ssh
                                        chmod 700 /root/.ssh
                                        ssh-keyscan -H iossifovlab.com \
                                            > /root/.ssh/known_hosts 2>/dev/null
                                        chmod 600 /root/.ssh/known_hosts
                                        ANSIBLE_PRIVATE_KEY_FILE=/deploy.key \
                                            ANSIBLE_REMOTE_USER="$SSH_USER" \
                                            bash docs/deploy/docs_deploy.sh
                                    '
                            '''
                        }
                    }
                }

                stage('Conda packages') {
                    when { not { environment name: 'DOCS_ONLY', value: 'true' } }
                    steps {
                        sh '''
                            # Derive the hatch-vcs PEP 440 version from any wheel name;
                            # pass it to rattler-build via env so the conda package
                            # version matches the wheel's.
                            VCS_VERSION=$(ls dist/core/*.whl | head -1 \
                                | sed 's#.*gain_core-##' \
                                | sed 's#-py3-none-any.whl$##')
                            echo "VCS_VERSION=$VCS_VERSION"
        
                            mkdir -p dist/conda
                            # Run the conda-builder container as the Jenkins user
                            # (instead of the image's default `mambauser`, UID
                            # 57439). rattler-build creates its output `.conda`
                            # via a 0600-mode tempfile, so files produced by
                            # mambauser end up unreadable to Jenkins on the host;
                            # matching UIDs sidesteps that entirely. HOME is
                            # redirected to /tmp because /home/mambauser is not
                            # writable by an arbitrary UID.
                            DOCKER_USER="$(id -u):$(id -g)"
                            # --test skip: the recipes' tests: blocks run in
                            # Jenkinsfile.release, not here. rattler-build's
                            # test phase installs into an env whose package
                            # cache dies with the build, so every build would
                            # download every dependency again (tensorflow
                            # for spliceai); the same checks run below from
                            # a cache that persists on the agent (#1601).
                            # With no test phase nothing solves the
                            # annotators' gain-core run dep at build time,
                            # so the core output dir is not a channel here.
                            #
                            # The spliceai and vep packages are built and
                            # verified by gain-spliceai-integration and
                            # gain-vep-integration instead, from this
                            # build's archived wheel and gain-core .conda
                            # (conda-builder/annotator_package.sh).
                            for proj in core demo_annotator; do
                                mkdir -p conda/$proj
                                docker run --rm \
                                    --name gain-$proj-conda-${CI_TAG} \
                                    --label ci-tag=${CI_TAG} \
                                    --user "$DOCKER_USER" \
                                    -e HOME=/tmp \
                                    -v $PWD:/workspace \
                                    -w /workspace \
                                    -e VCS_VERSION="$VCS_VERSION" \
                                    gain-conda-builder-ci:${CI_TAG} \
                                    rattler-build build \
                                        --test skip \
                                        --recipe $proj/conda-recipe/recipe.yaml \
                                        --output-dir conda/$proj \
                                        -c conda-forge -c bioconda
                                # Promote the final .conda artefact(s) out of
                                # rattler-build's working tree. conda/$proj/bld/
                                # holds 1000+ symlinks into build-env prefixes;
                                # archiveArtifacts walking that tree has raced
                                # with it. dist/conda/ stays clean and holds
                                # only the published packages.
                                cp conda/$proj/noarch/*.conda dist/conda/
                            done

                            # Install check: one env per package, solved from
                            # this build's output dirs + conda-forge +
                            # bioconda, then the recipes' own checks. See
                            # conda-builder/verify_packages.sh. micromamba's
                            # package cache is ${HOME}/conda_pkgs_cache on
                            # the agent, shared by every executor and build
                            # there (micromamba locks it itself; no lock()
                            # here, which would serialise builds). The image
                            # root prefix /opt/conda is not writable by the
                            # Jenkins UID, hence MAMBA_ROOT_PREFIX under /tmp.
                            # The workspace is mounted at its own path so
                            # the local channels' URLs, and their repodata
                            # cache entries, differ between workspaces.
                            mkdir -p "${HOME}/conda_pkgs_cache"
                            docker run --rm \
                                --name gain-conda-verify-${CI_TAG} \
                                --label ci-tag=${CI_TAG} \
                                --user "$DOCKER_USER" \
                                -e HOME=/tmp \
                                -e MAMBA_ROOT_PREFIX=/tmp/mamba \
                                -v "${HOME}/conda_pkgs_cache":/tmp/mamba/pkgs \
                                -v "$PWD":"$PWD" \
                                -w "$PWD" \
                                -e VCS_VERSION="$VCS_VERSION" \
                                gain-conda-builder-ci:${CI_TAG} \
                                bash conda-builder/verify_packages.sh \
                                    core demo_annotator
                        '''
                        // Publish to the dev conda channel
                        // https://wheels.seqpipe.org/conda-dev (#2602).
                        // The step runs only when the build above passed,
                        // and it does not test the build result: a build
                        // that a lint finding marks UNSTABLE publishes too,
                        // because gpf copies the gain wheel of
                        // lastSuccessful(), which includes UNSTABLE builds.
                        // A failed publish marks the build UNSTABLE: the
                        // channel is for dev use, so a host problem must
                        // not make a good build red.
                        script {
                            if (env.BRANCH_NAME == 'master') {
                                catchError(
                                    buildResult: 'UNSTABLE',
                                    stageResult: 'UNSTABLE',
                                    message: 'dev conda channel publish failed',
                                ) {
                                    sshagent(credentials: ['wheels-seqpipe-ssh-key']) {
                                        sh 'bash scripts/conda_dev_channel_publish.sh dist/conda/gain-core-*.conda dist/conda/gain-demo-annotator-*.conda'
                                    }
                                }
                            }
                        }
                    }
                }
        
                stage('Build & push prod images') {
                    when { not { environment name: 'DOCS_ONLY', value: 'true' } }
                    // Phase 9 slice 1: build the wheel-based backend +
                    // Apache-based frontend prod images here in the
                    // root build, tag them for registry.seqpipe.org, and
                    // push on master. Branch builds build-but-don't-push
                    // (validates the Dockerfiles + that the wheels
                    // install). Tags pushed on master:
                    //   :${BUILD_NUMBER}  — Jenkins build identity
                    //   :${GIT_SHORT}     — immutable git-anchored handle
                    //   :latest           — moving pointer for prod
                    //
                    // Those three are a *published* contract — the
                    // release pipeline selects the upstream master build
                    // by :${BUILD_NUMBER} — so they are deliberately NOT
                    // branch-scoped. They are applied on the push path
                    // below, which only master reaches. Locally the
                    // images are built and cross-referenced under
                    // :${CI_TAG}, which is unique per (branch, build)
                    // so concurrent branches cannot retag each other's
                    // images out from under them (#478).
                    environment {
                        REGISTRY      = 'registry.seqpipe.org'
                        BACKEND_REPO  = "${env.REGISTRY}/gain-web-api"
                        FRONTEND_REPO = "${env.REGISTRY}/gain-web-ui"
                        GIT_SHORT     = "${env.GIT_COMMIT.take(8)}"
                        // Two secret-text credentials, set up in Jenkins.
                        // Bound here for the whole stage but only used by
                        // the master-only push path below.
                        REGISTRY_USER = credentials('user.registry.seqpipe.org')
                        REGISTRY_PASS = credentials('passwd.registry.seqpipe.org')
                    }
                    steps {
                        sh '''
                            # Pull base images up front so `docker image
                            # inspect` further down can read a populated
                            # RepoDigests. BuildKit-driven `docker build`
                            # pulls images into BuildKit's content store
                            # but doesn't always register them at the
                            # daemon level with a <repo>:<tag> +
                            # RepoDigests entry, which previously left
                            # NODE_IMAGE/HTTPD_IMAGE empty in
                            # dist/base-images.lock and broke the Phase
                            # 10 release pipeline's digest-pinned
                            # rebuild.
                            docker pull "${PYTHON_IMAGE}"
                            docker pull node:22.22.3-alpine
                            docker pull httpd:2.4-alpine

                            # Build backend under $CI_TAG so the
                            # frontend's --build-arg below resolves to
                            # *this* build's backend. Naming it
                            # :$BUILD_NUMBER here instead would let a
                            # concurrent branch retag that name between
                            # the two builds and splice its backend into
                            # our frontend image (#478). PYTHON_IMAGE is
                            # passed explicitly so the Dockerfile is
                            # consistent across master (this path,
                            # floating tag) and tag builds (Phase 10
                            # release stage, digest-pinned).
                            docker build \
                                -f web_api/Dockerfile.production \
                                --build-arg PYTHON_IMAGE="${PYTHON_IMAGE}" \
                                -t "$BACKEND_REPO:$CI_TAG" .

                            # Build frontend; multi-stages collectstatic
                            # from the backend image we just built.
                            docker build \
                                -f web_ui/Dockerfile.production \
                                --build-arg NODE_IMAGE=node:22.22.3-alpine \
                                --build-arg HTTPD_IMAGE=httpd:2.4-alpine \
                                --build-arg BACKEND_IMAGE="$BACKEND_REPO:$CI_TAG" \
                                -t "$FRONTEND_REPO:$CI_TAG" .
        
                            # Resolve and record the base-image digests
                            # this build used, so the Phase 10 release
                            # pipeline can rebuild from a tagged commit
                            # against the same base layers (see
                            # docs/2026-04-27-phase-10-release-pipeline.md
                            # decision D6). Archived below in post.always
                            # with fingerprint:true so the file survives
                            # even if the build record rotates out.
                            mkdir -p dist
                            {
                                echo "PYTHON_IMAGE=$(docker image inspect "${PYTHON_IMAGE}" \
                                    --format '{{index .RepoDigests 0}}')"
                                echo "NODE_IMAGE=$(docker image inspect node:22.22.3-alpine \
                                    --format '{{index .RepoDigests 0}}')"
                                echo "HTTPD_IMAGE=$(docker image inspect httpd:2.4-alpine \
                                    --format '{{index .RepoDigests 0}}')"
                            } > dist/base-images.lock
                            cat dist/base-images.lock

                            # Fail loud if RepoDigests came back empty.
                            # The release pipeline silently consumes
                            # whatever this file contains and an empty
                            # value only surfaces several stages later
                            # as an opaque `docker build` failure.
                            if grep -E '^[A-Z_]+=$' dist/base-images.lock; then
                                echo "ERROR: empty digest(s) in" \
                                     "dist/base-images.lock — see" \
                                     "lines above. Refusing to" \
                                     "publish a poisoned lockfile." >&2
                                exit 1
                            fi
                        '''
                        script {
                            if (env.BRANCH_NAME == 'master') {
                                // `--password-stdin` keeps the secret out
                                // of the process list / shell trace. Use
                                // `printf '%s'` (not `echo`) so the
                                // password is sent byte-for-byte: echo
                                // appends a trailing newline and POSIX
                                // /bin/sh's echo also interprets backslash
                                // escapes — both can silently mangle a
                                // valid password into a 401. The trap
                                // ensures docker logout runs even if a
                                // push fails — agents are shared, don't
                                // leave registry auth lying around.
                                //
                                // The wc -c lines are diagnostics: Jenkins
                                // masks the secret values themselves but
                                // the byte counts are integers and aren't
                                // masked, so they make a credential
                                // anomaly (wrong field, wrapped value,
                                // trailing CR/LF) visible at a glance. The
                                // earlier `jenkins-registry.seqpipe.org.*`
                                // pair returned a 139-byte "password" and
                                // 401'd; this pair (`user.registry.seqpipe.org`
                                // + `passwd.registry.seqpipe.org`) is the
                                // candidate replacement.
                                sh '''
                                    # #10: docker login/logout mutate a
                                    # shared per-user ~/.docker/config.json.
                                    # On a shared agent a concurrent job's
                                    # `docker logout` EXIT trap (e.g. the
                                    # release-pipeline registry preflight)
                                    # wipes our auth between two pushes —
                                    # "no basic auth credentials" mid-push
                                    # (cf. gpf master #5742, iossifovlab/
                                    # gpf#856). Auth instance of the tb-w8d
                                    # race documented below (build #137). A
                                    # per-build DOCKER_CONFIG makes
                                    # login/logout build-local; scoped to
                                    # this sh (not the stage env) so the
                                    # base-image pulls above keep using the
                                    # default config.
                                    export DOCKER_CONFIG="$WORKSPACE/.docker-cfg-$BUILD_NUMBER"
                                    mkdir -p "$DOCKER_CONFIG"
                                    echo "REGISTRY_USER bytes: $(printf '%s' "$REGISTRY_USER" | wc -c)"
                                    echo "REGISTRY_PASS bytes: $(printf '%s' "$REGISTRY_PASS" | wc -c)"
                                    printf '%s' "$REGISTRY_PASS" | docker login \
                                        -u "$REGISTRY_USER" \
                                        --password-stdin "$REGISTRY"
                                    trap 'docker logout "$REGISTRY" || true; rm -rf "$DOCKER_CONFIG"' EXIT
                                    # The published tags are derived from
                                    # the build-local :$CI_TAG image here,
                                    # on the master-only push path, so the
                                    # published contract stays exactly
                                    # :$BUILD_NUMBER / :$GIT_SHORT /
                                    # :latest while the build itself stays
                                    # branch-scoped (#478).
                                    #
                                    # tb-w8d: tag INSIDE the loop,
                                    # immediately before each push. Build
                                    # #137 failed with "tag does not exist:
                                    # …gain-web-api:latest" ~30s after a
                                    # bulk docker tag at the top of this
                                    # block, while concurrent activity on
                                    # the shared daemon (visible as 'Port
                                    # 8787 is already in use' in the log)
                                    # had untagged :latest in between.
                                    # Re-tagging right before push closes
                                    # the race window — these three names
                                    # are unscoped by design, so they stay
                                    # exposed to it.
                                    for repo in "$BACKEND_REPO" "$FRONTEND_REPO"; do
                                        docker tag "$repo:$CI_TAG" "$repo:$BUILD_NUMBER"
                                        docker push "$repo:$BUILD_NUMBER"
                                        docker tag "$repo:$CI_TAG" "$repo:$GIT_SHORT"
                                        docker push "$repo:$GIT_SHORT"
                                        docker tag "$repo:$CI_TAG" "$repo:latest"
                                        docker push "$repo:latest"
                                    done
                                '''
                            } else {
                                echo "Skipping registry push: " +
                                     "branch is ${env.BRANCH_NAME}, not master"
                            }
                        }
                    }
                }
        
                stage('Trigger web_e2e') {
                    when { not { environment name: 'DOCS_ONLY', value: 'true' } }
                    // Downstream gate for the gain-web-e2e job (DSL at
                    // web_e2e/jenkins-jobs/e2e.groovy). Runs on every
                    // branch — the e2e job clones the same branch /
                    // commit and copies the wheel artefacts the parent
                    // archived (`dist/core/*.whl` + `dist/web_api/*.whl`).
                    // `wait: false, propagate: false` matches the VEP
                    // integration shape: the parent build moves on while
                    // e2e runs separately, and an e2e regression doesn't
                    // FAILURE the parent.
                    steps {
                        script {
                            if (branchStillOnRemote()) {
                                build(
                                    job: '/gain-web-e2e',
                                    parameters: [
                                        string(
                                            name: 'BRANCH_NAME',
                                            value: env.BRANCH_NAME,
                                        ),
                                        string(
                                            name: 'COMMIT_SHA',
                                            value: env.GIT_COMMIT ?: '',
                                        ),
                                        string(
                                            name: 'UPSTREAM_PROJECT',
                                            value: env.JOB_NAME,
                                        ),
                                        string(
                                            name: 'UPSTREAM_BUILD',
                                            value: env.BUILD_NUMBER,
                                        ),
                                    ],
                                    wait: false,
                                    propagate: false,
                                )
                            } else {
                                echo "Skipping gain-web-e2e: branch " +
                                     "${env.BRANCH_NAME} no longer exists " +
                                     "on the remote — merged and deleted " +
                                     "while this build ran. Triggering it " +
                                     "would only produce a ~1s red build " +
                                     "that tested nothing (#489)."
                            }
                        }
                    }
                }
        
                stage('Trigger core integration') {
                    when { not { environment name: 'DOCS_ONLY', value: 'true' } }
                    // Downstream gate for the gain-core-integration job (DSL at
                    // core/jenkins-jobs/integration.groovy). Runs on every
                    // branch — the job checks out the same branch / commit and
                    // runs core/tests/integration against grr-seqpipe.
                    // `wait: false, propagate: false` matches the web_e2e / VEP
                    // integration shape: the parent build moves on while the
                    // integration suite runs separately, and an integration
                    // regression doesn't FAILURE the parent.
                    steps {
                        script {
                            if (branchStillOnRemote()) {
                                build(
                                    job: '/gain-core-integration',
                                    parameters: [
                                        string(
                                            name: 'BRANCH_NAME',
                                            value: env.BRANCH_NAME,
                                        ),
                                        string(
                                            name: 'COMMIT_SHA',
                                            value: env.GIT_COMMIT ?: '',
                                        ),
                                    ],
                                    wait: false,
                                    propagate: false,
                                )
                            } else {
                                echo "Skipping gain-core-integration: " +
                                     "branch ${env.BRANCH_NAME} no longer " +
                                     "exists on the remote — merged and " +
                                     "deleted while this build ran (#489)."
                            }
                        }
                    }
                }

                stage('Trigger conda integration') {
                    when { not { environment name: 'DOCS_ONLY', value: 'true' } }
                    // Downstream gate for the gain-conda-integration job
                    // (DSL at core/jenkins-jobs/conda_integration.groovy,
                    // #1429). The small tier (#1514) and then the
                    // integration tier, both run against the gain-core
                    // .conda THIS build archives
                    // (`dist/conda/gain-core-*.conda`, in `post`), installed
                    // from a file channel with no iossifovlab channel: a red
                    // there that is green in gain-core-integration means
                    // packaging or channel resolution, not code. Hence the
                    // upstream identity pair, the same one web_e2e gets for
                    // the wheels. `wait: false, propagate: false`: advisory
                    // like its siblings on the branch; gain-release gates
                    // on this job's result for the tagged commit (#1431).
                    steps {
                        script {
                            if (branchStillOnRemote()) {
                                // gain-seed creates this job from master, so
                                // it does not exist on the branch that
                                // introduces it, nor on master until the
                                // seed has run and its script is approved.
                                // Tolerate that, the way the spliceai
                                // trigger does -- the downstream run is
                                // non-gating anyway. Once the job exists
                                // this catches nothing the log does not
                                // already show.
                                catchError(
                                    buildResult: 'SUCCESS',
                                    stageResult: 'SUCCESS',
                                    message: 'gain-conda-integration not ' +
                                             'seeded yet',
                                ) {
                                    build(
                                        job: '/gain-conda-integration',
                                        parameters: [
                                            string(
                                                name: 'BRANCH_NAME',
                                                value: env.BRANCH_NAME,
                                            ),
                                            string(
                                                name: 'COMMIT_SHA',
                                                value: env.GIT_COMMIT ?: '',
                                            ),
                                            string(
                                                name: 'UPSTREAM_PROJECT',
                                                value: env.JOB_NAME,
                                            ),
                                            string(
                                                name: 'UPSTREAM_BUILD',
                                                value: env.BUILD_NUMBER,
                                            ),
                                        ],
                                        wait: false,
                                        propagate: false,
                                    )
                                }
                            } else {
                                echo "Skipping gain-conda-integration: " +
                                     "branch ${env.BRANCH_NAME} no longer " +
                                     "exists on the remote — merged and " +
                                     "deleted while this build ran (#489)."
                            }
                        }
                    }
                }

                stage('Trigger spliceai integration') {
                    // Downstream gate for the gain-spliceai-integration job
                    // (DSL at spliceai_annotator/jenkins-jobs/
                    // integration.groovy). Runs only on master and only when
                    // spliceai_annotator/** changed — the #321 real tier runs
                    // real SpliceAI TensorFlow inference over the corpus against
                    // the node-local GRR on a single pinned agent, so (like VEP)
                    // we don't fire it on every push to unrelated code. The job
                    // checks out the passed commit and runs the slow
                    // `-m integration` harness that the fast spliceai_annotator
                    // step skips. `wait: false, propagate: false` matches the
                    // web_e2e / core / VEP integration shape: the parent moves
                    // on while it runs separately and a regression doesn't
                    // FAILURE the parent.
                    //
                    // The job also builds and verifies the spliceai conda
                    // package from this build's archived wheel and gain-core
                    // .conda (UPSTREAM_PROJECT / UPSTREAM_BUILD), so the
                    // shared conda scripts and the entry-point walk trigger
                    // it too (#1601).
                    when {
                        allOf {
                            branch 'master'
                            anyOf {
                                changeset 'spliceai_annotator/**'
                                changeset 'conda-builder/**'
                                changeset 'core/conda-recipe/**'
                            }
                            not { environment name: 'DOCS_ONLY', value: 'true' }
                        }
                    }
                    steps {
                        // gain-seed creates this job from master, so it may not
                        // exist yet on the branch that first introduces it (this
                        // PR). Tolerate that until the DSL is seeded — the
                        // downstream run is non-gating anyway.
                        catchError(
                            buildResult: 'SUCCESS',
                            stageResult: 'SUCCESS',
                            message: 'gain-spliceai-integration not seeded yet',
                        ) {
                            build(
                                job: '/gain-spliceai-integration',
                                parameters: [
                                    string(
                                        name: 'BRANCH_NAME',
                                        value: env.BRANCH_NAME,
                                    ),
                                    string(
                                        name: 'COMMIT_SHA',
                                        value: env.GIT_COMMIT ?: '',
                                    ),
                                    string(
                                        name: 'UPSTREAM_PROJECT',
                                        value: env.JOB_NAME,
                                    ),
                                    string(
                                        name: 'UPSTREAM_BUILD',
                                        value: env.BUILD_NUMBER,
                                    ),
                                    // Publish the spliceai .conda files
                                    // to the dev conda channel (#2604).
                                    booleanParam(
                                        name: 'PUBLISH_DEV_CHANNEL',
                                        value: true,
                                    ),
                                ],
                                wait: false,
                                propagate: false,
                            )
                        }
                    }
                }

                stage('Trigger VEP integration') {
                    // Downstream gate for the gain-vep-integration job (DSL
                    // at vep_annotator/jenkins-jobs/integration.groovy). Runs
                    // only on master and only when something under
                    // vep_annotator/ actually changed - the integration job
                    // pulls ensembl-vep and primes a multi-GB cache, so we
                    // don't want every master commit to trigger it.
                    //
                    // The job also builds and verifies the vep conda
                    // package from this build's archived wheel and gain-core
                    // .conda (UPSTREAM_PROJECT / UPSTREAM_BUILD), so the
                    // shared conda scripts and the entry-point walk trigger
                    // it too (#1601).
                    when {
                        allOf {
                            branch 'master'
                            anyOf {
                                changeset 'vep_annotator/**'
                                changeset 'conda-builder/**'
                                changeset 'core/conda-recipe/**'
                            }
                            not { environment name: 'DOCS_ONLY', value: 'true' }
                        }
                    }
                    steps {
                        // Non-gating, like the spliceai trigger: a job that
                        // does not take the parameters yet (gain-seed has
                        // not re-seeded it) must not turn the parent red.
                        catchError(
                            buildResult: 'SUCCESS',
                            stageResult: 'SUCCESS',
                            message: 'gain-vep-integration trigger failed',
                        ) {
                            build(
                                job: '/gain-vep-integration',
                                parameters: [
                                    string(
                                        name: 'COMMIT_SHA',
                                        value: env.GIT_COMMIT ?: '',
                                    ),
                                    string(
                                        name: 'UPSTREAM_PROJECT',
                                        value: env.JOB_NAME,
                                    ),
                                    string(
                                        name: 'UPSTREAM_BUILD',
                                        value: env.BUILD_NUMBER,
                                    ),
                                    // Publish the vep .conda files to
                                    // the dev conda channel (#2605).
                                    booleanParam(
                                        name: 'PUBLISH_DEV_CHANNEL',
                                        value: true,
                                    ),
                                ],
                                wait: false,
                                propagate: false,
                            )
                        }
                    }
                }
            }
        }
    }

    post {
        always {
            script {
                // All coverage is published here, in a controlled
                // ORDER, rather than in the per-project parallel post
                // blocks. The multibranch "Coverage" column shows the
                // *first-registered* CoverageBuildAction (Coverage plugin's
                // CoverageMetricColumn.getAction(); it has no id selector),
                // and parallel post blocks register in nondeterministic
                // stage-completion order — so if the per-project reports
                // were recorded there, the column would show whichever stage
                // finished first (web_ui), not a combined number.
                //
                // Recording them all here lets us register the COMBINED
                // report first, so it owns the column, then the six
                // per-project reports for their own drill-down views + trend
                // charts. Order among the six is cosmetic (sidebar listing
                // only); it follows the Jenkinsfile stage order.
                //
                // Six reports, eight parallel stages: two produce no
                // coverage.xml and so are absent from the loop below.
                // `spliceai_annotator (onnx)` re-runs the same suite
                // against a second runtime and measures nothing new, and
                // info_pages_e2e drives generated HTML in a browser, so
                // the code it exercises is a jinja template rather than
                // anything a Cobertura parser could attribute lines to.
                // Both publish JUnit only.
                //
                // In post.always (not a stage) so coverage publishes on red
                // builds too — a failing project's publishReports error()s
                // and skips later *stages*, but post.always still runs after
                // every parallel post block has written
                // reports/*/coverage.xml. failOnError:false makes each call a
                // clean no-op on docs-only / tag builds where its file is
                // absent.

                // Combined FIRST — this is the one the column shows. The
                // glob sums all six top-level coverage.xml files into one
                // report; it matches only those, not the nested
                // web_ui/coverage/cobertura-coverage.xml, so nothing is
                // double-counted. Default id `coverage`.
                recordCoverage(
                    tools: [[parser: 'COBERTURA', pattern: 'reports/*/coverage.xml']],
                    id: 'coverage',
                    name: 'Combined coverage',
                    skipPublishingChecks: true,
                    failOnError: false,
                )
                // Per-project reports AFTER — separate id per project gives
                // each its own coverage URL, sidebar action, and trend
                // chart. Registered after the combined one, so they never
                // displace it in the column.
                for (proj in ['core', 'demo_annotator', 'vep_annotator',
                              'spliceai_annotator', 'web_api', 'web_ui']) {
                    recordCoverage(
                        tools: [[parser: 'COBERTURA',
                                 pattern: "reports/${proj}/coverage.xml"]],
                        id: "${proj}-coverage",
                        name: "${proj} coverage",
                        skipPublishingChecks: true,
                        failOnError: false,
                    )
                }
                // The CRAP table of core (#2061) as a sidebar page of the
                // build. allowMissing covers a docs-only build and a core
                // stage that died before crapper ran.
                publishHTML(target: [
                    reportDir: 'reports/core',
                    reportFiles: 'crap.html',
                    reportName: 'CRAP report',
                    allowMissing: true,
                    alwaysLinkToLastBuild: false,
                    keepAll: true,
                ])
                // The second pattern is Playwright's per-test artifacts
                // (info_pages_e2e). `trace: 'retain-on-failure'` writes a
                // trace.zip only for a test that failed, and without it
                // the one artifact that would explain a red stage is
                // unreachable from the build page and gone with the next
                // workspace wipe.
                archiveArtifacts(
                    artifacts: 'reports/**/*.xml, reports/*/test-results/**, ' +
                               'reports/*/crap.txt',
                    allowEmptyArchive: true,
                    fingerprint: false,
                )
                archiveArtifacts(
                    artifacts: 'dist/**/*.whl, dist/**/*.tar.gz, ' +
                               'dist/core/environment.yml',
                    allowEmptyArchive: true,
                    fingerprint: true,
                )
                archiveArtifacts(
                    artifacts: 'dist/conda/*.conda',
                    allowEmptyArchive: true,
                    fingerprint: true,
                )
                // Phase 10: base-image digests captured by
                // the Build & push prod images stage. The
                // release pipeline copyArtifacts this from
                // the master build matching a tagged commit
                // and replays it via Docker --build-arg.
                // allowEmptyArchive:true so branch builds
                // (which may run that stage but skip the
                // capture if it ever moves) don't fail here.
                archiveArtifacts(
                    artifacts: 'dist/base-images.lock',
                    allowEmptyArchive: true,
                    fingerprint: true,
                )
            }
        }
        // `always` above must run before these so the test-result action
        // zulipAlert() reads is already attached to the build.
        failure {
            // Wrapped in an explicit node block: a pipeline-init failure can
            // tear down the outer agent before post runs, leaving zulipSend
            // without a FilePath context. Same defensive pattern as
            // Jenkinsfile.nightly.
            node('builder') {
                zulipSend(
                    topic: "${env.JOB_NAME}",
                    message: zulipAlert('FAILED', '❌'),
                )
            }
        }
        unstable {
            node('builder') {
                zulipSend(
                    topic: "${env.JOB_NAME}",
                    message: zulipAlert('UNSTABLE', '⚠️'),
                )
            }
        }
        cleanup {
            sh '''
                # Containers first: a running one pins its image, so an
                # rmi below would fail on exactly the build that most
                # needs cleaning up.
                #
                # Aborting a build (the 1h timeout, or a user cancel)
                # SIGTERMs the `sh` step, killing the docker *client*
                # while dockerd keeps the container running — `--rm`
                # only fires on an exit that never comes. Every
                # `docker run` in this file therefore carries
                # `--label ci-tag=$CI_TAG`, and this sweeps by that
                # label. Sweeping by label rather than by an enumerated
                # name list means a stage added later is reaped without
                # anyone remembering to extend this block.
                #
                # The filter is $CI_TAG-scoped for the same reason the
                # rmi loop below is: an unscoped sweep would kill a
                # concurrently-building branch's containers outright,
                # which is #478 with a bigger blast radius.
                orphans="$(docker ps -aq --filter "label=ci-tag=${CI_TAG}")"
                if [ -n "$orphans" ]; then
                    echo "$orphans" | xargs -r docker rm -f || true
                fi
                # Remove exactly the names this build created — all of
                # them $CI_TAG-scoped. An rmi of an unscoped
                # <name>:$BUILD_NUMBER here would untag a concurrent
                # branch's image and reintroduce #478 wholesale: this
                # loop was the original bug's delivery mechanism.
                for img in gain-core-ci gain-core-conda-ci gain-core-duckdb15-ci gain-demo-annotator-ci gain-vep-annotator-ci gain-spliceai-annotator-ci gain-web-api-ci gain-web-ui-ci gain-info-pages-e2e-ci gain-conda-builder-ci; do
                    docker rmi "$img:${CI_TAG}" 2>/dev/null || true
                done
                # Phase 9: registry-prefixed prod images. The build-local
                # :$CI_TAG image is ours on every branch.
                for repo in registry.seqpipe.org/gain-web-api \
                            registry.seqpipe.org/gain-web-ui; do
                    docker rmi "$repo:${CI_TAG}" 2>/dev/null || true
                done
                # The published :$BUILD_NUMBER / :$GIT_SHORT / :latest
                # names are only ever created on the master push path, so
                # only master removes them. Doing this unconditionally
                # (as before) meant a branch build untagged whichever
                # master build happened to be pushing right then — the
                # documented tb-w8d ":latest tag does not exist" failure.
                # Tag-build release tags (:${TAG_NAME}, :stable) are owned
                # by gain-release and cleaned up there, not here.
                if [ "${BRANCH_NAME:-}" = master ]; then
                    GIT_SHORT="${GIT_COMMIT:0:8}"
                    for repo in registry.seqpipe.org/gain-web-api \
                                registry.seqpipe.org/gain-web-ui; do
                        for tag in "$BUILD_NUMBER" "$GIT_SHORT" latest; do
                            docker rmi "$repo:$tag" 2>/dev/null || true
                        done
                    done
                fi
            '''
        }
    }
}
