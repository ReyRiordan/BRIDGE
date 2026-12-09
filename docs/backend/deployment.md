# Deployment

How BRIDGE gets to AWS: the environment topology, what deploys from where, and the runbook. Companion to `amplify/backend.ts`; the voice runtime's own internals are in `voice-kit/03-infrastructure.md` and its failure modes in `voice-kit/05-gotchas.md`.

## Target account

| | |
|---|---|
| AWS profile | `compass-test` → account **893361712219**, region **us-east-1** |
| GitHub repo for Hosting | `ReyRiordan/BRIDGE` |
| Bootstrap | CDK-bootstrapped ✓ |

## Quick reference: backend redeploy

Amplify app id: **`d8vcc5ya6qjw1`**. To redeploy the `main` branch backend, run from the repo root (`ampx` resolves `amplify/backend.ts` from the working directory) with Docker running:

```bash
CI=1 AWS_PROFILE=compass-test npx ampx pipeline-deploy --app-id d8vcc5ya6qjw1 --branch main
```

## Topology

One real environment: the **`main` branch stack**, served at https://main.d8vcc5ya6qjw1.amplifyapp.com/. A sandbox is used only to shake out the first deploy and is deleted afterwards, so exactly one AgentCore runtime is ever billed.

```
Amplify Hosting (web/dist)  ──fetch──>  Lambda Function URL  ──invoke_agent_runtime──>  AgentCore runtime
        ▲ built from amplify.yml            ▲ api/main.py (FastAPI + LWA container)  ▲ runtime/Dockerfile.voice, managed PUBLIC network
        │                                   └── amplify_outputs.json custom.apiUrl
        └── frontend only (no Docker in the build image)
```

**Backend deploys always run from a local machine.** Amplify Hosting's build images have no Docker, and both image assets — the AgentCore runtime and the API Lambda — need it. Hosting therefore builds the SPA only (`amplify.yml` has no `backend` phase); the branch backend goes up via `ampx pipeline-deploy` run locally.

**API exposure** is a Lambda **Function URL** with `authType: NONE` — no API Gateway, since there are no auth, throttling, or custom-domain needs while auth is out of scope. The URL is configured with **no CORS block**: FastAPI's `CORSMiddleware` in `api/main.py` owns CORS, and configuring both duplicates the response headers, which browsers reject.

**Session records** live in the stack's `BridgeSessions` DynamoDB table (see the next section).

**SPA → API wiring.** `backend.addOutput({ custom: { apiUrl } })` puts the Function URL into `amplify_outputs.json`. A sandbox writes that file locally; the Hosting build fetches it with `npx ampx generate outputs` and copies it into `web/public/`, so the SPA can `fetch('/amplify_outputs.json')` at runtime. Neither copy is committed.

## Secrets

The three provider API keys (`OPENROUTER_API_KEY`, `TOGETHER_API_KEY`, `INWORLD_API_KEY`, listed in `SECRET_NAMES`) live in SSM Parameter Store and are resolved by the runtime at cold start via `SECRETS_FROM_SSM` / `SECRETS_SSM_PREFIXES` — never as plain-text env values. `backend.ts` derives the prefixes from the backend identifier with `ParameterPathConversions`, covering both the branch/sandbox-scoped path and the app-shared one.

Of those three only `INWORLD_API_KEY` is load-bearing today. STT and both LLM agents run on AWS (Transcribe and Bedrock, signed with the execution role, IAM granted in `amplify/voice-runtime.ts`), so they need no secret at all — Bedrock needs only `AWS_BEDROCK_BASE_URL` (a public endpoint carried as plain env config) and the matching `AWS_BEDROCK_SIGV4_SERVICE`. The OpenRouter and Together keys stay listed so falling back to those providers is an env change alone.

```bash
npx ampx sandbox secret set OPENROUTER_API_KEY --profile compass-test   # ×3
```

For the branch, set the same three in the Amplify console under App settings → Secrets.

### The results-page password

`BRIDGE_ADMIN_PASSWORD` (`API_SECRET_NAMES`) is the API Lambda's one secret: the shared password the blinded researchers enter at `/#/results`. It unlocks only de-identified aggregates, never a NetID or a transcript ([`README.md`](README.md#results-api)), so holding it grants no access to identified data. The Lambda gets `SECRETS_FROM_SSM=BRIDGE_ADMIN_PASSWORD` with the same prefixes as the runtime and `ssm:GetParameter` on them. Unset, login answers 503 `admin not configured`. Generate a long random value, set it, and share it out of band:

```bash
python -c "import secrets;print(secrets.token_urlsafe(18))" \
  | npx ampx sandbox secret set BRIDGE_ADMIN_PASSWORD --profile compass-test
```

For the branch, set it in the Amplify console under App settings → Secrets. **Rotate** by setting a new value and forcing a cold start (an API redeploy, or any configuration change to the API function). The token signature is keyed by the password, so every outstanding token stops working at the same moment.

