import { readFileSync } from 'node:fs'
import { describe, expect, test } from 'vitest'
import {
  ALLOWED_ORIGINS,
  API_IMAGE_EXCLUDE,
  API_LAMBDA,
  API_SECRET_NAMES,
  CAP_ALARMS,
  KVS_CHANNEL_COUNT,
  kvsChannelName,
  RUNTIME_NAME_MAX_LENGTH,
  SECRET_NAMES,
  SESSION_CAP,
  SESSION_SUMMARY_ATTRIBUTES,
  SESSIONS_INDEX,
  VOICE_CONFIG,
  VOICE_IMAGE_EXCLUDE,
  voiceRuntimeName,
} from './constants'

// No CDK synth here (see voice-runtime.test.ts): these guard the plain data
// that backend.ts feeds into constructs, which is where the deploy-time
// mistakes actually live.

describe('SECRET_NAMES', () => {
  test('matches the three provider keys the runtime resolves from SSM', () => {
    // Only INWORLD_API_KEY is load-bearing today (Transcribe and Bedrock use the
    // execution role); the other two are kept for a rollback and local parity.
    expect([...SECRET_NAMES].sort()).toEqual([
      'INWORLD_API_KEY',
      'OPENROUTER_API_KEY',
      'TOGETHER_API_KEY',
    ])
  })

  test('joins into the comma-separated form SECRETS_FROM_SSM expects', () => {
    expect(SECRET_NAMES.join(',')).not.toContain(' ')
  })
})

describe('API_SECRET_NAMES', () => {
  test('is the results-page password only', () => {
    expect(API_SECRET_NAMES).toEqual(['BRIDGE_ADMIN_PASSWORD'])
  })

  test('never overlaps the runtime secrets or the container env', () => {
    for (const name of API_SECRET_NAMES) {
      expect(SECRET_NAMES).not.toContain(name)
      expect(Object.keys(VOICE_CONFIG)).not.toContain(name)
    }
  })
})

