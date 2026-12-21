# Android test lab

Generic public CI harness for running privately supplied Android tests. No application source,
package identifiers, business flows, credentials, APKs, screenshots, or internal logs belong here.

For an APK already in Firebase App Distribution, use the exact-release and pinned private-source
guest modes below. They need no local rebuild, APK re-upload, new storage bucket or `run.sh` bundle.
The older private payload mode remains optional for other approved test setups.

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
3. Choose the existing Firebase APK plus pinned Bitbucket source path below, or use the optional
   payload path: in a **private** build system, create an x86_64 Android APK with bundled JavaScript and a
   ZIP containing `run.sh` at its root, the APK, and all private tests/dependencies. No production
   account or production signing key is needed. Upload only to access-controlled private storage.
4. Configure the mode-specific Environment secrets below. The following table is only for the
   optional payload mode:

   | Secret | Value |
   | --- | --- |
   | `PRIVATE_BUNDLE_URL` | Direct HTTPS private ZIP URL; no redirects |
   | `PRIVATE_BUNDLE_SHA256` | Reviewed SHA-256 of that exact ZIP |
   | `PRIVATE_BUNDLE_TOKEN` | Optional narrowly scoped read-only bearer token |
   | `PRIVATE_TEST_ENV_JSON` | JSON object of string environment variables needed by private tests |

5. Dispatch the intended mode on the approved ref, review the requested deployment, and inspect
   its exact limited coverage. Guest mode requires explicit authorization for normal non-production
   guest creation/onboarding; it does not require an existing account or inbox.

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

## Existing Firebase APK, private tests separately

The bundle can contain only private scripts/tests instead of duplicating an APK already in
Firebase App Distribution. Configure all three additional Environment secrets together:

| Secret | Value |
| --- | --- |
| `FIREBASE_RELEASE_NAME` | Exact `projects/{projectNumber}/apps/{firebaseAppId}/releases/{releaseId}` resource |
| `FIREBASE_ACCESS_TOKEN` | Fresh short-lived Google OAuth access token for a principal with read-only App Distribution access to the selected project |
| `PRIVATE_APK_SHA256` | Independently reviewed SHA-256 of that exact APK |

An Android package name is not a Firebase App ID. Verify project, app package, release version
and build in the authorized Firebase Console first; this runner never guesses the latest release.
The token needs the `cloud-platform` OAuth scope and appropriately scoped IAM read permission;
do not use a Firebase CLI refresh token, user session token or production credential. Provision
it shortly before approving the job and remove it afterward. Workload identity federation can
replace manual short-lived token provisioning in a separately reviewed setup.

