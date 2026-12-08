# Android test lab

Generic public CI harness for running privately supplied Android tests. No application source,
package identifiers, business flows, credentials, APKs, screenshots, or internal logs belong here.

`Harness checks` runs on pushes and pull requests without secrets. It validates the harness itself;
it does **not** establish that an app passes E2E tests.

`Private Android smoke` is manual-only, runs on an ephemeral GitHub-hosted Ubuntu emulator,
and fails when configuration or tests are missing. No app test has run until private inputs are
provisioned and this workflow succeeds.

## Owner setup

1. Protect `main`; require review for workflow and harness changes. Do not expose secrets to
   pull-request workflows, enable untrusted auto-dispatch, or use a persistent self-hosted runner
   for this public repository.
2. Create the `private-smoke` GitHub Environment, restrict deployments to `main`, and require
   owner approval. These protections must be configured before adding secrets.
3. In a **private** build system, create an x86_64 Android APK with bundled JavaScript and a
   ZIP containing `run.sh` at its root, the APK, and all private tests/dependencies. No production
   account or production signing key is needed. Upload only to access-controlled private storage.
4. Configure Environment secrets:

   | Secret | Value |
   | --- | --- |
   | `PRIVATE_BUNDLE_URL` | Direct HTTPS private ZIP URL; no redirects |
   | `PRIVATE_BUNDLE_SHA256` | Reviewed SHA-256 of that exact ZIP |
   | `PRIVATE_BUNDLE_TOKEN` | Optional narrowly scoped read-only bearer token |
   | `PRIVATE_TEST_ENV_JSON` | JSON object of string environment variables needed by private tests |

5. Dispatch `Private Android smoke` on `main`, review the requested deployment, and inspect the
   generic result. Do not dispatch a test until the private staging account and backend are ready.

Keep source on its existing private host. A private pipeline can produce the bundle; alternatively
an authorized local machine can build and upload it. This repository never needs source-host SSH
credentials. A new application-source repository is unnecessary.

## Private payload contract

`run.sh` runs under Bash in the extracted bundle directory. The environment has Java 17,
Android SDK/adb, a disposable API 35 x86_64 Google APIs emulator, Python 3.12+, and pinned
Maestro CLI 2.11.0. It must install the APK on that emulator, run real assertions, return nonzero
on failure, and write JSON to `$PRIVATE_RESULT_PATH` with integer fields:

```json
{"tests": 3, "failures": 0, "skipped": 0}
```

Derive counts from actual test reports. Zero tests, missing/malformed reports, skipped tests,
or failures fail the job. A synthetic success file is never a substitute for running tests.
Mailbox login and other backend-specific adapters belong in the private bundle.

Private stdout/stderr is redirected to ephemeral files, exception details are suppressed, and no
artifact-upload step exists. Public logs disclose only generic infrastructure information and
pass/fail. All detailed files are removed at process exit; the hosted VM is then discarded.
For retained diagnostics, the private payload must explicitly upload to an authenticated **private**
destination before returning, including on failure. Otherwise detailed diagnostics are intentionally
lost. Never pipe private output through public workflow steps or upload public Actions artifacts.

This reduces accidental disclosure; a trusted payload can still make network requests. Review it
and its checksum, secrets, workflow, and main-branch permissions before approving execution.

## Local harness verification

```sh
python3 -m unittest discover -s tests -v
```

For a local private payload run, provision the same environment secrets in your shell and run
`python3 runner.py`. Missing secrets fail explicitly. Never put secret values in command arguments.