describe('VOICE_CONFIG', () => {
  test('every value is a string (container env vars)', () => {
    for (const [key, value] of Object.entries(VOICE_CONFIG)) {
      expect(typeof value, `${key} must be a string`).toBe('string')
    }
  })

  test('carries no secrets and no static AWS credentials', () => {
    // Gotcha #1: static AWS keys shadow the runtime task role for every boto3
    // client in the container. Secrets arrive via SSM, never as env values.
    for (const key of Object.keys(VOICE_CONFIG)) {
      expect(key).not.toMatch(/^AWS_(ACCESS_KEY_ID|SECRET_ACCESS_KEY|SESSION_TOKEN)$/)
      expect(SECRET_NAMES).not.toContain(key)
    }
  })

  test('pins AWS STT + LLM, with TTS still on Inworld', () => {
    expect(VOICE_CONFIG.STT_PROVIDER).toBe('transcribe')
    expect(VOICE_CONFIG.LLM_PROVIDER).toBe('bedrock')
    expect(VOICE_CONFIG.TTS_PROVIDER).toBe('inworld')
  })

  test('pins the runtime TURN transport off UDP', () => {
    // Gotcha #14: aiortc keeps one TURN URI per connection and KVS lists the
    // UDP one first, which gets no reply on the managed PUBLIC network — the
    // runtime then gathers zero relay candidates and every session stalls.
    expect(VOICE_CONFIG.TURN_TRANSPORT).toBe('turns_tcp')
  })

  test('gives Bedrock the endpoint it has no default for', () => {
    // Unset, BedrockChat requests the literal URL `None/chat/completions`. It is
    // a public regional endpoint, so it is plain env config, not an SSM secret.
    expect(VOICE_CONFIG.AWS_BEDROCK_BASE_URL).toMatch(
      /^https:\/\/bedrock-runtime\.[a-z0-9-]+\.amazonaws\.com\/openai\/v1$/,
    )
    expect(SECRET_NAMES).not.toContain('AWS_BEDROCK_BASE_URL')
  })

  test('signs for the endpoint it calls', () => {
    // The kit defaults to mantle's signing service. Against bedrock-runtime that
    // signature is rejected on every call, so the pair moves together.
    expect(VOICE_CONFIG.AWS_BEDROCK_BASE_URL).toContain('bedrock-runtime.')
    expect(VOICE_CONFIG.AWS_BEDROCK_SIGV4_SERVICE).toBe('bedrock')
  })

  test('both agents run the same Bedrock model', () => {
    // One model to reason about, one catalog entry to confirm against the
    // deploy region before shipping.
    expect(VOICE_CONFIG.REFEREE_PROVIDER).toBe(VOICE_CONFIG.LLM_PROVIDER)
    expect(VOICE_CONFIG.REFEREE_MODEL).toBe(VOICE_CONFIG.LLM_MODEL)
    expect(VOICE_CONFIG.LLM_MODEL).toBe('us.openai.gpt-6-luna')
    expect(VOICE_CONFIG.LLM_REASONING).toBe('medium')
  })

  test('the referee reasons less than the patient, because it is timed', () => {
    // Not an oversight that these differ. The referee is on the serial critical
    // path and fails open past REFEREE_TIMEOUT_SECONDS, and on this model
    // `medium` had the slower tail while scoring no better than `low`
    // (docs/backend/prompts.md). The patient has no such budget.
    expect(VOICE_CONFIG.REFEREE_REASONING).toBe('low')
    expect(VOICE_CONFIG.REFEREE_REASONING).not.toBe(VOICE_CONFIG.LLM_REASONING)
  })

  test('every LLM call is sent an output-token cap', () => {
    // Bedrock reserves input + max output against TPM at request start; with
    // no cap each call reserves the model maximum (voice-kit gotcha #41).
    expect(VOICE_CONFIG.LLM_MAX_TOKENS).toBe('1024')
    expect(VOICE_CONFIG.REFEREE_MAX_TOKENS).toBe('1024')
    for (const key of ['LLM_MAX_TOKENS', 'REFEREE_MAX_TOKENS']) {
      expect(VOICE_CONFIG[key], `${key}`).toMatch(/^[1-9]\d*$/)
    }
  })

  test('bedrock model IDs carry no OpenRouter vendor prefix', () => {
    // `anthropic/claude-haiku-4.5` is OpenRouter's format; Bedrock takes its own
    // id, and the slashed form fails at request time, not deploy time.
    for (const key of ['LLM_MODEL', 'REFEREE_MODEL']) {
      expect(VOICE_CONFIG[key], `${key}`).not.toContain('/')
    }
  })

  test('exposes the game-engine contract', () => {
    // The referee trio mirrors the patient's LLM_PROVIDER/MODEL/REASONING.
    expect(VOICE_CONFIG.REFEREE_PROVIDER).toBeTruthy()
    expect(VOICE_CONFIG.REFEREE_MODEL).toBeTruthy()
    expect(VOICE_CONFIG.REFEREE_REASONING).toBeTruthy()
    // Must match the image layout: Dockerfile.voice COPYs resources/ to /app.
    expect(VOICE_CONFIG.SCENARIOS_DIR).toBe('/app/resources/scenarios')
    expect(VOICE_CONFIG.REFEREE_PROMPT_PATH).toBe('/app/resources/referee.txt')
    // The per-file paths are replaced by the one scenarios dir.
    for (const retired of [
      'SCENARIO_PATH',
      'PATIENT_PROMPT_PATH',
      'PATIENT_CASE_PATH',
    ]) {
      expect(Object.keys(VOICE_CONFIG)).not.toContain(retired)
    }
    // Legacy SYSTEM_AGENT_* naming is retired.
    expect(Object.keys(VOICE_CONFIG)).not.toContain('SYSTEM_AGENT_MODEL')
  })

  test('game-engine timings are positive numeric strings', () => {
    expect(VOICE_CONFIG.REFEREE_TIMEOUT_SECONDS).toMatch(/^\d+(\.\d+)?$/)
    expect(Number(VOICE_CONFIG.REFEREE_TIMEOUT_SECONDS)).toBeGreaterThan(0)
    expect(VOICE_CONFIG.GAME_GRACE_SECONDS).toMatch(/^\d+(\.\d+)?$/)
    expect(Number(VOICE_CONFIG.GAME_GRACE_SECONDS)).toBeGreaterThan(0)
  })

  test('session limit is a positive integer string', () => {
    expect(VOICE_CONFIG.SESSION_TIME_LIMIT_MINUTES).toMatch(/^\d+$/)
    expect(Number(VOICE_CONFIG.SESSION_TIME_LIMIT_MINUTES)).toBeGreaterThan(0)
  })

  test('idle timeout is set independently of the session limit', () => {
    expect(VOICE_CONFIG.IDLE_TIMEOUT_SECS).toBe('180')
  })

  test('VAD knobs are pinned, at pipecat defaults except the end-of-turn wait', () => {
    // Pinned so each tune is an env-only CFN update, not an image rebuild.
    // All but VAD_STOP_SECS equal pipecat 1.3.0's own.
    expect(VOICE_CONFIG.VAD_CONFIDENCE).toBe('0.7')
    expect(VOICE_CONFIG.VAD_START_SECS).toBe('0.2')
    // Long enough that a mid-sentence pause does not end the student's turn.
    expect(VOICE_CONFIG.VAD_STOP_SECS).toBe('0.8')
    expect(VOICE_CONFIG.VAD_MIN_VOLUME).toBe('0.6')
    expect(VOICE_CONFIG.VAD_SPEECH_ACTIVITY_PERIOD).toBe('0.2')
    expect(VOICE_CONFIG.VAD_AUDIO_IDLE_TIMEOUT).toBe('1.0')
  })

  test('VAD probabilities stay inside the 0..1 range Silero accepts', () => {
    for (const key of ['VAD_CONFIDENCE', 'VAD_MIN_VOLUME']) {
      const value = Number(VOICE_CONFIG[key])
      expect(value).toBeGreaterThanOrEqual(0)
      expect(value).toBeLessThanOrEqual(1)
    }
  })

  test('VAD sample rate is left pipeline-negotiated', () => {
    // Silero accepts only 8000/16000 and STTProcessor's pre-roll math assumes
    // 16 kHz, so this one is deliberately not a knob.
    expect(Object.keys(VOICE_CONFIG)).not.toContain('VAD_SAMPLE_RATE')
  })

  test('carries no local-dev flag, and pins ENV=production as the backstop', () => {
    // Two independent locks on local mode. Absent flag: the container never
    // starts with the KVS fetch and the relay-only SDP filter switched off.
    // ENV=production: even a leaked BRIDGE_LOCAL makes VoiceKitSettings raise
    // at container start rather than silently degrade the deployed ICE path.
    expect(Object.keys(VOICE_CONFIG)).not.toContain('BRIDGE_LOCAL')
    expect(Object.keys(VOICE_CONFIG)).not.toContain('VOICE_INVOKER')
    expect(VOICE_CONFIG.ENV).toBe('production')
  })
})