The runner uses the official [release GET API](https://firebase.google.com/docs/reference/app-distribution/rest/v1/projects.apps.releases/get),
checks the returned exact resource, and downloads its signed `binaryDownloadUri` without sending
the OAuth bearer to the download host. All downloads reject redirects and require pinned checksums.
The APK must contain x86_64 native libraries and embedded JavaScript before the private script
can run. This structural check does not establish device compatibility or staging backend identity.
The private entrypoint receives `PRIVATE_APK_PATH` and must install that file, verify its expected
staging package/version/config, authenticate through the approved test account mechanism, and
run the original private scenarios with real JUnit-derived counts. Firebase retrieval secrets are
removed from the child environment. Existing APK-in-bundle mode remains available if none of
these three secrets is set.

Private scripts still need an authorized direct HTTPS retrieval source and checksum. Reuse the
existing private CI/source artifact service with read-only credentials; no new APK storage is
required. Do not copy private scenarios into this public repository. A protected source archive
can be prepared by the existing private pipeline with `run.sh` at its root. Never disclose its
URL, account details, release identifiers, screenshots, or logs in public workflow inputs/output.

For independent APK compatibility verification, dispatch with `startup_only=true`. This mode
does not need a test bundle or test account. Supply `PRIVATE_STARTUP_CONFIG_JSON` with private
`app_id` and `ready_resource_id` strings, plus either the Firebase release/auth/checksum secrets
above or a freshly obtained signed `PRIVATE_APK_URL` and `PRIVATE_APK_SHA256`. It installs on
exactly one disposable emulator, resolves the expected package launcher, starts it and asserts
the exact expected resource ID in the UI hierarchy with a live process within 120 seconds.
Only a generic limited-coverage result is printed. This check is not a pass of any original
business scenario. Signed links expire quickly; remove them after the one-off run. The same
protected-main and approved Environment requirements apply.

To verify a reviewed PR before merging, the owner can set `PRIVATE_APPROVED_REF` to its exact
`refs/heads/...` ref in the protected Environment and restrict that Environment's deployment
branch policy to that same branch. Required review remains enabled. Without this secret the
workflow accepts only main. Remove the temporary exception after the run. User OAuth credentials
may also require `FIREBASE_QUOTA_PROJECT` naming the authorized target quota project; this header
is sent only with authenticated requests to the Firebase App Distribution API.

For an existing private Bitbucket repository, `source_check_only=true` supports a separate
retrieval/syntax check without an emulator or application execution. Store a repository-level
access token with only Repository Read in `PRIVATE_SOURCE_TOKEN`; authentication uses Bearer
headers to `api.bitbucket.org`, never an SSH key or browser session. `PRIVATE_SOURCE_MANIFEST_JSON`
contains an approved full 40-character commit and `files` entries with `url`, relative YAML
`path`, and `sha256`. Each URL must use the supported source API at that exact commit. Redirects,
foreign hosts, unsafe paths and non-YAML files are rejected. No source content or parser details
are printed or retained as public artifacts. This check is explicitly not app E2E. Original
scenario execution uses the guest mode below once normal guest creation is authorized;
source syntax checks cannot substitute for that execution.

Repository admin access is not required for the alternative personal scoped API token: create
an Atlassian Bitbucket API token with only `read:repository:bitbucket`, store it as
`PRIVATE_SOURCE_TOKEN`, and store the owning Atlassian account email as `PRIVATE_SOURCE_EMAIL`
in the same protected Environment. With email configured, the reader uses supported REST Basic
authentication for that email/token pair, only to `api.bitbucket.org`. Without email it retains
Bearer compatibility for repository access tokens. Raw and base64 credentials are never logged,
redirects are rejected, and the email/token are removed from the Maestro child environment.

With explicit authorization for normal non-production guest account creation, `guest_setup_only`
executes a real Maestro setup through the normal guest entry, optional onboarding skip, Home
and an enabled readiness control. Configure private selector strings in `PRIVATE_GUEST_CONFIG_JSON`:
`app_id`, `welcome_id`, `guest_button_id`, `onboarding_skip_id`, `home_id`, `ready_control_id`.
Readiness retries continue to check for a delayed skip control; no backend bypass is used.
`guest_originals` additionally requires the pinned source manifest and read token, retrieves those
original YAMLs and runs each selected case after normal guest setup. It restarts the app
without clearing the guest state between setup and its selected original, retains assertions/conditional branches,
and rejects zero-case, skipped, failed or absent JUnit reports. Failures do not prevent later
originals from being attempted. Public results identify scenarios only by manifest index.
Missing private source fails before guest creation in original mode. Setup-only can run independently
and must never be reported as passing the originals. Select at most one special mode per dispatch.

The workflow runs original cases as isolated fresh-guest jobs, at most three concurrently; use
`original_indices='[2,4]'` for a targeted rerun. Original order follows the protected manifest.
When explicitly enabled by `legacy_wait_compatibility` in the guest config, unsupported legacy
timed overlay holds are adapted after source checksum verification into a deadline/repeat of the
same overlay visibility assertion. Duration is preserved, subsequent assertions are untouched,
and malformed/unsupported holds fail closed. Source-only syntax checks use the same compatibility
setting. No modified private source is committed or publicly uploaded.

If retrieval reports HTTP 401, the runner cross-checks the same permitted Basic-auth request with
curl and an identity endpoint, emitting only HTTP status numbers. Credentials are passed through
an ephemeral 0600 config file, never command arguments or logs; response bodies remain private.
A repeated 401 across clients means the credential pair is rejected before file/checksum work.
The owner should verify/replace the matching Atlassian account email and unexpired Bitbucket API
token with `read:repository:bitbucket`, then update the two Environment secrets directly. Do not
broaden scopes or expose the values to diagnose it.

Run source validation first (this is not app E2E):

```sh
gh workflow run smoke.yml --ref <approved-branch> -f source_check_only=true
```

After source validation succeeds and a fresh short-lived Firebase token has been provisioned,
dispatch `-f guest_originals=true`. For source-independent guest setup use
`-f guest_setup_only=true`; for the limited launch check use `-f startup_only=true`. Review the
Environment deployment, wait for every job's final result, and remove `FIREBASE_ACCESS_TOKEN`
afterward. Report original scenario outcomes separately from setup and generic harness checks.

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

An optional private `home_readiness_compatibility` setting replaces only legacy tiny Home-marker visibility waits with the configured full-size, enabled readiness control after source checksum verification. Timeouts, feature selectors, actions and result assertions are retained; the approved source files remain unchanged.

A selected matrix original runs directly after its own fresh guest setup, preserving runtime connection readiness. The legacy multi-case mode restarts between originals; each matrix job remains isolated.

Before a costly device matrix, `apk_check_only=true` verifies exact Firebase release authentication, APK checksum, hosted ABI and embedded bundle without an emulator. It is a retrieval/integrity gate, never app E2E. Tokens must remain valid until queued jobs retrieve the release; refresh privately immediately before approving a later wave.

If Maestro fails its guest launch command and the app process is absent, the runner makes one normal resolved Android launcher attempt and reruns the unchanged Welcome/guest UI assertions. It neither clears state again nor invokes internal/authentication endpoints. A connected existing guest is never relaunched by this recovery.

Optional private `feature_prerequisites` map selected indices to normal entry/panel/close IDs. After guest readiness, the runner opens that feature, uses the normal onboarding Skip when present, closes only an enabled close control, and asserts both full Home readiness and panel absence during preparation, then attempts the selected original scenario; explicitly configured selector/timing compatibility mappings still apply. This consumes no feature fixture and bypasses no authentication endpoint.

Private `visible_success_feedback` may replace an exact legacy visibility-hook ID with anchored product-confirmation text only after auditing that both are emitted from the same accepted-operation branch. Actions, timeouts and success requirements stay intact. Locale must match the configured confirmation; source hashes are verified before ephemeral adaptation.

Configured first-use prerequisites make their own ordinary Welcome/name/Skip/Home recovery even when initial guest setup times out, because the original bootstrap can recover later. They retain the same enabled Home guard, close any already-open configured panel only when its close control is enabled, and use no extra launch, clear-state or authentication operation.

Guest/prerequisite phase failures are reported separately. The original still attempts its own authorized bootstrap, so report each phase explicitly; a passing original must not be described as a clean startup or prerequisite pass.

## Private Android Detox (automatic)

`Private Android Detox` (`.github/workflows/detox-android.yml`) runs nightly (19:00 UTC), on a
`repository_dispatch` of type `staging-build-finished` sent by the private CI after a Staging
build, and on manual dispatch. Scheduled and dispatched runs test the latest head of the private
UAT branch, resolved at run time; a manual run may pin a 40-character commit.

A `Build APKs` job builds the staging app and the Detox test APK once per run and hands them to the
shards as the `detox-apk-encrypted` artifact: AES-256 with a key derived per run from the existing
`PRIVATE_SOURCE_TOKEN` secret (HMAC of the run id), checked against the build's SHA-256 and deleted by
the report job at the end of the run (1-day retention as a backstop). No new secret is involved.
Gradle dependencies and the npm download cache are cached by a hash of the dependency files; system
images are not cached (they download from Google in well under a minute, and 15 images would crowd the
10 GB cache). NDK C/C++ compiles (React Native new architecture, Hermes, native modules) go through
ccache via CMake's `CMAKE_C_COMPILER_LAUNCHER`/`CMAKE_CXX_COMPILER_LAUNCHER` environment variables, so no
build file changes. The cache holds objects compiled from private source, so like the iOS one it is
stored AES-256 encrypted and HMAC-checked, with a key derived from `IOS_BUILD_CACHE_KEY` (HMAC with an
Android label); the job summary shows the build time and the ccache hits. A `Prune old compiler caches`
job (no secrets, the only job allowed to manage caches) then keeps only the newest compiler-cache entry
per branch, in both the Android and the iOS workflows, so the ~1 GB entries do not push the Gradle and npm
caches out.

Each shard is one case on one emulator configuration (`detox_matrix.py`, `fail-fast: false`,
`max-parallel: 10` so a daytime run never takes all 20 concurrent jobs of the free organisation plan;
the nightly run uses all 20):

| Tier | RAM | Screen (profile) | Cores |
| --- | --- | --- | --- |
| mid | 4 GB | 1080 × 2400 (`pixel_6`) | 2 |
| good | 6 GB | 1080 × 2400 (`pixel_7`) | 3 |
| strong | 8 GB | 1440 × 3120 (`pixel_7_pro`) | 3 |
| low | 2 GB | 1080 × 1920 (`pixel_2`) | 2 |

× Android 12, 13, 14, 15, 16 (API 31, 33, 34, 35, 36; `google_apis` x86_64 images) = 15 configurations.
The chat locales en-GB, ja-JP and en-US are spread as a Latin square (every API and every tier sees each
locale; five configurations per locale). One extra low-end configuration, `a29-low-en-gb` (Android 10,
API 29, 2 GB, 2 cores, en-GB), sits outside that square for late-reply checks on a 2 GB phone class
(KOI-1165). It is an x86_64 CI emulator, so it does not reproduce a Unisoc CPU. `chat-conversation`
runs on the chosen configurations, including low-end in `full` and `subset`; the other cases
(`onboarding`, `chat`, `inventory`, `outfit`) run on the three subset configurations in
every nightly, Staging and default manual run (on the reference configuration, API 35 mid en-GB, only
in `reference` mode). A nightly run is 16 + 4 × 3 = 28 shards; running the four cases on all 16
configurations as well (80 shards) would take roughly three hours at `max-parallel: 10`.

| Trigger | Configurations |
| --- | --- |
| nightly: `nightly` repository dispatch from the VPS timer at 02:00 VN (fallback: `schedule`) | `full`: all 16 for chat-conversation, the subset for the other cases |
| `repository_dispatch` after a Staging build | `subset`: API 31 good ja-JP, API 34 mid en-US, API 36 strong en-GB, API 29 low en-GB |
| manual (`workflow_dispatch`) | input `matrix`: `subset` (default), `full` or `reference` |

GitHub's own `schedule` started the nightly 12-19 hours late on 12-15 Dec, so the nightly is sent by a
systemd timer on the team's VPS (`ops/vps-nightly/`): at 02:00 Asia/Ho_Chi_Minh it posts a `nightly`
repository dispatch, which runs as `Nightly Android Detox` (full matrix, all 20 concurrent jobs, shown
as NIGHTLY on the dashboard). The `schedule` (19:17 UTC) stays as a fallback; its `Nightly gate` job
skips the run when a nightly dispatch already ran in the last 20 hours. `E2E_NIGHTLY_ENABLED=false`
turns off both.

VPS setup (once, as the user that runs daily-health): create a fine-grained personal access token for
`politetech/kihoihoi-test-lab` only, permission Contents: read and write, then

```sh
mkdir -p ~/kihoihoi-nightly ~/.config/systemd/user
install -m 700 kihoihoi-nightly.sh ~/kihoihoi-nightly/
install -m 600 /dev/null ~/.config/kihoihoi-nightly.token   # then paste the token into this file
cp kihoihoi-nightly.service kihoihoi-nightly.timer ~/.config/systemd/user/
sudo loginctl enable-linger "$USER"                          # user timers run without a login
systemctl --user daemon-reload && systemctl --user enable --now kihoihoi-nightly.timer
systemctl --user list-timers kihoihoi-nightly.timer          # next run: 02:00 +07
~/kihoihoi-nightly/kihoihoi-nightly.sh                       # optional: start one nightly now
```

The script reads the token from the 0600 file and hands it to curl on stdin (never on the command line),
retries network errors and 5xx twice, and stops on 401/403/404/422.

To change the defaults, edit `SUBSET`/`REFERENCE` in `detox_matrix.py` or the `MODE` expression of the
plan job. Each shard passes `E2E_LOCALE` (the chat language of its scenario) and `E2E_SCENARIO_SEED`
to the private tests; the emulator keeps its default system locale, because the AI answers in the
language of each message, and switching the system locale at run time (framework restart) left
`system_server` unresponsive on some emulators (run 48712016400). The run's scenario seed (input `scenario_seed`, default the run id modulo one
million) is in the report header; dispatching with the same seed replays the same scenario on every
configuration.

