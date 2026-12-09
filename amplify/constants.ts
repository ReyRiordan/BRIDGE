// ---------------------------------------------------------------------------
// Deploy-time constants for the BRIDGE backend.
//
// Everything here is plain data so it can be unit-tested without a CDK synth
// (see constants.test.ts). `backend.ts` is the only consumer.
// ---------------------------------------------------------------------------

/**
 * Provider API keys resolved at runtime cold start from SSM Parameter Store
 * (never as plain-text env values). Set them with
 * `npx ampx sandbox secret set <NAME>` / the Amplify console per branch.
 *
 * Only INWORLD_API_KEY is load-bearing now that STT and both LLMs are on AWS
 * (Transcribe and Bedrock authenticate with the execution role). The OpenRouter
 * and Together keys stay listed so a rollback to those providers is an env
 * change with no secret round-trip, and so local dev keeps the same names.
 */
export const SECRET_NAMES = [
  'OPENROUTER_API_KEY',
  'TOGETHER_API_KEY',
  'INWORLD_API_KEY',
];

/**
 * Secrets the control-plane API Lambda resolves from SSM at cold start, through
 * the same `SECRETS_FROM_SSM` mechanism and prefixes as the runtime.
 * `BRIDGE_ADMIN_PASSWORD` is the one shared password for the results page
 * (`api/admin.py`); rotating it is an SSM update plus a cold start.
 */
export const API_SECRET_NAMES = ['BRIDGE_ADMIN_PASSWORD'];

/**
 * Single source of truth for the voice runtime's container env. All values must
 * be strings — they become container environment variables verbatim.
 *
 * STT and both LLM agents run on AWS. Amazon Transcribe keeps student audio
 * inside the account, and Bedrock serves the patient and the referee off the
 * execution role, so neither needs an API key. TTS stays on Inworld.
 *
 * Both agents run GPT-6 Luna through the OpenAI-compatible chat-completions
 * API on the `bedrock-runtime` endpoint. Not `bedrock-mantle`: Luna is not
 * served on mantle's chat-completions route, and the previous model
 * (`openai.gpt-oss-120b`) ran on past its reply there — extra turns, stray
 * `[NO RESPONSE]` tokens, an echoed escalation marker — all spoken by the TTS.
 * See docs/backend/prompts.md for the measurements.
 *
 * `BedrockChat` drops `response_format`, so the referee's JSON shape is
 * enforced by `resources/referee.txt` alone. `runtime/bridge/referee.py` parses
 * defensively and fails open, and `runtime/evals/referee_eval.py --provider
 * bedrock` measures the parse rate rather than assuming it.
 *
 * The REFEREE_* / SCENARIOS_DIR / GAME_* vars are the game engine's contract
 * (`runtime/bridge/config.py`); everything else about the game (time limit,
 * point values, actions) comes from the scenario JSON itself.
 */