describe('voiceRuntimeName', () => {
  const SANDBOX = { namespace: 'bridge', name: 'reyriordan', type: 'sandbox' }
  const BRANCH = { namespace: 'd8vcc5ya6qjw1', name: 'main', type: 'branch' }

  test('sandbox and branch backends get distinct names', () => {
    // AgentCore names are unique per ACCOUNT; both stacks coexist by design, so
    // a shared name fails the second deploy with AlreadyExists.
    expect(voiceRuntimeName(SANDBOX)).not.toBe(voiceRuntimeName(BRANCH))
  })

  test('two apps sharing a branch name still differ', () => {
    expect(voiceRuntimeName({ namespace: 'appA', name: 'main', type: 'branch' })).not.toBe(
      voiceRuntimeName({ namespace: 'appB', name: 'main', type: 'branch' }),
    )
  })

  test.each([
    SANDBOX,
    BRANCH,
    { namespace: 'd8vcc5ya6qjw1', name: 'feature/some-very-long-branch-name-here', type: 'branch' },
    { namespace: 'a'.repeat(60), name: 'b'.repeat(60), type: 'sandbox' },
  ])('satisfies the AgentCore name pattern: %o', (id) => {
    const name = voiceRuntimeName(id)
    expect(name).toMatch(/^[a-zA-Z][a-zA-Z0-9_]{0,47}$/)
    expect(name.length).toBeLessThanOrEqual(RUNTIME_NAME_MAX_LENGTH)
  })

  test('over-long identities stay distinct after truncation', () => {
    const a = voiceRuntimeName({ namespace: 'x'.repeat(40), name: 'release-alpha', type: 'branch' })
    const b = voiceRuntimeName({ namespace: 'x'.repeat(40), name: 'release-beta', type: 'branch' })
    expect(a).not.toBe(b)
  })

  test('is deterministic', () => {
    expect(voiceRuntimeName(BRANCH)).toBe(voiceRuntimeName(BRANCH))
  })
})

