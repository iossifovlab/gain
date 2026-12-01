#!/usr/bin/env bash
# Check that GitHub accepts GH_TOKEN. Run by the
# `Pre-flight: credentials` stage of Jenkinsfile.release, on the agent:
# it needs only curl.
#
# Input (environment): GH_TOKEN.
#
# Exit 0 on HTTP 200. Exit 1 on any other answer, a network failure
# included. Exit 2 when GH_TOKEN is unset or empty. `GET` of the
# iossifovlab/gain repo proves only that the token is valid, not that
# it can write the releases of the repo.
set -u

if [ -z "${GH_TOKEN:-}" ]; then
    echo "github_token_probe.sh: GH_TOKEN is not set" >&2
    exit 2
fi

code=$(curl -sS -o /dev/null -w '%{http_code}' \
    -H "Accept: application/vnd.github+json" \
    -H "Authorization: Bearer ${GH_TOKEN}" \
    https://api.github.com/repos/iossifovlab/gain) || true  # curl prints 000 on failure
echo "GitHub token probe: HTTP $code"
case "$code" in
    200) exit 0 ;;
    401|403)
        echo "GitHub rejects the token of the Jenkins credential" \
             "github-token-iossifovlab (HTTP $code)." >&2
        exit 1 ;;
esac
# A 5xx or a network failure stops the release too: a failure after
# `Publish` starts leaves a partial publish behind.
echo "The GitHub token probe got HTTP $code, not 200." >&2
exit 1