export const VOICE_CONFIG: Record<string, string> = {
  ENV: 'production',

  // --- LLM: the patient agent is the kit's pipeline LLM, so it has no var
  // block of its own. The REFEREE_* trio below mirrors these three names.
  LLM_PROVIDER: 'bedrock',
  // A cross-region inference profile, not a bare model id: on-demand calls to
  // `openai.gpt-6-luna` itself are rejected.
  LLM_MODEL: 'us.openai.gpt-6-luna',
  // `medium`, not `low`: at the top escalation bands `low` speaks in calm full
  // sentences where the persona tables ask for yelling and single words.
  LLM_REASONING: 'medium',
  // Output-token cap, reasoning tokens included (sent as max_completion_tokens).
  // Bedrock reserves input + max output tokens against the TPM quota when a
  // request starts, so an uncapped call reserves the model's default maximum
  // and silently shrinks how many calls the quota admits (voice-kit gotcha
  // #41). A cap below the reasoning budget truncates the reply to empty (a
  // silent patient), so it sits ~6x over the largest completion measured at 25
  // sessions (168, p99 164): far above any reasoning spike, while the extra
  // reservation stays ~1M tokens/min at 300 sessions, well inside the quota.
  LLM_MAX_TOKENS: '1024',
  // Public regional endpoint, not a secret — a plain env var rather than an SSM
  // entry. Unset, BedrockChat builds the request URL `None/chat/completions`.
  // The region must match the deploy region, and the signing service must
  // match the endpoint (`bedrock` here; the kit default is mantle's).
  AWS_BEDROCK_BASE_URL: 'https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1',
  AWS_BEDROCK_SIGV4_SERVICE: 'bedrock',

  // --- STT. `transcribe` is also the kit default; pinned because this file is
  // the source of truth for every deployed value.
  STT_PROVIDER: 'transcribe',

  // --- VAD. All but VAD_STOP_SECS pin pipecat's own defaults, so they are a
  // tuning surface, not a behaviour change. Tune them one at a time — see
  // voice-kit gotcha #19 before lowering VAD_CONFIDENCE or VAD_START_SECS.
  VAD_CONFIDENCE: '0.7',
  VAD_START_SECS: '0.2',
  // Silence before a student turn ends. pipecat's 0.2 splits a sentence at any
  // pause: the patient answers the fragment and the referee scores the halves
  // separately. 0.8 covers a thinking pause; >= 1.0 makes the patient feel slow
  // (every reply pays this). Kept under VAD_AUDIO_IDLE_TIMEOUT. If 0.8 is not
  // enough, the follow-up is pipecat's Smart Turn analyser, not a bigger number.
  VAD_STOP_SECS: '0.8',
  VAD_MIN_VOLUME: '0.6',
  VAD_SPEECH_ACTIVITY_PERIOD: '0.2',
  VAD_AUDIO_IDLE_TIMEOUT: '1.0',

  // --- ICE. aiortc keeps exactly one TURN URI per peer connection, and KVS
  // lists the UDP one first — which never completes an allocation from
  // AgentCore's managed PUBLIC network. Pin TLS-over-TCP so the transport is a
  // deploy-time choice, not KVS list order. Runtime-side only: the browser
  // still receives every URI of one server from /start. See voice-kit gotcha #37.
  TURN_TRANSPORT: 'turns_tcp',

  // --- TTS
  TTS_PROVIDER: 'inworld',
  TTS_VOICE: 'Mark',
  TTS_MODEL: 'inworld-tts-2-flash',

  // --- Session. SESSION_TIME_LIMIT_MINUTES is the app's conversation cap
  // (informational to the kit); IDLE_TIMEOUT_SECS is the pipeline's
  // self-termination backstop for abandoned containers — independent knobs.
  SESSION_TIME_LIMIT_MINUTES: '30',
  IDLE_TIMEOUT_SECS: '180',

  // --- Game engine. REFEREE_* replaces the legacy SYSTEM_AGENT_* naming —
  // "system agent" terminology is retired. The paths are the image's copies
  // (Dockerfile.voice COPYs resources/ to /app/resources).
  // The referee's own LLM, symmetric with the patient's LLM_* trio above.
  // `low`, not the patient's `medium`: the referee is timed, and on this
  // model medium was slower in the tail and no more accurate. See
  // docs/backend/prompts.md for the numbers.
  REFEREE_PROVIDER: 'bedrock',
  REFEREE_MODEL: 'us.openai.gpt-6-luna',
  REFEREE_REASONING: 'low',
  // Same TPM-reservation reason as LLM_MAX_TOKENS; the referee's JSON verdict
  // is short, but `low` reasoning still counts against the cap. Same sizing:
  // ~5x the largest completion measured at 25 sessions (186, p99 173).
  REFEREE_MAX_TOKENS: '1024',
  // The referee is on the serial critical path of every turn, so it fails open
  // rather than making the student wait.
  REFEREE_TIMEOUT_SECONDS: '7',
  // One folder per scenario (scenario.json + patient.txt + patient.json); the
  // folder names are the allow-list the session-id prefix is checked against.
  SCENARIOS_DIR: '/app/resources/scenarios',
  REFEREE_PROMPT_PATH: '/app/resources/referee.txt',
  // Grace window between `game_over` and tearing the pipeline down, so the
  // client can render the debrief.
  GAME_GRACE_SECONDS: '45',
};