describe('API_LAMBDA', () => {
  test('outlasts a cold AgentCore start on /signal, within the boto3 read timeout', () => {
    // 12-17 s of microVM provisioning (21.5 s measured at 25 concurrent
    // starts) must fit; boto3's default 60 s read timeout bounds the invoke.
    expect(API_LAMBDA.timeoutSeconds).toBeGreaterThanOrEqual(45)
    expect(API_LAMBDA.timeoutSeconds).toBeLessThanOrEqual(60)
  })
})

describe('SESSION_CAP', () => {
  test('is a positive whole cap', () => {
    expect(Number.isInteger(SESSION_CAP.maxActive)).toBe(true)
    expect(SESSION_CAP.maxActive).toBeGreaterThan(0)
  })

  test('outlasts a whole game, so a live session is never dropped from the count', () => {
    // The longest case (time_limit 300 s) plus the runtime's end grace.
    const longestGame = 300 + Number(VOICE_CONFIG.GAME_GRACE_SECONDS)
    expect(SESSION_CAP.windowSeconds).toBeGreaterThan(longestGame)
  })

  test('the window is a whole number of seconds (an env var string)', () => {
    expect(Number.isInteger(SESSION_CAP.windowSeconds)).toBe(true)
  })
})

describe('CAP_ALARMS', () => {
  // The metric filters match these phrases in the API's log lines: a reworded
  // Python message would silently stop the alerts.
  const sessionsPy = readFileSync(new URL('../api/sessions.py', import.meta.url), 'utf8')

  test.each(CAP_ALARMS.map((a) => [a.id, a.phrase]))(
    '%s matches a log message in api/sessions.py',
    (_id, phrase) => {
      expect(sessionsPy).toContain(`"${phrase}`)
    },
  )

  test('ids are unique', () => {
    const ids = CAP_ALARMS.map((a) => a.id)
    expect(new Set(ids).size).toBe(ids.length)
  })
})

