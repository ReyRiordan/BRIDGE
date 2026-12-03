# Configuration

All kit config is env-driven through `runtime/voice_kit/config.py` (pydantic-settings; **two** env files are read — one next to the package, then `.env` in the CWD (the repo root). Later wins, real env vars beat both, missing files are inert. The second entry exists because the package-adjacent path resolves into site-packages for the installed `api/` copy); BRIDGE's game-engine vars are plain `os.environ` reads in `runtime/bridge/config.py`. Programmatic override: `voice_kit.configure(**overrides)`. the repo-root `.env.example` is the copyable template.

**Consumer** column: which process needs the var — the AgentCore **runtime** container, the API **control-plane** host, or **both**.

## Core

| Env var | Consumer | Default | Notes |
|---|---|---|---|
| `ENV` | both | `development` | `production` makes the settings validator refuse `BRIDGE_LOCAL` |
| `BRIDGE_LOCAL` | both | `false` | Local dev mode: skips the KVS fetch + the relay-only SDP filter, implies `VOICE_INVOKER=local`, and **raises** on `ENV=production` or any AWS-backed provider. See [`../local-dev.md`](../local-dev.md) |
| `AWS_REGION` | both | `us-east-1` | Region for KVS, Polly, Transcribe, Bedrock, AgentCore client |
| `KVS_CHANNEL_PREFIX` | both | — | KVS signaling-channel pool prefix; channel `i` is `<prefix>-<i>`. Set by infra on both sides (runtime + API both fetch ICE servers). Unset outside local mode, every ICE fetch raises |
| `KVS_CHANNEL_COUNT` | both | `1` | Pool size (≥ 1); each ICE fetch picks a channel uniformly at random. Infra sets 128 (`KVS_CHANNEL_COUNT` in `amplify/constants.ts`). See [`03-infrastructure.md`](03-infrastructure.md#kvs-signaling-channel-pool) |
| `TURN_TRANSPORT` | runtime | `turns_tcp` | Which KVS TURN URI the runtime's aiortc connection uses: `turns_tcp` \| `turn_tcp` \| `turn_udp` \| `auto` (first available, in that order). aiortc honors one URI per connection and UDP TURN doesn't complete on the managed PUBLIC network, so the default is TLS-over-TCP (gotcha #37). Runtime-side only — `/start` hands the browser every URI of one server |
| `VOICE_RUNTIME_ARN` | control-plane | — | `invoke_agent_runtime` target; set by infra on the API host |
| `VOICE_INVOKER` | control-plane | `agentcore` | Router→runtime backend: `agentcore` \| `local`. Implied by `BRIDGE_LOCAL`; an explicit value still wins |
| `VOICE_RUNTIME_URL` | control-plane | `http://localhost:8080` | `LocalInvoker` target (`{url}/invocations`); unused by `agentcore` |
| `RUNTIME_SESSION_ID_PREFIX` | control-plane | `voicekit-` | prefix + 32 hex must land in AgentCore's 33–256 char window |
| `SESSION_TIME_LIMIT_MINUTES` | runtime | `30` | Default `SessionContext.time_limit_seconds` — the app's conversation cap, informational only (the kit never enforces it). Keep the frontend timer aligned |
| `IDLE_TIMEOUT_SECS` | runtime | `180` | Default `PipelineWorker` self-termination after this much speech-free time — the abandoned-container backstop, independent of the app's time limit. Per session, `SessionContext.idle_timeout_seconds` overrides it; the idle timeout cancels the pipeline, so it must never land inside a live session (`05-gotchas.md`) |
| `SYSTEM_PROMPT` / `SYSTEM_PROMPT_PATH` | runtime | — | Only used by the *default* context provider; ignored once you register your own |

## LLM

| Env var | Consumer | Default | Notes |
|---|---|---|---|
| `LLM_PROVIDER` | runtime | `openrouter` | `openrouter` \| `bedrock` |
| `LLM_MODEL` | runtime | `anthropic/claude-haiku-4.5` | Provider-specific ID format (see below) |
| `LLM_REASONING` | runtime | `none` | `none`\|`minimal`\|`low`\|`medium`\|`high`\|`xhigh`\|`max` |
| `LLM_MAX_TOKENS` | runtime | — | Output-token cap for the patient call, reasoning tokens included. Sent as `max_completion_tokens` on bedrock and `max_tokens` on openrouter. Unset or `0` sends no cap. Deployed: `1024` (~6× the largest measured completion) — gotcha #41 |
| `LLM_PROVIDERS` | runtime | — | OpenRouter routing priority, comma-separated. **Silently ignored on bedrock** |
| `OPENROUTER_API_KEY` | runtime | — | Required when `openrouter` |
| `OPENROUTER_BASE_URL` | runtime | `https://openrouter.ai/api/v1` | |
| `AWS_BEDROCK_BASE_URL` | runtime | — | Required when `bedrock`. Two OpenAI-compatible endpoints: `https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1` (deployed) or `https://bedrock-mantle.us-east-1.api.aws/v1`; model availability differs between them. Unset, the request URL becomes the literal `None/chat/completions`. Public endpoint, so plain env config rather than an SSM secret |
| `AWS_BEDROCK_SIGV4_SERVICE` | runtime | `bedrock-mantle` | SigV4 signing service; must match the endpoint — `bedrock` for bedrock-runtime, `bedrock-mantle` for mantle. A mismatch is rejected on every call. Deployed: `bedrock` |

| Provider | Auth | Model ID format | IAM |
|---|---|---|---|
| OpenRouter | Bearer key | `anthropic/claude-haiku-4.5` | none |
| Bedrock | IAM execution role / SigV4 (no token) | bedrock-runtime: `us.openai.gpt-6-luna` (an inference profile — the bare `openai.gpt-6-luna` is rejected on-demand). mantle: `openai.gpt-oss-120b` | bedrock-runtime: `bedrock:InvokeModel`; mantle: `bedrock-mantle:CreateInference` |

The voice path always uses the chat-completions surface (`/chat/completions`). GPT-5-family models are served only on Bedrock's Responses API and are **not usable** with this kit's LLM path — pick a chat-capable model.

That surface also **ignores `response_format`**: `BedrockChat.chat()` warns and sends the request unconstrained rather than raising, so a caller wanting JSON has to get it from the prompt. BRIDGE's referee does exactly that (`../prompts.md`).

Nothing in the repo validates a model ID, and a wrong one fails per request rather than at deploy time. **Do not confirm it with `aws bedrock list-foundation-models`** — that lists the InvokeModel catalog, whose IDs carry a version suffix the bedrock-mantle surface rejects. `openai.gpt-oss-120b-1:0` is what the catalog shows and it 404s with `The model ... does not exist`; the bare `openai.gpt-oss-120b` is what works. Verify with a real one-shot `/chat/completions` call against the deploy region instead.

**Deployed** (`amplify/constants.ts`): `bedrock` / `us.openai.gpt-6-luna` on bedrock-runtime — `medium` for the patient, `low` for the referee. Keyless, off the AgentCore execution role. GPT-6 Luna is not served on mantle's chat-completions route (nor its Responses API), only on bedrock-runtime's.

**Token caps and usage.** The cap field is `max_completion_tokens` on Bedrock (the chat-completions field for reasoning models; bedrock-runtime accepts and enforces it for `us.openai.gpt-6-luna`, ending a capped reply with `finish_reason: length`) and `max_tokens` on OpenRouter. It counts reasoning tokens, and a cap below the reasoning budget truncates the reply to empty, so size it well above the largest measured completion: the cost of headroom is only TPM reservation, and the cost of too little is an empty reply. Every `chat()` logs one INFO line, `[usage] label=<patient|referee> model=<id> prompt=<n> completion=<n> reasoning=<n|na>`, from the response's `usage` object (`na` where the provider omits a field). Query it with CloudWatch Logs Insights on the runtime log group: `filter @message like /\[usage\]/`. `scripts/cloud_voice_probe.py --turn` produces one line of each label on demand.

### Retries

Every rate-limited call on a turn's critical path goes through `voice_kit/retry.py`: 3 attempts in total with full-jitter exponential backoff (sleep `uniform(0, min(2 s, 0.25 s · 2ⁿ))`), each retry logged as a WARNING `[retry] <label> attempt n/3: <error>`. Only throttling and transient failures are retried; a 4xx (bad request, auth, unknown model) never is. After the last attempt the error surfaces exactly as it would without retries: the referee fails open, the other paths raise.

| Call | Retried on | Never retried |
|---|---|---|
| Bedrock / OpenRouter `chat()` | HTTP 429, 500, 502, 503, 504; `aiohttp` connection errors. Bedrock re-signs each attempt | Other 4xx. The referee's `REFEREE_TIMEOUT_SECONDS` still bounds the whole call |
| Inworld `stream_tts_sync` | The request phase only (POST + status): 429 (Inworld's answer to generations over the plan's concurrency limit), 5xx, connection error or timeout. Timeout `(5, 20)` s (connect, read). The POST reuses one keep-alive `requests.Session` per worker thread, and every call logs an INFO `[tts] provider=inworld chars=<n> headers=<s> first_audio=<s> total=<s>` line | Anything after the first audio chunk is yielded, since a replay would duplicate speech |
| Transcribe `transcribe_stream` | `start_stream_transcription` raising `LimitExceededException`, `ServiceUnavailableException` (or `ThrottlingException` if the SDK has it), before any audio is sent | Errors once the stream is open |
| `AgentCoreInvoker` (control plane) | `ClientError` code `ThrottlingException` or `ServiceQuotaExceededException`. A throttled invoke was not processed, so `signal` and `end` are safe to repeat | Every other `ClientError` / `BotoCoreError` |

The KVS ICE fetch has its own throttle retry, which re-picks a pool channel per attempt (`03-infrastructure.md`).

## STT

| Env var | Consumer | Default | Notes |
|---|---|---|---|
| `STT_PROVIDER` | runtime | `transcribe` | `transcribe` \| `together` |
| `STT_PREROLL_MS` | runtime | `300` | Pre-speech ring buffer (onset recovery); read gotcha #19 before reaching for the `VAD_*` knobs instead |
| `TOGETHER_API_KEY` | runtime | — | Required when `together` |

- **transcribe** — Amazon Transcribe Streaming, `en-US`, keyless (task role, `transcribe:StartStreamTranscription`). Audio stays in your AWS account.
- **together** — Parakeet (`nvidia/parakeet-tdt-0.6b-v3`) over HTTPS, `en`. **Sends user speech off-AWS — treat as dev-only** if you have a data-residency requirement.

**Deployed** (`amplify/constants.ts`): `transcribe`. Together is the local-dev provider, since `BRIDGE_LOCAL=1` refuses the AWS-backed one.

## VAD

Silero + `VADProcessor`, built in `runtime/voice_kit/pipeline.py`. Every default below is pipecat 1.3.0's own, so an unset environment behaves as it did before these were configurable. All six are pinned in `VOICE_CONFIG` (`amplify/constants.ts`), which makes a tune an env-only CFN update — no image rebuild.

| Env var | Default | Notes |
|---|---|---|
| `VAD_CONFIDENCE` | `0.7` | Speech-probability threshold. Lower catches quiet speech and invents phantom turns — gotcha #19 |
| `VAD_START_SECS` | `0.2` | Confirmation window before a turn starts. Lower shortens the window the STT pre-roll has to cover — gotcha #19 |
| `VAD_STOP_SECS` | `0.2` | Silence before a turn ends. Raise it if the patient interrupts mid-sentence. BRIDGE deploys `0.8` (`amplify/constants.ts`): at 0.2 a thinking pause splits one sentence into two turns; every reply pays the extra wait |
| `VAD_MIN_VOLUME` | `0.6` | Minimum normalized frame volume counted as speech |
| `VAD_SPEECH_ACTIVITY_PERIOD` | `0.2` | Spacing of the speech-activity notifications, which also feed the pipeline's idle backstop |
| `VAD_AUDIO_IDLE_TIMEOUT` | `1.0` | Force-stop the turn after this much audio silence; `0` disables it |

`sample_rate` is deliberately not a knob: Silero accepts only 8000/16000, and `STTProcessor`'s pre-roll math assumes 16 kHz. It stays pipeline-negotiated.

Tune one value at a time and listen to a real session — these interact.

## TTS

| Env var | Consumer | Default | Notes |
|---|---|---|---|
| `TTS_PROVIDER` | runtime | `polly` | `polly` \| `inworld` — used by the *default* context provider; your own provider can choose per session via `VoiceConfig` |
| `TTS_VOICE` | runtime | `Ruth` | Polly voice ID, or Inworld voice: a built-in name (e.g. `Ashley`) or a community voice id (e.g. `community-wcnfpq1cmfky`), passed through unchanged |
| `TTS_MODEL` | runtime | — | Inworld only (e.g. `inworld-tts-1.5-mini`) |
| `INWORLD_API_KEY` | runtime | — | Required when `inworld` (raises at construction if unset) |

- **polly** — `StartSpeechSynthesisStream`, generative engine, PCM 24 kHz, keyless.
- **inworld** — streaming HTTP, LINEAR16 48 kHz, Basic-auth key.

## Game engine (BRIDGE only)

Read by `runtime/bridge/config.py` — plain environment reads, all runtime-side. Every path falls back to the repo's own copy, so tests and local runs need no environment at all.

`REFEREE_PROVIDER` / `REFEREE_MODEL` / `REFEREE_REASONING` are the referee's LLM trio, named to match the patient agent's `LLM_PROVIDER` / `LLM_MODEL` / `LLM_REASONING` (the kit's pipeline LLM). Same three concepts, different call.

| Env var | Default | Notes |
|---|---|---|
| `SCENARIOS_DIR` | `resources/scenarios` | One folder per scenario: `scenario.json` (actions, point values, time limit, TTS voice), `patient.txt` (persona template), `patient.json` (case file). The folder names are the scenario allow-list. Deployed: `/app/resources/scenarios` |
| `REFEREE_PROMPT_PATH` | `resources/referee.txt` | Referee system prompt, shared by every scenario. Deployed: `/app/resources/referee.txt` |
| `REFEREE_PROVIDER` | `openrouter` | `openrouter` \| `bedrock`. OpenRouter is sent `require_parameters` so routing only picks backends that honour the strict `json_schema`; `BedrockChat` drops `response_format` entirely, leaving the prompt to hold the shape. Deployed: `bedrock` |
| `REFEREE_MODEL` | `anthropic/claude-haiku-4.5` | Separate from `LLM_MODEL`. The referee and the patient are different calls, and today both are deployed on `us.openai.gpt-6-luna` |
| `REFEREE_REASONING` | `none` | Same vocabulary as `LLM_REASONING`. Deployed: `low` |
| `REFEREE_MAX_TOKENS` | `0` (none) | The referee's output-token cap, same semantics as `LLM_MAX_TOKENS`. Deployed: `1024` (~5× the largest measured completion) |
| `REFEREE_TIMEOUT_SECONDS` | `7.0` | The referee is on every turn's serial critical path; past this it fails open (scores the turn as no-detection) |
| `GAME_GRACE_SECONDS` | `45.0` | Window between `game_over` and the reaper cancelling the pipeline, so the client can render the debrief |

Both files are read once and cached (`lru_cache`) for the container's life, as utf-8 — the scenario's `desc` strings carry curly quotes.

### Session records

Read at call time by `runtime/bridge/store.py` (runtime) and `api/session_store.py` (control plane), which select the same way: `BRIDGE_LOCAL` → file store, else `SESSIONS_TABLE` → DynamoDB, else a no-op (runtime) or in-memory dict (API).

| Env var | Side | Default | Notes |
|---|---|---|---|
| `SESSIONS_TABLE` | both | unset | The `BridgeSessions` table name. Injected per backend by `amplify/backend.ts` into the API Lambda and the runtime, never set in `VOICE_CONFIG` (sandbox and main have separate tables). Ignored under `BRIDGE_LOCAL` |
| `SESSIONS_LOCAL_DIR` | both | `<repo>/.local-data/sessions` | Local mode only: one `<session_id>.json` per session. Both processes must agree on it |

### Results API

| Env var | Side | Default | Notes |
|---|---|---|---|
| `BRIDGE_ADMIN_PASSWORD` | control plane | unset | The one shared password for the results page (`api/admin.py`), read at request time. Deployed, it is an SSM secret: the API Lambda gets `SECRETS_FROM_SSM=BRIDGE_ADMIN_PASSWORD` (`API_SECRET_NAMES` in `amplify/constants.ts`) and the runtime's prefixes. Unset, login answers 503, except under `BRIDGE_LOCAL`, where `local` is accepted (with a startup warning). It also keys the token signature, so changing it invalidates every token |

## Logging

The kit logs through stdlib `logging` under `voice_kit.*`. Neither host configures stdlib logging otherwise (uvicorn sets up only its own loggers), so both entrypoints, `api/main.py` and `runtime/bridge/app.py`, call `voice_kit.enable_logging()`. It attaches one stderr handler to the `voice_kit` logger at INFO, and calling it again does nothing. Without it the root logger's WARNING threshold drops every kit INFO line. Those include `Fetched N KVS ICE server(s) for channel <prefix>-<i>` (on both sides), `Using TURN URI …` and the candidate histogram. Records still propagate, so pytest's `caplog` sees them. pipecat logs separately, through loguru.

## AWS static keys (local dev only)

| Env var | Consumer | Notes |
|---|---|---|
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | local only | **Never set in a deployed runtime** — they shadow the task role for every boto3 client (gotcha #1). The wrappers use them only when both are set |

## Deployed secrets: the SSM mechanism

Deployed runtimes never receive plain-text secret values. Instead infra injects:

- `SECRETS_FROM_SSM` — comma-separated secret *names* (e.g. `OPENROUTER_API_KEY,INWORLD_API_KEY,TOGETHER_API_KEY,AWS_BEDROCK_BASE_URL`)
- `SECRETS_SSM_PREFIXES` — comma-separated SSM parameter path prefixes, most specific first

At cold start, `_export_ssm_secrets()` (runs before `Settings` loads) resolves each name via `ssm:GetParameter` (WithDecryption) under the first prefix that has it and exports it into `os.environ`. Already-set env vars always win; unresolved names stay unset and the owning feature degrades as with any missing secret. Locally (no `SECRETS_FROM_SSM`) it's a no-op and `.env` is used. The task role needs `ssm:GetParameter` on the prefixes (handled by `amplify/voice-runtime.ts` for the runtime and `amplify/backend.ts` for the API Lambda, which resolves `BRIDGE_ADMIN_PASSWORD` the same way); with Amplify, set values via `npx ampx sandbox secret set NAME`.

## Local mode (`BRIDGE_LOCAL=1`)

One umbrella flag, validated in `VoiceKitSettings`. It raises at startup — not silently degrades — in two cases:

| Condition | Error |
|---|---|
| `ENV=production` | `BRIDGE_LOCAL=1 is refused when ENV=production …` |
| `STT_PROVIDER=transcribe`, `TTS_PROVIDER=polly`, `LLM_PROVIDER=bedrock`, `REFEREE_PROVIDER=bedrock` | `BRIDGE_LOCAL=1 forbids AWS-backed providers …` (each offender named, with its fix) |

`REFEREE_PROVIDER` is read from `os.environ` rather than settings: it belongs to `bridge.config`, and `voice_kit` must never import `bridge` (container-only). Both processes share the same environment, so the guard holds on either side.

Note that `configure(**overrides)` assigns with `setattr` and therefore bypasses this validator — a pre-existing gap, documented rather than fixed.

Under the flag, session records also go to the local file store instead of DynamoDB (see Session records above).

Full walkthrough: [`../local-dev.md`](../local-dev.md).
