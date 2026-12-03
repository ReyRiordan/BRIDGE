# Voice client

The browser half of the voice pipeline: the vendored files in `web/src/voice/`. They are kept close to their upstream (pipeline-kit) source — ESLint carries a scoped override for the folder. BRIDGE's own session lifecycle on top of them is `useVoiceSession.ts`, documented in [`voice-integration.md`](voice-integration.md).

| File | What it is |
|---|---|
| `webrtc.types.ts` | All types (call state, errors, API request/response shapes) |
| `voiceConfig.ts` | `WEBRTC_CONFIG` (mic constraints, 16 kHz) + `SESSION_TIME_LIMIT_MINUTES` |
| `voiceApi.ts` | The three control-plane calls, transport-injected |
| `webrtc.service.ts` | Singleton service: peer connection, relay-only ICE, non-trickle offer, data-channel game events (and typed turns back), remote-audio analysis, patient mute |
| `useWebRTC.ts` | React hook: call lifecycle, ICE-stall detection, anti-echo auto-mute, `sendText`, patient mute |
| `useVoiceSession.ts` | **BRIDGE's own**: session lifecycle — ids, connect + retry policy, end settle, drop handling |
| `gameEvents.ts` | `createGameEventHandler(dispatch)` — the data channel → reducer seam |
| `gameEvents.gen.ts` | **Generated** — the v1 data-channel event envelope (see below) |

## 1. Startup bootstrap (once, in `main.tsx`)

Nothing renders until the control-plane base URL is known, because it is only
known at runtime in a deployed build:

```ts
const baseUrl = await resolveApiBaseUrl()          // src/config.ts
configureVoiceApi(createTransport(baseUrl))        // src/api/transport.ts
```

- `resolveApiBaseUrl()` returns `''` under `BRIDGE_LOCAL` (same-origin, the Vite
  proxy owns `/voice` and `/scenario*`); otherwise it fetches
  `/amplify_outputs.json` and reads `custom.apiUrl`, trailing slash trimmed.
  It memoizes; `getApiBaseUrl()` is the sync read used by `src/api/scenario.ts`.
  A build-time `VITE_API_URL` was rejected on purpose — it would couple the SPA
  build to backend deploy ordering.
- The transport (`src/api/transport.ts`) is a small `fetch` adapter (no axios
  dependency): JSON in/out, non-2xx throws carrying the server's `{detail}`
  (the control plane returns 502-with-CORS for upstream failures). An absent
  body stays absent — `/end`'s request model is optional and `null` would fail
  validation.
- **The base URL is applied in the transport and nowhere else.** `configureVoiceApi`
  also accepts an absolute `basePath`, and passing one on top of a base-carrying
  transport doubles the origin into `https://host…https//host…/voice/...`, which
  does not resolve — the fetch then fails at the network layer with no request
  reaching the API. Local mode's base is `''`, so both spellings coincide there
  and only a deployed build shows it; `src/api/transport.test.ts` pins it.
- The default `/voice` base path must match the router prefix passed to
  `create_voice_router()`.
- Bootstrap failure renders a load-error message instead of the app.

## 2. Connect flow

```tsx
import { useWebRTC } from './voice/useWebRTC'
import { startVoiceSession, endVoiceSession } from './voice/voiceApi'

const { callState, isAgentSpeaking, isMuted, toggleMute,
        requestPermission, startCall, endCall, connectionState, error } =
  useWebRTC({ onGameEvent: createGameEventHandler(dispatch) })

// On mount: request mic permission early so failures surface before the call.
await requestPermission()

// Connect. EVERY attempt (first connect or reconnect) requests a fresh
// runtime_session_id from /start — the host session_id stays the same, so the
// backend context provider reloads the same conversation.
const connectWithFreshRuntime = async () => {
  const { runtime_session_id, ice_servers } = await startVoiceSession(sessionId)
  await startCall(sessionId, runtime_session_id, ice_servers)
}
await connectWithFreshRuntime()
```

`initializeConnection` bounds the non-trickle ICE-gathering wait at 10 s: a
gathering stall would otherwise hang *before* the hook's ICE-stall detection
starts. The deadline is a floor, not a failure — on expiry it signals whatever
gathering has produced and rejects as `CONNECTION_FAILED` (normal cleanup path)
only when the offer carries no candidate at all.

That distinction is what makes the cloud path work. `iceGatheringState` reaches
`complete` only once **every** configured server has answered or given up, and
KVS hands out a `stun:`/`turn:`/`turns:` triple per relay; the members a given
client cannot reach (an IPv4-only TURN host over an IPv6 interface, `turns:`
behind TLS interception) keep the phase open far past the ~100 ms in which the
usable relay candidates actually arrive. Waiting for `complete` therefore fails
on networks where the call would have connected fine. Local mode has no TURN and
completes instantly, so this is another divergence only a deployed build shows.

## 3. Reconnect policy

The kit's upstream advice is an exponential-backoff loop, max 3 attempts, fresh
`runtime_session_id` each attempt. **BRIDGE does not use it.** Game state lives
in memory on the container, so a mid-game reconnect can silently restart the
game — the policy here is bounded and pre-`BEGIN` only (one silent `ICE_STALL`
retry; a mid-game drop becomes an explicit connection-lost state). The full
rules and their rationale: [`voice-integration.md`](voice-integration.md).

## 4. End flow

```ts
await endCall()                                          // tear down WebRTC locally
await endVoiceSession(sessionId, { runtime_session_id }) // best-effort runtime teardown
```