describe('ALLOWED_ORIGINS', () => {
  test('includes the Vite dev server and the Hosting origin', () => {
    expect(ALLOWED_ORIGINS).toContain('http://localhost:5173')
    expect(ALLOWED_ORIGINS).toContain('https://main.d8vcc5ya6qjw1.amplifyapp.com')
  })

  test('is never a wildcard — the Function URL sets no CORS of its own', () => {
    expect(ALLOWED_ORIGINS).not.toContain('*')
  })

  test('every entry is a scheme-qualified origin with no trailing slash', () => {
    // A trailing slash or bare host silently fails to match the browser's
    // Origin header, which surfaces only as a CORS error in the SPA.
    for (const o of ALLOWED_ORIGINS) {
      expect(o).toMatch(/^https?:\/\//)
      expect(o).not.toMatch(/\/$/)
    }
  })
})

describe('image asset excludes', () => {
  // These shape the asset HASHES. Both images build from the repo root, so each
  // must subtract the other's tree — and neither may subtract a tree its own
  // Dockerfile COPYs, which would freeze the hash and ship stale code silently.
  test('API_IMAGE_EXCLUDE drops the container-only runtime trees', () => {
    expect(API_IMAGE_EXCLUDE).toContain('runtime/bridge/')
  })

  test('API_IMAGE_EXCLUDE keeps everything api/Dockerfile.api COPYs', () => {
    for (const path of ['api/', 'resources/', 'runtime/voice_kit/', 'runtime/pyproject.toml']) {
      expect(API_IMAGE_EXCLUDE).not.toContain(path)
    }
  })

  test('VOICE_IMAGE_EXCLUDE drops api/, which the voice image never COPYs', () => {
    expect(VOICE_IMAGE_EXCLUDE).toContain('api/')
  })
})

describe('.dockerignore', () => {
  const lines = readFileSync(new URL('../.dockerignore', import.meta.url), 'utf8')
    .split('\n')
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith('#'))

  test('does not ignore api/ — the API image COPYs it', () => {
    // CDK merges .dockerignore with the per-asset exclude and hashes the STAGED
    // copy, so ignoring api/ here would freeze the API asset's hash and deploy
    // stale code with no error. api/ is subtracted from the VOICE asset only,
    // via VOICE_IMAGE_EXCLUDE.
    expect(lines).not.toContain('api/')
  })

  test('ignores the CDK output dirs that live inside the context root', () => {
    // The context is the repo root and CDK stages into .amplify/artifacts/
    // cdk.out/ — without these, staging copies its own output into itself until
    // the path hits ENAMETOOLONG. (`amplify/` does NOT match `.amplify/`.)
    expect(lines).toContain('.amplify/')
    expect(lines).toContain('cdk.out/')
  })

  test('ignores local build junk recursively, at any depth', () => {
    // `pip install ./runtime` regenerates runtime/build/ + runtime/*.egg-info;
    // root-anchored patterns would let that untracked junk bust both hashes.
    for (const pattern of ['**/build/', '**/dist/', '**/*.egg-info/']) {
      expect(lines).toContain(pattern)
    }
  })
})

describe('session records', () => {
  test('the index name matches what api/session_store.py queries', () => {
    expect(SESSIONS_INDEX).toBe('by_created')
  })

  test('the GSI projects the summary only, never the transcript', () => {
    expect(SESSION_SUMMARY_ATTRIBUTES).toContain('netid')
    expect(SESSION_SUMMARY_ATTRIBUTES).toContain('escalation')
    expect(SESSION_SUMMARY_ATTRIBUTES).not.toContain('turns')
    expect(SESSION_SUMMARY_ATTRIBUTES).not.toContain('timeline')
  })

  test('key attributes are not repeated in the projection', () => {
    // DynamoDB rejects a nonKeyAttributes list that names a key attribute.
    for (const key of ['session_id', 'kind', 'created_at']) {
      expect(SESSION_SUMMARY_ATTRIBUTES).not.toContain(key)
    }
    expect(new Set(SESSION_SUMMARY_ATTRIBUTES).size).toBe(SESSION_SUMMARY_ATTRIBUTES.length)
  })

  test('the voice config does not hard-code the table name', () => {
    // backend.ts injects the per-backend table name; a constant here would
    // point sandbox and main at the same table.
    expect(Object.keys(VOICE_CONFIG)).not.toContain('SESSIONS_TABLE')
  })
})

describe('KVS channel pool', () => {
  test('is 128 channels', () => {
    // 300 sessions at random over 128 channels puts ~7 on the busiest, i.e.
    // <= 28 of KVS's fixed 50 TURN allocations per channel.
    expect(KVS_CHANNEL_COUNT).toBe(128)
  })

  test('names channel i as <prefix>-<i>, the format voice_kit.kvs.pick_channel builds', () => {
    expect(kvsChannelName('stack-signaling', 0)).toBe('stack-signaling-0')
    expect(kvsChannelName('stack-signaling', 127)).toBe('stack-signaling-127')
  })

  test('backend.ts wires the pool and nothing still names a single channel', () => {
    for (const file of ['./backend.ts', './constants.ts', './voice-runtime.ts']) {
      const source = readFileSync(new URL(file, import.meta.url), 'utf8')
      expect(source).not.toContain('KVS_CHANNEL_NAME')
      expect(source).not.toMatch(/\bchannelName:/)
    }
    const backend = readFileSync(new URL('./backend.ts', import.meta.url), 'utf8')
    expect(backend).toContain('channelPrefix: `${stack.stackName}-signaling`')
    expect(backend).toContain('channelCount: KVS_CHANNEL_COUNT')
  })
})