/**
 * Size of the KVS signaling-channel pool. KVS caps every channel at 50
 * concurrent TURN allocations and 5 TPS on each of DescribeSignalingChannel,
 * GetSignalingChannelEndpoint and GetIceServerConfig, and AWS will not raise
 * either, so capacity comes from more channels. A session holds 1 runtime
 * allocation plus up to 3 browser ones (one per URI of its single server); 300
 * sessions spread at random over 128 channels puts about 7 on the busiest one,
 * i.e. <= 28 allocations. See voice-kit gotcha #40.
 */
export const KVS_CHANNEL_COUNT = 128;

/** Name of pool channel `i`; `voice_kit.kvs.pick_channel` builds the same. */
export function kvsChannelName(prefix: string, i: number): string {
  return `${prefix}-${i}`;
}

/**
 * AgentCore runtime names are unique PER ACCOUNT, so the shared default
 * ('VoiceRuntime') makes the second backend fail with `AlreadyExists` — the
 * sandbox and branch stacks coexist by design. Derive one per backend, the same
 * reasoning as the KVS channel prefix.
 *
 * The API accepts `[a-zA-Z][a-zA-Z0-9_]{0,47}`: letters, digits and
 * underscores only, so the stack name's hyphens cannot be used raw.
 */
export const RUNTIME_NAME_MAX_LENGTH = 48;

export function voiceRuntimeName(backendId: {
  namespace: string;
  name: string;
  type: string;
}): string {
  const clean = (s: string) => (s ?? '').replace(/[^a-zA-Z0-9]/g, '');
  const full = `Voice_${clean(backendId.namespace)}_${clean(backendId.name)}_${clean(backendId.type)}`;
  if (full.length <= RUNTIME_NAME_MAX_LENGTH) return full;
  // Truncation alone could collide (two long branch names sharing a prefix), so
  // keep a deterministic digest of the full identity on the end.
  let hash = 5381;
  for (let i = 0; i < full.length; i++) hash = ((hash * 33) ^ full.charCodeAt(i)) >>> 0;
  const suffix = `_${hash.toString(36)}`;
  return full.slice(0, RUNTIME_NAME_MAX_LENGTH - suffix.length) + suffix;
}

/**
 * Sizing knobs for the control-plane API Lambda. No `handler`: it is a
 * container-image function (api/Dockerfile.api), so the entry point is the
 * image's CMD (uvicorn under the Lambda Web Adapter), not a handler string.
 *
 * The timeout covers `/signal`, which waits on `invoke_agent_runtime`: a new
 * AgentCore microVM spends 12-17 s provisioning before the container answers,
 * and 21.5 s was measured at 25 concurrent starts. A function URL is bounded
 * only by the function's own timeout (there is no API Gateway 29 s cap), and
 * boto3's default 60 s read timeout bounds the invoke itself.
 */
export const API_LAMBDA = {
  memorySizeMb: 512,
  timeoutSeconds: 60,
};

/**
 * The concurrency cap `POST /sessions` enforces (api/sessions.py), passed to
 * the API Lambda as `MAX_ACTIVE_SESSIONS` / `ACTIVE_SESSION_WINDOW_S`. A session
 * counts while it is `started`/`active` and created within the window, Voice
 * and Text alike (both use Inworld TTS); over the cap the API answers 503
 * `SITE_FULL`.
 *
 * 50 sits inside the tightest provider limits with margin to spare: Inworld
 * Creator's 10 concurrent generations and Transcribe's 25 concurrent streams
 * (see docs/backend/deployment.md#capacity). The 420 s window is the 300 s case
 * time limit plus connect time and `GAME_GRACE_SECONDS`, with margin, so a tab
 * closed without `/end` stops holding a slot.
 */