Always send the body: only the browser holds the current affinity key, and
without it the runtime's pipeline lives on until the 180 s idle timeout. The
call is always 200. `EndSessionResponse.transcript` is always `[]` in BRIDGE —
no `on_end` hook is registered, and the live game events are the transcript of
record.

## Relay-only, and the one exception

`initializeConnection` / `startCall` take a trailing `relayOnly` argument that **defaults to `true`**: the browser pins `iceTransportPolicy: 'relay'`, because the runtime container has no browser-reachable host candidates and each peer needs its own TURN allocation (gotcha #9).

The peer connection also sets `bundlePolicy: 'max-bundle'`, so the audio and the data channel share one transport from the first offer. Under the default `'balanced'`, Chrome gathers once per m-line before the answer bundles them, holding 6 TURN allocations instead of 3 on a KVS channel capped at 50 (`../backend/voice-kit/05-gotchas.md` #40). The runtime's answer bundles both m-lines, so nothing else changes.

The single caller that passes `false` is local dev, where both peers are on loopback and there is no TURN at all. It is driven by `RELAY_ONLY` in `src/config.ts`, which is `false` only when `web/.env.local` sets `VITE_BRIDGE_LOCAL=1`:

```tsx
import { RELAY_ONLY } from '../config'
await startCall(sessionId, runtime_session_id, ice_servers, RELAY_ONLY)
```

Never infer this from `import.meta.env.DEV`: `vite dev` against the deployed backend is a normal workflow, and handing that session host candidates hides the TURN-only reality until after deploy. Locally the SPA also reaches the control plane **same-origin**, through the Vite `server.proxy` for `/voice` and `/scenario*` — so no CORS is involved and the resolved API base stays empty. See [`../backend/local-dev.md`](../backend/local-dev.md).

## Text mode: receive-only audio, typed turns, mute

`initializeConnection` / `startCall` take a final `sendAudio` argument (default `true`). Text mode passes `false`:

- **No mic.** `getUserMedia` is never called, so there is no permission prompt and nothing is picked up in a public room.
- **Receive-only audio.** Instead of `addTrack`, the service adds `addTransceiver('audio', {direction: 'recvonly'})`. The server still sends the patient's voice, and the offer keeps a valid audio section, so the relay path and the runtime's `TransportParams` are the same as in Voice mode. The runtime logs one harmless `_receive_audio` error per such connection (`../backend/voice-kit/05-gotchas.md` #39).
- **Typed turns go back over the data channel.** The service keeps the channel on `this.dataChannel`. `sendAppMessage(payload)` sends JSON and returns `false` when the channel is missing or not open. `useWebRTC().sendText(content)` builds the generated `StudentText` (`{v: 1, type: 'student_text', content}`) and sends it. The runtime enters it into the pipeline where STT output would be (`../backend/README.md`).
- **Patient mute.** `setRemoteAudioMuted(muted)` sets `muted` on the remote `<audio>` element. The flag survives `ontrack` re-creating the element and is reset on `closeConnection`. Only playback is muted: the speech analyser reads the MediaStream, so `isAgentSpeaking` (and with it the end settle) keeps working. The hook exposes it as `patientMuted` / `setPatientMuted`, and `endCall` resets it.

## Behavior notes

- **Anti-echo auto-mute** (Voice mode; a no-op without a local stream): the hook mutes the mic while `isAgentSpeaking` (detected via an `AnalyserNode` on the remote stream, debounced 500 ms — not `audio.onplay`, which fires at connection time). Without this, speaker output re-triggers the server-side VAD.
- **Timer**: the runtime is authoritative — drive the countdown from the `timer` game event. `SESSION_TIME_LIMIT_MINUTES` (`voiceConfig.ts`) must stay aligned with the backend's `SESSION_TIME_LIMIT_MINUTES` — a separate knob from the runtime's `IDLE_TIMEOUT_SECS` self-termination backstop.
- The service is a singleton — one active call per tab.

## Game events (generated types)

Everything BRIDGE pushes over the data channel is a `GameEvent` from `gameEvents.gen.ts`: `transcript_update`, `state_update`, `action_detected`, `timer`, `game_over`, each stamped `v: 1` and discriminated on `type`. The same file carries the one inbound message, `StudentText`, which is outside the `GameEvent` union.

**The channel carries the v1 envelope only** — `transcript_update` uses roles `student`/`patient`, never the kit's `user`/`assistant`.

The path from wire to UI is deliberately flat, with **one validation point**:

```
data channel → handleDataChannelMessage (JSON.parse only)
             → onGameEvent → createGameEventHandler → dispatch → gameReducer
```

`handleDataChannelMessage` drops only unparseable payloads (DEV-only
`console.warn`; a bad frame never ends the call) and forwards everything else
untouched as `unknown`. `createGameEventHandler` guards only "not a plain
object". Unknown `type` and `v !== 1` are dropped by the reducer's
`isAcceptable` and nowhere else — duplicating that check would let the two
definitions of "acceptable" drift apart.

Ordering the reducer relies on: connect → one authoritative `state_update`;
per turn `transcript_update{student}` → `action_detected`×N → `state_update` →
(`game_over`?) → `transcript_update{patient}`; `timer` at 1 Hz.

The file is generated from `runtime/bridge/events.py` and committed — never edit it by hand:

```bash
python scripts/gen_event_types.py           # regenerate
python scripts/gen_event_types.py --check   # what Backend CI runs
```
