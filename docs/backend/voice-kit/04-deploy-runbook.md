# Deploy runbook

Ordered steps for the first deploy into a new account, plus the failure table. The infra block validates **only at deploy time** — none of it is exercised by tests.

## 1. Put secrets in SSM

For each enabled provider that needs a key (`OPENROUTER_API_KEY`, `INWORLD_API_KEY`, `TOGETHER_API_KEY`). The AWS-backed providers — Transcribe, Bedrock, Polly — need none: they sign with the execution role, and `AWS_BEDROCK_BASE_URL` is a public endpoint set as plain env config.

```sh
npx ampx sandbox secret set OPENROUTER_API_KEY     # Amplify-managed path
```

Match the names/prefixes you pass as `secretsFromSsm` / `secretsSsmPrefixes`.

## 2. Local build smoke (the pre-deploy gate)

```sh
cd <docker-context>
docker build --platform linux/arm64 -f Dockerfile.voice -t voice-kit .
docker run --rm -p 8080:8080 voice-kit
curl localhost:8080/ping        # expect a healthy response
```

A green `/ping` proves: the dependency set resolves on ARM64, `cv2`/`libGL` are satisfied, and the app module (your wrapper or `voice_kit.runtime`) imports. This is exactly the failure class that only surfaces in the image.

## 3. Deploy

```sh
npx ampx sandbox        # or your pipeline-deploy
```

Watch for the AgentCore runtime reaching **READY** in the console.

## 4. Post-deploy checklist

1. `/start` returns `runtime_session_id` (40 chars) **and exactly one `ice_servers` entry** carrying all three of its URIs — an empty list means the API role's KVS grants or `KVS_CHANNEL_PREFIX` / `KVS_CHANNEL_COUNT` are wrong (check API logs for the warning), and more than one means the router stopped narrowing with `browser_ice_servers`. The probe below checks both. The pool itself: `aws kinesisvideo list-signaling-channels --channel-name-condition ComparisonOperator=BEGINS_WITH,ComparisonValue=<stackName>-signaling- --query 'length(ChannelInfoList)'` prints `128`, and the runtime and control-plane logs name a different channel (`Fetched N KVS ICE server(s) for channel …`) from session to session.
2. Run the probe. It drives one `start` → `signal` → `end` round trip against the deployed function URL and gates on **≥1 `typ relay` candidate and 0 non-relay** in the answer, ICE `connected`, and one v1 data-channel event. Non-zero exit on any failure, so it gates a deploy directly.

   ```sh
   python scripts/cloud_voice_probe.py         # --api-base overrides amplify_outputs.json
   python scripts/cloud_voice_probe.py --turn  # + one typed turn through the referee and patient
   ```

   `--turn [TEXT]` goes on to send one typed student turn (`student_text`) after connecting, and requires an `action_detected` / patient `transcript_update` round trip within 60 s. It is the only way to exercise the LLM half of a turn without a browser, and it leaves one `[usage] label=referee` and one `label=patient` line in the runtime log group, which the token-usage query reads (`02-configuration.md`). Run it after any deploy that touches the LLM, the referee or their config.

   The "at least one" half is not optional. The check this replaced was `grep 'a=candidate' | grep -v relay` comes back empty, which also passes on an answer carrying **zero** candidates — the exact shape of a runtime that gathered no relay candidate at all. That vacuous pass is how the Aug 2026 ICE outage went unnoticed for three days.

   The probe also gathers its own relay candidate from the same KVS credentials before it signals, as a control: a laptop that gets an allocation while the runtime does not means the URIs and creds are healthy and the failure is specific to AgentCore's network.

   **Mandatory now that local dev mode exists** — local mode deliberately skips the relay-only filter, so a change verified only on localhost has never exercised the TURN path (see [`../local-dev.md`](../local-dev.md)).
3. A real call connects: ICE reaches `connected` within ~10 s, you hear TTS, and transcript turns arrive on the data channel.
4. CloudWatch (runtime log group): no `UnrecognizedClientException`, no `set_wakeup_fd`, no `Missing module: cv2`.
5. If you registered a transcript handler: turns appear in your store *during* the call, and `/end` returns them.
6. Reconnect drill: kill the network mid-call; the UI should retry with a fresh `runtime_session_id` and the agent should resume with prior context.

## 5. Rollback / teardown

- Rollback: redeploy the previous branch/commit (image + infra roll together). The runtime is stateless between sessions — nothing to migrate.
- Teardown: destroy the stack (`npx ampx sandbox delete` or pipeline teardown). The KVS channel pool deletes with it; ECR images may linger per your retention.

## Symptom → cause table

| Symptom | Likely cause | Gotcha |
|---|---|---|
| Browser shows bare "Network Error" on `/signal` | Unhandled control-plane exception → CORS-less 500 (missing `register_exception_handlers`, or an unwrapped botocore error); or `runtime_session_id` < 33 chars (`ParamValidationError`) | #22, #5 |
| ICE stalls forever; runtime logs "403 Forbidden IP" | Browser built its peer connection without its own `ice_servers` (empty list from `/start`, or missing API-role KVS grants) | #9 |
| `UnrecognizedClientException` in runtime logs, `/signal` 502 | Static `AWS_ACCESS_KEY_ID`/`SECRET` injected into the runtime env, shadowing the task role | #1 |
| Call connects, agent silent, no audio track in answer | Pipeline/transport built after `get_answer()` (regression in the connection callback) | #16 |
| Call connects, agent replies in transcript but no audio | TTS emitting bare `AudioRawFrame`s (dropped by the output transport); or Polly IAM has `SynthesizeSpeech` instead of `StartSpeechSynthesisStream` | #17, #2 |
| Nothing ever transcribes | Gating on `UserStartedSpeakingFrame` instead of `VADUserStartedSpeakingFrame`, or `VADProcessor` missing from the chain | #18 |
| First word of each utterance missing | Pre-roll disabled/shrunk (`STT_PREROLL_MS`) | #19 |
| Pipeline dies: "set_wakeup_fd only works in main thread" | `PipelineRunner` signal handling enabled on the daemon loop | #15 |
| Container crash at start: `ImportError: Missing module: cv2` / `libGL.so.1` | Image missing `libgl1`/`libglib2.0-0` (edited Dockerfile apt list) | #26 |
| Pipeline freezes right after the answer returns | Event loop not `run_forever` in the daemon thread | #14 |
| Duplicate transcript turns after a reconnect | One-pipeline-per-session guard removed/broken | #20 |
| Bedrock 403 InvalidSignature | Payload re-serialized between signing and sending (`json=` instead of `data=body`), or manual `Host` header | #3 |
| Random reconnects "lose" the conversation | uvicorn workers > 1 sharding in-process state | #7 |