export const SESSION_CAP = {
  maxActive: 50,
  windowSeconds: 420,
};

/**
 * CloudWatch alarms on the API Lambda's log lines (api/sessions.py), published
 * to one SNS topic. Each `phrase` must appear verbatim in the Python log
 * message, and constants.test.ts checks that it does. An alarm fires on the
 * first matching line in a period and emails once more when it clears. The
 * email subscription is added by hand (docs/backend/deployment.md), never
 * here: the repo is public.
 */
export const CAP_ALARMS = [
  {
    id: 'SessionCapReached',
    phrase: 'session cap reached',
    description: 'BRIDGE turned a student away: the concurrent-session cap was reached.',
  },
  {
    id: 'SessionCapCheckFailed',
    phrase: 'session cap check failed',
    description: 'BRIDGE could not count live sessions, so the cap is not being enforced (fail open).',
  },
] as const;

/** Alarm period: a burst of refusals within one period is one email. */
export const CAP_ALARM_PERIOD_MINUTES = 5;
export const ALARM_METRIC_NAMESPACE = 'BRIDGE';

/**
 * Browser origins allowed to call the API. FastAPI's CORSMiddleware owns CORS —
 * the Function URL is deliberately configured WITHOUT `cors`, since configuring
 * both duplicates the headers and browsers reject the response.
 *
 * Amplify Hosting origins are deterministic —
 * `https://<branch>.<appId>.amplifyapp.com` — so the branch origin can be added
 * as soon as the app id is known, rather than waiting for the first build and
 * redeploying the backend afterwards.
 */
export const ALLOWED_ORIGINS = [
  'http://localhost:5173', // Vite dev server
  'https://main.d8vcc5ya6qjw1.amplifyapp.com', // Amplify Hosting, `main` branch
];

/**
 * Per-asset excludes for the two container images, layered ON TOP of the root
 * `.dockerignore` (CDK merges the two).
 *
 * These exist for HASH STABILITY, not size. Both images build from the repo
 * root, and CDK derives each asset's hash from its staged copy — so without
 * each list subtracting the other image's tree, an `api/` edit would rebuild
 * and re-push the pipecat image and restart the AgentCore runtime (and vice
 * versa).
 *
 * The inverse rule matters more: never exclude a tree the image COPYs. The
 * hash then freezes and the deploy ships stale code with no error. `api/`,
 * `resources/`, `runtime/voice_kit/` and `runtime/pyproject.toml` are all
 * COPYed by api/Dockerfile.api and must stay out of API_IMAGE_EXCLUDE.
 */
export const API_IMAGE_EXCLUDE = [
  'runtime/bridge/',
  'runtime/evals/',
  'runtime/requirements-voice.txt',
  'runtime/Dockerfile.voice',
];

export const VOICE_IMAGE_EXCLUDE = ['api/'];

/**
 * The session-record table's one GSI: partition `kind` (always "session"),
 * sort `created_at`. `api/session_store.py` queries it by this name.
 */
export const SESSIONS_INDEX = 'by_created';

/**
 * The GSI's INCLUDE projection: summary attributes, never `turns` or
 * `timeline`. Today only the concurrency cap reads the index (it needs
 * `status`); the results page scans whole items instead. Kept as-is because
 * changing a GSI's projection replaces the index on a live table.
 * `session_id`, `kind` and `created_at` are key attributes and are always
 * projected.
 */
export const SESSION_SUMMARY_ATTRIBUTES = [
  'netid',
  'scenario_id',
  'scenario_title',
  'mode',
  'status',
  'end_reason',
  'start_escalation',
  'escalation',
  'max_escalation',
  'time_limit_s',
  'started_at',
  'duration_s',
  'helpful_count',
  'escalating_count',
  'updated_at',
];