The `Android Detox result` job reads each
shard back by shard id (`<case>--<config>`) and fails closed on a missing shard, a failed case or shards that tested
different commits; gate on that one check. It writes a neutral job summary (case, configuration, PASS/FAIL,
attempts, duration, failing `ck-NN` step, neutral scenario id and seed, short source SHA, total run time,
an API × tier grid with per-turn reply times, plus per shard the
emulator, API level, system image, profile, ABI, runner image, CPU/RAM, KVM, boot time and an informational ping check) and
uploads `detox-android-junit` with the same data. The private tests capture ordered screenshots at
key milestones (launch, Home, chat sends/replies, inventory tabs and outfit selection/application),
typically 5–8 per passing case, plus automatic screenshots on failure. Each retry has its own
`artifacts/<case>-<attempt>/` directory. PASS screenshots are retained; no automatic test-start/end
screenshots are needed. Screenshot counts appear in the shard job summary; images stay private.
Full Detox logs and milestone/failure screenshots are
uploaded only as `detox-private-encrypted-<case>--<config>`, encrypted with
[age](https://age-encryption.org) to the public key in the repository variable
`E2E_REPORT_AGE_RECIPIENT` (classic `age1...` or post-quantum `age1pq1...`; the workflow uses a pinned, checksum-verified age v1.3.2 release binary); without that variable nothing private leaves the runner, and with it a failed encryption fails the shard and is written to the job summary. Decrypt with
`age -d -i <private key file> detox-private.tar.gz.age | tar xz`.

Network hiccups outside the app are retried before they can fail a case: the private source fetch
(three tries per credential form), `npm ci` (npm fetch retries plus up to three tries on network
errors), the Gradle build (built once per run, longer per-request Gradle retries, and up to three
builds when the log shows a dependency download failure such as a Maven Central HTTP 429; tries 1 and
3 resolve Maven Central through Google's public mirror of it, try 2 directly) and the
test-account session link (three tries on timeouts, 429 and 5xx; otherwise the attempt runs as a
guest). The emulator uses fixed public DNS resolvers, and the report shows its ping and DNS checks
separately.

Before any case runs, the emulator must resolve a public name. If it cannot after 30 s, Wi-Fi and
mobile data are restarted once and DNS gets another 60 s; still no DNS marks every case `EMULATOR`
(`emu-network`, ignored) without running it. Every case gets a class in the report and JUnit:
`PASS`, `PASS (retried)` (FLAKY), `TEST` (the private test failed at a ck step; JUnit failure),
`INFRA` (the runner lost it: `infra-source`, `infra-deps`, `infra-build`, `infra-apk`, `infra-launch`;
JUnit error), `EMULATOR` (ignored, see below) or `MISSING`. An attempt that never reached a ck step and
failed on install or the Detox connection is INFRA and earns one extra attempt. INFRA still fails the run (fail closed), but is counted apart from test failures. Every
attempt is capped (30 min for `chat-conversation`, 20 min for the other cases, about twice the longest
attempt seen), so a Detox run that hangs after the app died no longer holds the whole run until the
110-min job timeout (run 49519481758). A capped attempt is classified like an unfinished one: a test
failure when its log already shows a ck failure, an app death or a Jest timeout, else `emulator
timeout`. The
`detox-android-report` artifact holds the same neutral table as JSON.

#### App errors in Sentry

The app under test is the staging release build, so it reports to Sentry under environment `staging`
when the build configuration has `SENTRY_DSN` set and `ENVIRONMENT=staging`. The build job checks
both and prints only `set`/`empty` and the environment name (`production`, `staging`, `qa` or
`other`); a build that does not report is flagged with a warning and in the report. ANR detection
stays on (the app does not turn off native crash handling); an ANR is sent on the app's next start.

E2E builds append `E2E_RUN_ID=<Actions run id>` to the build configuration. When the app source reads it,
every event of the run carries the tags `e2e:true` and `e2e_run:<run id>`; the report notes whether the
build's source did (`sentry_e2e_tags`). For every shard that did not pass first time, the job summary
and the dashboard's case card give the shard's UTC window and a Sentry search of neutral tags, e.g.
`environment:staging e2e_run:<run id> device:sdk_gphone64_x86_64 os:"Android 14"` (`device` is the
emulator model, `os` the Android version). Testers never run an emulator build with these tags, so
`e2e:true` (or `!e2e:true`) separates E2E events from tester events on the same staging release.
No DSN, event or log content reaches this repository.

Before each attempt the cases job names the emulator `e2e:<shard>:<attempt>` (Settings
`device_name` and `bluetooth_name`). When the app source reads it (`sentry_e2e_shard=yes`), every event
also carries `e2e_shard` and `e2e_attempt`, and the report's search adds `e2e_shard:<shard>`, which is
exact even when shards on the same Android version run at the same time.

Sentry uploads a native crash, an ANR or an app-exit report only on the app's next start, and the next
attempt reinstalls the app. So after an attempt in which the app died (process gone or a crash in the
crash buffer), and only when the build reports to Sentry, the job starts the app once more for 20 s
before going on. This runs after the attempt is classified and changes no result. On staging and QA
the app also reports `connection_drop` (unexpected voice transport drop) and `text_send_failed` (a typed
message the transport rejected), so `DISCONNECTED` and `SEND-FAILED` turns have their own events.

JS stack traces are not symbolicated: the build sets `SENTRY_DISABLE_AUTO_UPLOAD=true` because the
repository has no Sentry upload token. The Detox build is not minified (R8 off), so Java frames are
readable as they are.

#### Emulator losses are ignored (`EMULATOR`)

A case lost to the emulator or the CI host is `EMULATOR` (shown as IGNORED, grey): it does not turn
the shard job or the run red, it is not counted as a failure, and it is left out of the pass rate,
which is `passed / (passed + test failures)`; the ignored count is shown next to it and every ignored
shard is listed with its reason in the run summary (JUnit `skipped`). A run in which every shard was
ignored still fails, since nothing was tested. The rules are fixed and read only neutral evidence;
whenever a rule does not clearly hold, the attempt stays a test failure. Each failed attempt is
classified on the runner by `detox_attempt.py` (unit-tested in `tests/test_detox_attempt.py`); the
case is `FAIL` when any attempt failed as a test, else `INFRA` when any was lost to the runner, else
`EMULATOR`. Attempts lost to the emulator earn the same single extra attempt as INFRA ones.

| Step | Rule (all conditions) |
| --- | --- |
| `emu-device` | Before or after the attempt `adb get-state` is not `device` or `sys.boot_completed` is not 1 (emulator offline, dead or rebooting). |
| `emu-boot` | The emulator step failed before any case line was written (the emulator never booted or adb never saw it). |
| `emu-network` | The emulator still has no DNS after the network gate (30 s, Wi-Fi/data restart, 60 s); cases not run. |
| `emu-timeout` | The job hit its timeout while a case was running, no attempt of that case had failed as a test, and the Detox log of the attempt that was still running shows no ck failure, app death (lost app connection, crash, JavaScript exception) or Detox test timeout (Jest can hang after the app died). |
| `emu-system-anr` | An `am_anr` event for a process other than the app during the attempt, no `am_anr` for the app, the app process alive, an empty crash buffer, and the attempt failed before reaching any ck step. |
| `emu-anr` | The attempt failed at the send step of a conversation turn (`[turn] n=N status=send-failed s=S`, label `ck-8N1`); Detox reported `Application nonresponsiveness detected!` between S + 30 s before that turn ended and its end, with the main thread in `HardwareRenderer.nSyncAndDrawFrame` or `nSetStopped` (the software-GPU emulator ran out of CPU while drawing); the AVD has at most 2 cores (mid and low); the app process is alive, the crash buffer is empty, the device log (logcat) has no `JavascriptException`, `FATAL EXCEPTION`, `createHeadLookAtState` or death of the app process, and the Detox log has no crash or lost app connection. |

Never ignored, always `FAIL`: the app process died or crashed (including an API 31 render ANR followed
by app death), any JavaScript exception, a lost Detox connection to the app, a staging AI reply that
never came (`ck-8N2`), a dropped connection (`ck-8N3`), an empty or unreadable reply, any other ck
assertion, a send failure without a render ANR in the send window or on an emulator with more than two
cores, and a Detox test timeout. INFRA keeps its meaning for the source fetch, dependency download,
build, APK hand-over and launch (install or Detox-server connection) and still fails the run.

Repository variable `E2E_NIGHTLY_ENABLED=false` turns the nightly run off (unset or any other value
keeps it on); Staging-triggered and manual runs are unaffected.

### Chat conversation case

`chat-conversation` (private test) keeps one chat session open through the five messages of a chat
scenario written like a real user: greeting and small talk, a long multi-sentence story about the day,
a request for advice, a feeling, a turn that refers back to an earlier one, and emoji, in en-GB, ja-JP
or en-US (British and American spelling and vocabulary kept apart). The test account is a dedicated
one, so messages carry no test marker. The AI answers in the language of each message; whether each
reply is in the script of the sent message (kana/kanji or Latin) is reported as an informational
`reply_script` count, never a failure.
Each turn waits for the companion's complete, non-empty reply (its text stops growing for 5 s) before
the next send. The Lost Connection overlay or a disabled input during a turn, no reply within 120 s,
or an empty reply fails the case at that turn with `ck-8N1` (send), `ck-8N2` (no reply),
`ck-8N3` (connection dropped), `ck-8N4` (empty), `ck-8N5` (reply unreadable by the test),
N = turn 1–5. The report and dashboard show each turn's reply time in seconds and the turns passed;
message and reply text stay in the encrypted bundle only. Reply time is measured from the confirmed
send. App popups that open over Chat (such as the video-call suggestion) are closed during a turn; the
Lost Connection overlay never is. Every attempt of this case uses a test account (a guest's first
message opens onboarding instead).

### Pit-wall dashboard

`Detox dashboard` (`.github/workflows/detox-dashboard.yml`) rebuilds a static page from scratch after
every Detox run, daily and on demand, from the neutral public results of the last 30 runs. The page is
a one-screen cockpit (no scrolling at 1920 × 1080 or 1440 × 900; phones scroll): master lamp of the
latest run with time, trigger, pass rate and source; the 15-configuration grid plus the low-end cell (latest known result
per configuration, locale, reply seconds per turn); chat reply-time gauges per turn (p50 arc, p95 tick,
failures per turn, per-locale p50/p95); the last incident (ck step, class, configuration) and the
ones before it; the single-configuration cases; and a trend strip of the last runs (lamp per run,
pass-rate line, retried, INFRA and ignored bars). The pass rate excludes INFRA, MISSING and ignored
(`EMULATOR`, grey) shards; the ignored count is shown next to it. The DATA switch opens the full tables (per shard, history
grid, runs, conversation turns, emulator facts) on the same page. It uses no secrets and holds no
app data. Every build uploads it as the `detox-dashboard` artifact (download and open `index.html`).

To publish it on GitHub Pages (owner, once): Settings → Pages → Build and deployment → Source:
**GitHub Actions**; then add the repository variable `E2E_DASHBOARD_PAGES=true` and run
`Detox dashboard` from `main`. The page is public like the rest of this repository.

Automatic runs need the `private-smoke` environment to allow the default branch and to run
without a manual approval; otherwise they are rejected or wait for review.

## Private iOS Detox

`.github/workflows/detox-ios.yml` runs the same private Detox cases on the iOS Simulator of a free
GitHub-hosted macOS runner (`macos-15`, Apple silicon, 3 CPUs, 7 GB). It runs next to the Android workflow: on the
same `staging-build-finished` repository dispatch after a Staging build (latest UAT head), and whenever
the Android workflow is dispatched by hand with `with_ios` on (the default), which starts it on the same
`source_commit` with `onboarding chat`. It is not part of the nightly run. It can also be dispatched on
its own (`source_commit`, `cases`, default `onboarding chat`, and `ios_version`, default `18.6`). A push
to `ci/detox-android` that changes the file and has `[detox-ios]` in the head commit message also runs
it. One job fetches the private source, builds the app's Release-Staging configuration for the
simulator without code signing (the app's own `ios.sim.staging` Detox configuration), boots one fresh
simulator (the requested iOS runtime and the newest iPhone Pro it supports) and runs the cases with up
to two attempts each (chat: three). Onboarding runs as a fresh guest; the other cases use a fresh test
account on attempts 1 and 3 and a fresh guest on attempt 2, as on Android.

The runner has no GPU and no audio hardware. E2E builds on the simulator (the build's `E2E_RUN_ID`)
therefore skip Filament's 3D rendering and keep WebRTC off the audio unit; both are app-side switches
that are off in every other build. Voice connection, chat and the screens around the companion still
run.

Build time, all free: the simulator is created early but booted only after the build (a booted
simulator made the build 2-3x slower), the E2E app is built without optimization, dSYM or index store,
and C/C++/Objective-C compiles go through ccache kept in the Actions cache. A build went from 87 min to
33 min without the cache and 9 min with it. The cache holds objects compiled from private source, so it
is stored AES-256 encrypted and HMAC-checked with the `IOS_BUILD_CACHE_KEY` environment secret; without
that secret the build runs without ccache.

Secrets in `private-smoke`: `PRIVATE_IOS_GOOGLE_SERVICE_INFO_PLIST_B64` (base64 of the staging
`GoogleService-Info.plist`) and `IOS_BUILD_CACHE_KEY` (random, for the compiler cache). The simulator
build gets an empty entitlements file. The job summary shows the runner, Xcode, simulator and iOS
versions, the install, build and boot times, the ccache hits, and per case the result, attempts,
seconds, `ck-NN` step and mode. Logs and screenshots leave the runner only in the age-encrypted
`detox-ios-private-encrypted` artifact, trimmed first to the Detox logs, screenshots, the app's own
device-log lines and the build errors (tens of MB instead of ~800 MB). The app never leaves the
runner. After an attempt in which the app died, the app is started once for 20 s so Sentry can send
the crash report. The `Verdict` step fails the job when a case did not pass; the steps before it always
run, so the report and the encrypted logs exist either way.

Each run also uploads `detox-ios-report` (public, neutral: case, status, attempts, seconds, `ck-NN` step,
mode, the 8-character source and the simulator, Xcode, build, boot and ccache figures). The dashboard
reads it back after every iOS run and shows an iOS Simulator panel below the Android cockpit (`#ios`):
the latest result per case, then one row per recent run. iOS runs stay out of the Android pass rates.