> Never put `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` in the runtime environment — they shadow the task role for every boto3 client in the container (gotcha #1).

## Session records table

`BridgeSessions` (`amplify/backend.ts`) holds one item per case played. The schema and write points are in [`README.md`](README.md#session-records).

| | |
|---|---|
| Key | partition `session_id` (string) |
| GSI | `by_created`: partition `kind` (always `"session"`), sort `created_at`, `INCLUDE` projection of `SESSION_SUMMARY_ATTRIBUTES` (`amplify/constants.ts`). Only the concurrency cap reads it now |
| Billing | on-demand |
| Backups | point-in-time recovery on |
| Removal | `RETAIN`: deleting the stack or a bad deploy never deletes study data. A torn-down stack leaves its table behind, to be deleted by hand once it is no longer needed |
| Per backend | yes: sandbox and main each get their own table (CDK-generated name), so test runs never mix with real data |
| Env | `SESSIONS_TABLE` (the generated name) on the API Lambda and the runtime |
| IAM | API Lambda: `PutItem`, `Query` (the cap, on the index) and `Scan` (the results page's aggregates) on the table and index ARNs. Runtime role: `UpdateItem` on the table ARN only |

Retention is indefinite, with no TTL. **This table is the only place identified data can be read**: NetIDs and transcripts reach no endpoint, so the study owner reads them here with AWS credentials. The results page is read-only by design (a shared password plus a delete button risks destroying study data), so removing a student's data is also done by hand, on request:

```bash
TABLE=$(aws dynamodb list-tables --profile compass-test --query 'TableNames[?contains(@, `BridgeSessions`)]' --output text)
aws dynamodb describe-table --table-name "$TABLE" --profile compass-test --query 'Table.GlobalSecondaryIndexes[].IndexName'
aws dynamodb describe-continuous-backups --table-name "$TABLE" --profile compass-test   # PITR ENABLED
aws dynamodb get-item --table-name "$TABLE" --key '{"session_id":{"S":"<id>"}}' --profile compass-test
# A student's sessions (the GSI carries netid; filter client-side):
aws dynamodb query --table-name "$TABLE" --index-name by_created \
  --key-condition-expression '#k = :k' --filter-expression 'netid = :n' \
  --expression-attribute-names '{"#k":"kind"}' \
  --expression-attribute-values '{":k":{"S":"session"},":n":{"S":"abc123"}}' \
  --projection-expression session_id --profile compass-test
aws dynamodb delete-item --table-name "$TABLE" --key '{"session_id":{"S":"<id>"}}' --profile compass-test
```

`cloud_voice_probe.py` creates a real item on every run, under NetID `probe`; `load_test.py` creates one per session under NetID `loadtest`, and its `purge` deletes them ([Load test](#load-test)).

## Runbook

Order matters at steps 5 → 6 → 7.

1. **Pre-deploy gate** — both images build and answer:
   ```bash
   docker build --platform linux/arm64 -f runtime/Dockerfile.voice -t bridge-voice .
   docker run --rm -p 8080:8080 bridge-voice   # then: curl localhost:8080/ping

   docker build --platform linux/arm64 -f api/Dockerfile.api -t bridge-api .
   docker run --rm -p 8000:8000 -e ALLOWED_ORIGINS=http://localhost:5173 bridge-api
   curl -s localhost:8000/health     # {"status":"ok","scenario_loaded":true}
   curl -s localhost:8000/scenarios
   ```
   The API image installs the kit with `--no-deps`, so an undeclared import surfaces
   only at container start — which is exactly what the `docker run` above catches.
2. **Sandbox** — `npx ampx sandbox --profile compass-test`. Confirm the AgentCore runtime reaches **READY**.
3. **Secrets** — `ampx sandbox secret set` ×3 (above). The command prompts on a TTY and rejects an empty value, so in a non-interactive shell pipe the value in instead: `printf '%s' "$KEY" | npx ampx sandbox secret set NAME --profile compass-test`.
4. **Verify** —
   - `aws lambda get-function-configuration` shows `VOICE_RUNTIME_ARN`, `KVS_CHANNEL_PREFIX` and `KVS_CHANNEL_COUNT` (`128`).
   - `curl <fnUrl>/health` returns `{"status":"ok","scenario_loaded":true}` (this is the proof that `resources/` really is in the image).
   - `aws ssm describe-parameters` lists the three keys and `BRIDGE_ADMIN_PASSWORD` under the first `SECRETS_SSM_PREFIXES` path.
   - `curl -s -o /dev/null -w '%{http_code}' $API/admin/stats` answers `401`, and the password signs in at `/#/results`.
   - `aws bedrock-agentcore invoke-agent-runtime` with a **fresh** `runtimeSessionId` (containers are pinned per session — reusing one gets you a warm container from before the secrets existed) triggers a cold start. CloudWatch should show "Application startup complete" and no `UnrecognizedClientException` / `None`-key errors.
   - `_export_ssm_secrets()` logs nothing on success and swallows `ParameterNotFound`, so there is no positive log line to grep for. What the clean start *does* prove is that the read did not raise: it runs at import time (`config.py`), so an `AccessDenied` would stop the container before it ever served `/ping`. Confirm the grant itself with `aws iam simulate-principal-policy --action-names ssm:GetParameter` against the runtime role, including a negative control outside the prefix (expect `implicitDeny`).
5. **Hosting** — in the Amplify console create the app against the GitHub repo's `main`, build spec from the root `amplify.yml`, frontend-only. Leave **"my app is a monorepo" unchecked**: the build spec handles `web/` itself via `npm --prefix`, and that option expects the different `applications:`/`appRoot` format.

   The app also needs an **IAM service role**, or the build runs as Amplify's own service account and `ampx generate outputs` fails with `AccessDenied` on `cloudformation:GetTemplateSummary` — the giveaway is that the account id in that error is AWS's, not yours. Hosting here only *reads* backend outputs, so a minimal role is enough:

   ```bash
   aws iam create-role --role-name BridgeAmplifyServiceRole \
     --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"amplify.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
   # inline policy — cloudformation:DescribeStacks/GetTemplateSummary/ListStackResources/DescribeStackResources
   #   on stack/amplify-<appId>-*/*, plus amplify:GetApp/GetBranch/ListBranches on apps/<appId>*
   aws amplify update-app --app-id <appId> \
     --iam-service-role-arn arn:aws:iam::<account>:role/BridgeAmplifyServiceRole
   ```

   AWS's docs name the managed `AmplifyBackendDeployFullAccess`, which is not available in every account; the only managed alternative here, `AdministratorAccess-Amplify`, is far broader than a frontend-only build warrants. Widen the role only if Hosting is ever made to deploy backends.
6. **Branch backend** — `CI=1 AWS_PROFILE=compass-test npx ampx pipeline-deploy --app-id <appId> --branch main`. Note `pipeline-deploy` takes **no `--profile` flag** (it is built for CI and reads credentials from the environment) — pass the profile as `AWS_PROFILE`. Must precede the first Hosting build, since `ampx generate outputs` needs a backend to read.
7. **End to end** — trigger the Hosting build, open the SPA, and `fetch` `<apiUrl>/health` from the browser console: that proves reachability *and* CORS. Hosting origins are deterministic (`https://<branch>.<appId>.amplifyapp.com`), so `ALLOWED_ORIGINS` can be set the moment the app id is known — no need to wait for the first build and redeploy afterwards. Custom domains and preview branches are extra origins and must be added explicitly.
8. **Tear down the sandbox** — `npx ampx sandbox delete --profile compass-test`. The branch stack is the single remaining environment.

## Capacity

BRIDGE runs as an **async assignment**: students play on their own schedule, so concurrency is low (a deadline-night rush of ~35 starts/hour is 3–4 sessions at once). The site is **capped at 50 simultaneous sessions** ([Concurrent-session cap](#concurrent-session-cap)), a safety net well inside the live provider limits.

**Load model.** Each session makes roughly one student turn every ~15 s and lasts ~6 minutes with connecting. With starts spread out, turns arrive at random, so a limit of *L* concurrent slots used at *u* per session holds until the Poisson tail of *N·u* over *L* matters. At ~0.5 % of the time over the limit (retries absorb the rest), that is ~110 sessions on Transcribe's 25 streams (*u* ≈ 0.13: one ~2 s stream per 15 s, an estimate) and ~100 on Inworld Creator's 10 generations (*u* ≈ 0.044, measured at 25 sessions). A class pressing Start together aligns turns and roughly halves both, which is why the cap is 50 and not 100. The account quotas below were requested for the original sizing, a synchronized class of 300 (20 turns/s, 30 starts/s); the cap does not depend on them.

**Account quotas** (us-east-1, account 893361712219). Raises were requested on estimates, ahead of measurement. The 25-session load test then measured a peak of ~237k tokens/min, which projects to ~4.3M at 300 sessions with 1.5× headroom: inside the 15M requested (see [Load test](#load-test)). Every LLM call carries an output-token cap (`LLM_MAX_TOKENS` / `REFEREE_MAX_TOKENS`), because Bedrock reserves the cap against TPM at request start (`voice-kit/05-gotchas.md` #41). Throttles on the turn path are retried (`voice-kit/02-configuration.md#retries`).

| Quota | Service / code | Default | Requested | Why |
|---|---|---|---|---|
| Transcribe concurrent streams (HTTP/2 + WebSocket) | `transcribe` / `L-0599F82B` | 25 | 300 | One stream per student utterance (`STTProcessor`, `voice_kit/processors.py`): ~40 concurrent at 20 turns/s × ~2 s, doubled for the burst, plus headroom. The raise is free. |
| Transcribe `StartStreamTranscription` TPS | `transcribe` / `L-2B06FDCC` | 25 | 50 | ~20/s steady state, more in the burst |
| Bedrock GPT-6 Luna cross-region tokens/min (`us.` profile) | `bedrock` / `L-AB39D760` | 4M | 15M | Referee + patient run on every turn at ~6–10k tokens, so ~5–12M tokens/min before the max-tokens reservation |
| AgentCore new session creation rate | `bedrock-agentcore` / `L-8EE2AEA2` | 25/s | 50/s | 30/s in the start-up spike |

Already sufficient, so not raised: AgentCore active session workloads (5000, `L-3E5722B2`), Lambda concurrent executions (1000), and DynamoDB on-demand. The `by_created` GSI's constant partition takes ~60 writes/s at 300 sessions, against a 1000 WCU per-partition ceiling.

Check the live values and the request status:

```bash
for q in "transcribe L-0599F82B" "transcribe L-2B06FDCC" "bedrock L-AB39D760" "bedrock-agentcore L-8EE2AEA2"; do
  set -- $q   # word-splits in bash, not zsh: run the loop under bash
  aws service-quotas get-service-quota --service-code $1 --quota-code $2 \
    --region us-east-1 --profile compass-test --query "Quota.[QuotaName,Value]" --output text
done
aws service-quotas list-requested-service-quota-change-history --region us-east-1 --profile compass-test \
  --query "RequestedQuotas[].[ServiceCode,QuotaCode,DesiredValue,Status]" --output table
```

**Fixed limits.** AWS will not raise the per-signaling-channel KVS limits: 50 concurrent TURN allocations (`L-AB63770C`) and 5 TPS on each of `DescribeSignalingChannel`, `GetSignalingChannelEndpoint` and `GetIceServerConfig`. A single channel would cap the stack far below 300, so the stack provisions a pool of `KVS_CHANNEL_COUNT` = 128 channels and every ICE fetch picks one at random ([`voice-kit/03-infrastructure.md`](voice-kit/03-infrastructure.md#kvs-signaling-channel-pool)). The arithmetic is in gotcha #40 of [`voice-kit/05-gotchas.md`](voice-kit/05-gotchas.md).

**TTS: Inworld TTS-2 Flash, on the Creator plan.** Inworld limits concurrent generations by plan, not characters (there is no per-second TTS limit), and each plan's fee comes back as the same amount of usage credit:

| Plan | Concurrent generations | Fee |
|---|---|---|
| On-Demand | 5 | — |
| **Creator** | **10** | $25/mo |
| Builder | 50 | $100/mo |
| Developer | 150 | $300/mo |
| Growth | 500 | $1.5k/mo |

A reply holds a slot only while it is generated. At 25 sessions, generations averaged ~1.1 in flight with a peak of 8 (about 1 reply/s × ~1.1 s each); the peak included stalled calls (below) that were not holding a slot. Text-mode sessions use TTS too (the patient still speaks), so both modes count toward the cap. Over the plan's limit Inworld serves requests best-effort: some get an immediate 429 (measured on On-Demand: exactly 6 concurrent succeed, the rest 429). The runtime retries a 429 three times with jittered backoff (≤ 2 s), so a short burst over the limit costs latency, and a sustained one ends in a failed reply. Creator's 10 fit ~100 random-arrival sessions and ~40 aligned ones, which with Transcribe's 25 streams sets the cap at 50. A class run is ~900k characters (~$9 at Creator's $10 per 1M Flash characters), inside the $25 credit. An upgrade starts a new billing cycle immediately; a cancellation takes effect at the end of the period. To run a synchronized live class instead, move to Builder and raise the cap (below). The plan is a billing change on the owner's Inworld account, not something deployed from here.

### Concurrent-session cap

`POST /sessions` refuses a new session with **503 `{"detail": {"code": "SITE_FULL", ...}}`** while `MAX_ACTIVE_SESSIONS` sessions are live, and writes nothing. The SPA shows the capacity message with a manual Retry (`../frontend/voice-integration.md`).

- **What counts:** every session (Voice and Text) with `created_at` in the last `ACTIVE_SESSION_WINDOW_S` seconds and `status` still `started` or `active`. A finished game (`success`, `fail`, `abandoned`) frees its slot at once; a tab closed without `/end` stops counting when the window passes. One `Query` on the `by_created` index with `Select=COUNT` (`count_active` in `api/session_store.py`); `status` is already projected.
- **Config:** `SESSION_CAP` in `amplify/constants.ts` (50 sessions, 420 s: the 300 s time limit plus connect time and `GAME_GRACE_SECONDS`, with margin), passed to the API Lambda as `MAX_ACTIVE_SESSIONS` / `ACTIVE_SESSION_WINDOW_S`. Unset means uncapped (local dev, tests). Change it in `constants.ts` and redeploy.
- **No exemptions:** the `loadtest` and `probe` NetIDs obey the cap like students; the cloud probe failing on a full site is a true signal.
- **Fail open:** a failed count is logged (`session cap check failed`) and the session is created. Count-then-put is not atomic, so a simultaneous burst can overshoot by a few.
- **Seeing it hit:** `session cap reached: <n> live, cap <c>` warnings in the API Lambda log group, and an email ([Cap alerts](#cap-alerts)).
- **When to raise it:** to ~75 once the Transcribe raise (`L-0599F82B` ≥ 300) lands; beyond ~100 only with Inworld Builder and a load test at the new level.

#### Cap alerts

Two CloudWatch alarms watch the API Lambda's log group through metric filters (`CAP_ALARMS` in `amplify/constants.ts`, wired in `backend.ts`): **`SessionCapReached`** on `session cap reached` and **`SessionCapCheckFailed`** on `session cap check failed` (the cap is not being enforced). Each fires on one matching line in a 5-minute period and returns to OK on the first quiet one. Both notify the stack's `BridgeAlerts` SNS topic on ALARM and on OK, so a burst of refusals sends one email when it starts and one when it ends. Metrics are in the `BRIDGE` namespace, suffixed with the branch name.

The email subscription is **not** in the stack, because the repo is public. Add it once per backend with the CLI; AWS sends a confirmation email, and nothing is delivered until its link is clicked:

```bash
TOPIC=$(aws sns list-topics --region us-east-1 --profile compass-test \
  --query "Topics[?contains(TopicArn,'main-branch') && contains(TopicArn,'BridgeAlerts')].TopicArn" --output text)
aws sns subscribe --topic-arn "$TOPIC" --protocol email --notification-endpoint <address> \
  --region us-east-1 --profile compass-test
aws sns list-subscriptions-by-topic --topic-arn "$TOPIC" --region us-east-1 --profile compass-test   # not PendingConfirmation
```

Test the path end to end with a forced state, which sends a real email and resets on the next evaluation:

```bash
ALARM=$(aws cloudwatch describe-alarms --alarm-name-prefix amplify-d8vcc5ya6qjw1-main --region us-east-1 --profile compass-test \
  --query "MetricAlarms[?contains(AlarmName,'SessionCapReached')].AlarmName" --output text)
aws cloudwatch set-alarm-state --alarm-name "$ALARM" --state-value ALARM --state-reason "test" \
  --region us-east-1 --profile compass-test
```

### Load test

`scripts/load_test.py` drives real Voice-mode sessions against the deployed stack, to show it holds a class starting together. Each client is an aiortc peer that does what a student's browser does: `POST /sessions` (NetID `loadtest`, `mode: voice`), `/start`, an offer over the KVS relay, then a recorded student line every 15 s ± 3 s with silence in between, until `game_over` or 330 s, and `/end` in a `finally`. That exercises every limited path: TURN, Transcribe, both Bedrock agents, Inworld and DynamoDB. Each session is billable (AgentCore, Transcribe, Bedrock, Inworld, KVS), like a real student's.

The lines are committed WAVs, `scripts/loadtest_audio/<scenario_id>/*.wav` (16 kHz mono), synthesized once with Polly from each folder's `lines.json`: four helpful lines written from the scenario's action descriptions, so the referee scores them and games progress, and two neutral ones. Change a `lines.json`, then run `python scripts/loadtest_audio/generate.py` (it only writes missing WAVs; `--force` rewrites them all).

```bash
python scripts/load_test.py run --api-base $API --sessions N --ramp-seconds S \
  [--scenario ID] [--processes P] [--seed K] [--out DIR]
python scripts/load_test.py summary DIR       # re-print a run's summary
python scripts/load_test.py purge             # delete the netid=loadtest records (compass-test)
```

`run` spreads the N start times uniformly over S seconds and shards the clients round-robin over P worker processes (default: one per CPU), each one asyncio loop. A random scenario per session unless `--scenario` is set. It writes `turns.csv` and `sessions.csv` (default `loadtest-results/<UTC stamp>-n<N>/`, gitignored) and prints the summary:

| Measure | Definition |
|---|---|
| Reply latency (per turn) | End of the played line → the first inbound audio frame above RMS 300 that follows ≥ 0.6 s of silence |
| Text latency (per turn) | End of the played line → the patient's `transcript_update` |
| Per session | ICE outcome and time to connect, the HTTP status of every control-plane call, `game_over` status and reason, what ended it (`game_over`, `cap`, `error`), error kinds |

Replies are matched to turns first in, first out. A turn played after the game-ending turn gets no reply (the patient LLM is gated off once the game is over), so the summary counts unanswered turns separately from errors.

**Where it runs.** One session runs from a laptop. For 25 and up, use one temporary EC2 instance, started for the run and terminated afterwards: one Python process can't drive 300 peers, and a laptop uplink can't carry them. A c7i.4xlarge (16 vCPU) on Amazon Linux 2023, reached through SSM Session Manager (no SSH key, no inbound port). The clients only call the public Function URL, so the instance profile carries `AmazonSSMManagedInstanceCore` and nothing else.

```bash
export AWS_PROFILE=compass-test AWS_REGION=us-east-1
# One time: the SSM-only role and instance profile
aws iam create-role --role-name BridgeLoadTestSSM --assume-role-policy-document \
  '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
aws iam attach-role-policy --role-name BridgeLoadTestSSM \
  --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
aws iam create-instance-profile --instance-profile-name BridgeLoadTestSSM
aws iam add-role-to-instance-profile --instance-profile-name BridgeLoadTestSSM --role-name BridgeLoadTestSSM

# Per test day: launch (default VPC, public IP; the default security group allows all egress)
AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
  --query Parameter.Value --output text)
aws ec2 run-instances --image-id "$AMI" --instance-type c7i.4xlarge --count 1 \
  --iam-instance-profile Name=BridgeLoadTestSSM \
  --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=bridge-loadtest}]' \
  --query 'Instances[0].InstanceId' --output text
# Pass this as --user-data file://setup.sh to the run-instances above; /opt/setup-done marks it finished
#   #!/bin/bash
#   set -ex
#   dnf install -y git python3.11 python3.11-pip
#   git clone https://github.com/ReyRiordan/BRIDGE.git /opt/BRIDGE
#   python3.11 -m venv /opt/BRIDGE/.venv
#   /opt/BRIDGE/.venv/bin/pip install aiortc aiohttp "numpy<2" boto3
#   touch /opt/setup-done

# Run a stage without an interactive shell (no Session Manager plugin needed), then poll
cat > n25.json <<EOF
{"commands":["cd /opt/BRIDGE && ulimit -n 65536 && .venv/bin/python scripts/load_test.py run --api-base <function URL> --sessions 25 --ramp-seconds 10 --out /opt/results/n25 2>&1 | tail -40"],"executionTimeout":["1200"]}
EOF
CMD=$(aws ssm send-command --instance-ids <instance-id> --document-name AWS-RunShellScript \
  --parameters file://n25.json --query Command.CommandId --output text)
aws ssm get-command-invocation --command-id $CMD --instance-id <instance-id> \
  --query '[Status,StandardOutputContent]' --output text      # until Status is Success
# The CSVs come back the same way: a command running `gzip -c /opt/results/n25/turns.csv | base64 -w0`

# Afterwards, from the laptop
aws ec2 terminate-instances --instance-ids <instance-id>
aws ec2 describe-instances --filters Name=tag:Name,Values=bridge-loadtest \
  --query 'Reservations[].Instances[].State.Name'                # only "terminated"
```

`amplify_outputs.json` is not committed, so pass `--api-base` on the instance (`custom.apiUrl` from the laptop's copy).

**Stages.** Run them in order, and never run a stage whose quota hasn't landed: it would just measure the old limit.

| Stage | Command | Gate | Pass bar |
|---|---|---|---|
| Baseline | `run --sessions 1` | — | 0 errors; record p95 reply latency |
| 25 | `run --sessions 25 --ramp-seconds 10` | current quotas | 0 ICE failures, 0 non-2xx, no unabsorbed throttles |
| 50 (optional) | `run --sessions 50 --ramp-seconds 120`, off-hours (it fills the cap) | Inworld on Creator | the same, p95 reply latency ≤ baseline + 1 s, and `[tts]` calls over 3 s far below the 25 stage's 11 %; report the Inworld 429 rate |

After each stage, check `LLM_MAX_TOKENS` / `REFEREE_MAX_TOKENS` against the measured completion tokens (the usage query below): keep each well above the largest completion seen (deployed: 1024, 5–6× it), because a call that hits its cap returns an empty reply. Headroom costs only TPM reservation: (cap × calls/min) on top of the prompt tokens. Before raising the cap past 50, load-test at the new level; if that run exhausts Inworld retries, the plan (above) is the limit.

**Server-side numbers** come from CloudWatch Logs Insights, not the client. Run each over the stage's time window, on the runtime log group (`/aws/bedrock-agentcore/runtimes/Voice_d8vcc5ya6qjw1_main_branch-*-DEFAULT`) unless noted:

```text
# Tokens per turn by label (the token caps: well above max completion)
filter @message like /\[usage\]/
| parse @message "label=* model=* prompt=* completion=* reasoning=*" as label, model, prompt, completion, reasoning
| stats count() as calls, avg(prompt) as avg_prompt, pct(completion, 50) as p50_completion,
        pct(completion, 99) as p99_completion, max(completion) as max_completion by label

# Peak tokens per minute (prompt + completion, both labels; the Bedrock quota)
filter @message like /\[usage\]/
| parse @message "prompt=* completion=* reasoning=" as prompt, completion
| stats sum(prompt) + sum(completion) as tokens by bin(1m)
| sort tokens desc | limit 5

# Provider durations: ASR, patient-LLM and TTS. The referee's own `[timing] … referee=…s`
# line comes from the `bridge` logger, which the runtime leaves at the root's WARNING,
# so it never reaches CloudWatch.
filter @message like /\[timing\]/
| parse @message /\[timing\] (?<stage>[A-Za-z-]+) \([^)]*\): (?<secs>[\d.]+)s/
| stats count() as n, pct(secs, 50) as p50, pct(secs, 95) as p95, max(secs) as max by stage

# TTS phases per call: where a slow generation spends its time
filter @message like /\[tts\]/
| parse @message /headers=(?<headers>[\d.]+)s first_audio=(?<first>[\d.]+)s total=(?<total>[\d.]+)s/
| stats count() as n, pct(headers, 50) as p50_headers, pct(headers, 99) as p99_headers,
        pct(first, 95) as p95_first_audio, pct(total, 90) as p90_total, pct(total, 95) as p95_total

# TTS concurrency (the Inworld plan): export the rows, then each call ran from
# @timestamp - total to @timestamp; the peak overlap is the concurrent generations
filter @message like /\[tts\]/
| parse @message /total=(?<total>[\d.]+)s/
| display @timestamp, @logStream, total | limit 10000

# Inworld 429s absorbed by retries (the plan limit being hit)
filter @message like /\[retry\] inworld-tts/
| stats count() by bin(1m)

# Retries by call and attempt
filter @message like /\[retry\]/
| parse @message "[retry] * attempt */*:" as label, attempt, attempts
| stats count() by label, attempt

# Unabsorbed throttles: throttle text outside a [retry] line is a call whose retries ran out.
# (Bedrock prints "status 429", Inworld "Too Many Requests", Transcribe a Throttling/LimitExceeded
#  exception. A bare 429 would match millisecond timestamps and session UUIDs.)
filter @message like /(?i)(throttl|too many requests|limitexceeded|status 429|http 429)/ and @message not like /\[retry\]/
| fields @timestamp, @message | sort @timestamp | limit 50

# KVS throttles (API Lambda log group: /aws/lambda/amplify-d8vcc5ya6qjw1-main-branc-BridgeApi*)
filter @message like /ClientLimitExceeded/
| stats count() by bin(1m)
```

**Browser TURN allocations** are counted by hand, because the load clients can't show them: aiortc allocates on one URI only, while Chrome allocates once per URI. Start one real SPA session in Chrome with `chrome://webrtc-internals` open and count the relay candidates gathered (`icecandidate` events with `typ relay`, or the local candidates of type `relay` in the stats). The 128-channel pool assumes ≤ 3; if the count is higher, raise `KVS_CHANNEL_COUNT` before raising the cap toward 300.

**Purge after every stage.** Load-test records would otherwise sit in the collaborators' study data. `purge` queries the `by_created` GSI for `netid = loadtest`, deletes those items and re-queries to confirm none remain; it runs from the laptop with `compass-test` credentials (`--table` if more than one `BridgeSessions` table exists). The cloud probe's `probe` items are left alone. To check by hand, run the GSI query under [Session records table](#session-records-table) with `":n":{"S":"loadtest"}`.

**Results.**

| Stage | Date | Sessions OK | ICE fail | Non-2xx | Reply p50 / p95 / max | Text p50 / p95 | Unabsorbed throttles | Peak tokens/min | p99 completion (patient / referee) |
|---|---|---|---|---|---|---|---|---|---|
| Baseline (1) | 2026-12-03 | 1/1 (`game_over` success, 5 turns) | 0 | 0 | 4.93 / 6.23 / 6.34 s | 4.39 / 5.71 s | 0 | ~9.3k | 122 / 133 |
| 25 | 2026-12-03 | 25/25 (20 success, 5 time limit) | 0 | 0 | 5.11 / 10.03 / 12.21 s | 4.23 / 5.48 s | 0 (0 `[retry]` lines) | ~237k | 164 / 173 |
| 50 | | | | | | | | | |

The baseline ran from a laptop: one session on `scenario_1`, connected in 6.7 s; the token figures are one game's worth (6 patient and 7 referee calls), so the caps wait for the 25 stage.

The 25 stage ran from a c7i.4xlarge (16 processes) with a 10 s ramp. Bars met: 0 ICE failures, 0 non-2xx, no throttles, no `ClientLimitExceeded`. Its numbers:

- **Token caps.** Completion tokens include reasoning: completion minus reasoning was ≥ 9 on every call, and reasoning p99 was 126 (patient) and 158 (referee). Completion p99 was 164 and 173, max 168 and 186, so both caps went to 1024 (from 4096 / 2048). At 300 sessions the busiest minute (×12: ~1440 calls, ~2.65M prompt tokens) then reserves ~4.1M tokens/min, ~6.2M with 1.5× headroom, against the 15M requested. A 2× p99 cap (330 / 350) would save only ~1M of reservation but leave ~1.9× room over the largest call.
- **Bedrock.** The peak of ~237k tokens/min projects to ~4.3M at 300 sessions with 1.5× headroom, inside the 15M requested, so the request stands.
- **Reply latency and TTS.** Reply p95 (10.0 s) sits ~4.5 s above text p95 (5.5 s). The gap is TTS, which is bimodal: 192 of 215 generations took ~0.3–1.2 s and 23 (11%) took a near-constant ~5–6.6 s, with no `[retry]` and no 429. The slow ones are not a plan limit: they occur with a single generation in flight, at any turn of a session, across all 25 containers. They also do not reproduce outside AWS: 140 direct calls from a laptop (same model, voice, request shape and a fresh connection per call, sequential and in bursts of 5–20) never exceeded 1 s, and first audio arrived after ~0.13 s. Since the calls over the plan limit in those bursts were refused with an immediate 429, a stalled call in the load test was not holding an Inworld slot either. That points at connection setup from AgentCore's network (each call opened a new HTTPS connection) rather than at Inworld. The provider now reuses one keep-alive connection per worker thread and logs each call's phases on a `[tts]` line (`headers`, `first_audio`, `total`), so the next stage shows whether the stall is gone and, if not, which phase it is in (query below).
- **Connect time.** 10 sessions landed on a container AgentCore already had running and connected in 4–7 s (`/signal` 2–4 s). The other 15 each needed a new microVM and connected in 15–26 s (`/signal` 14.6–21.5 s). Lined up against the runtime logs, a new microVM spends **12–17 s inside AgentCore before the container prints its first line**; once up, the process starts and answers the offer in 1–2 s, as on a warm one. The wait is AgentCore provisioning, outside the code. The API Lambda's timeout is therefore 60 s (`API_LAMBDA` in `amplify/constants.ts`; it was 30 s), so a slower provisioning burst at 300 sessions does not turn into a failed `/signal`. The 50 stage reports the `/signal` distribution (the Lambda's `REPORT` durations).

**Chrome relay allocations per browser session: 3** (measured in Chromium on the SPA with `max-bundle`, Voice and Text mode, 2026-12-03: 1 UDP and 2 TLS relay candidates, all three kept once connected). Under the default `bundlePolicy: 'balanced'`, Chrome gathered separately for the audio and the data-channel m-line, each taking 1 UDP and 2 TLS allocations on the one `/start` server: 6 while connecting, 3 once the answer bundled them, above the ≤ 3 the 128-channel pool assumes. The SPA therefore sets `bundlePolicy: 'max-bundle'` (`web/src/voice/webrtc.service.ts`), so Chrome gathers once.

How it is counted: Chromium with `--use-fake-ui-for-media-stream --use-fake-device-for-media-stream` and an init script that wraps `RTCPeerConnection` to record every `icecandidate`, through one SPA session (NetID `loadtest`, purged afterwards). Count the `typ relay` candidates, then compare `getStats()`'s `local-candidate` entries once connected. `chrome://webrtc-internals` shows the same candidates.

## Cost

No always-on network cost: the runtime uses AgentCore's managed PUBLIC network, so there is no VPC, NAT gateway, or Elastic IP (an earlier revision ran in-VPC and paid ~$32/month for the NAT — gotcha #4 in `voice-kit/05-gotchas.md`). Media relays through KVS managed TURN (billed per streaming minute). AgentCore containers scale per `runtimeSessionId` and are bounded by `maxLifetime: 1h`. The session table is on-demand: about 30–60 small writes per session, plus PITR storage.

## Gotchas

- `ampx pipeline-deploy` needs `CI=1` and an app + branch that already exist.
- **Name every per-account resource off the backend identifier.** Both the KVS channel names and the AgentCore runtime are unique per account, and sandbox + branch stacks coexist, so the kit's shared defaults (`VoiceKitSignalingChannel`, `VoiceRuntime`) make the second deploy fail with `AlreadyExists`. The channel pool's prefix is `<stackName>-signaling`. `voiceRuntimeName()` in `constants.ts` also sanitizes: AgentCore accepts only `[a-zA-Z][a-zA-Z0-9_]{0,47}`, so hyphenated stack names cannot be passed through.
- A stack left in `ROLLBACK_COMPLETE` cannot be updated — delete it before redeploying.
- **Never `.dockerignore` a tree an image COPYs.** CDK merges the context root's `.dockerignore` with the per-asset `exclude` prop, stages the tree, and derives the asset hash from the *staged copy*. An ignored tree therefore freezes the hash and the deploy ships **stale code with no error** — the worst failure mode here, because nothing fails. `api/` is subtracted from the voice asset only, via `VOICE_IMAGE_EXCLUDE`, never in `.dockerignore`.
- **Keep CDK's own output out of the asset source.** Both image assets are rooted at the repo while CDK stages into `.amplify/artifacts/cdk.out/` *inside* that root, so staging copies its output into itself until `ENAMETOOLONG`. `.dockerignore` needs `.amplify/` and `cdk.out/` — and note `amplify/` does **not** match `.amplify/`.
- **The image build/push is the slow step of every deploy, so guard the hashes.** Two image assets share the repo root as their context: `.dockerignore` is the shared subtraction, and each asset's `exclude` (`API_IMAGE_EXCLUDE` / `VOICE_IMAGE_EXCLUDE` in `constants.ts`) subtracts the other's tree so their hashes never cross-bleed. Junk patterns there are recursive on purpose — a local `pip install ./runtime` regenerates `runtime/build/` + `runtime/*.egg-info` and root-anchored patterns would let that untracked junk bust both hashes. The same goes for any large untracked local tree at the root (e.g. the `.visuals-work/` art cache): CDK copies the whole context into `cdk.out/` once per asset per synth, so an un-ignored tree bloats every staged copy as well as busting the hashes. Inside the API image, pip is a cached layer keyed on exactly `api/requirements.txt` + `runtime/pyproject.toml`, so an `api/` or `voice_kit/` edit re-runs only a `COPY`.
- **Both Lambdas' images push to the CDK bootstrap ECR repo** (`cdk-hnb659fds-container-assets-<account>-<region>`) — no per-asset repo and no bootstrap change. Untagged old images accumulate there; a lifecycle policy is not configured yet. The API image also pays image-pull latency (~1–2s) on the first invoke after a deploy; the untried levers if that ever bites are `AWS_LWA_ASYNC_INIT=true` (changes readiness semantics) and a 512→1024 memory bump (CPU scales with memory, and this cold start is import-bound).
- Use `npm install`, not `npm ci`, at the repo root. `@aws-amplify/backend` pulls `@aws-amplify/data-construct` and `@aws-amplify/graphql-api-construct`, whose bundled nested dependencies npm reports as "Missing from lock file" even immediately after a clean install. Amplify CI runs `npm install` plus a `git diff --exit-code package-lock.json` drift check; `web/` is unaffected and still uses `npm ci`.
- **`esbuild` is a direct root devDependency on purpose.** CDK's `NodejsFunction` bundling (the `AmplifyBranchLinker` asset) probes for `node_modules/.bin/esbuild` and, if it is missing, silently falls back to bundling in an amd64 Docker image — emulated under QEMU on Apple silicon, and slow. Nothing imports esbuild directly; the dependency exists so npm hoists that binary. It is pinned to the version tsx already depends on so npm dedupes to one copy.
- If the install skipped install scripts (esbuild, `@parcel/watcher`), `ampx` will fail to start and the esbuild binary will not exist — approve them with `npm install-scripts approve <pkg>`. The esbuild failure is silent, so verify after any dependency change:

  ```bash
  node_modules/.bin/esbuild --version   # expect 0.25.x; "no such file" means deploys are on emulated Docker
  ```
