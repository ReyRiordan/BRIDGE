import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { App, Stack } from 'aws-cdk-lib'
import { Template } from 'aws-cdk-lib/assertions'
import {
  Code,
  Function as LambdaFunction,
  Runtime as LambdaRuntime,
} from 'aws-cdk-lib/aws-lambda'
import { describe, expect, test } from 'vitest'
import { KVS_CHANNEL_COUNT, kvsChannelName } from './constants'
import { addVoiceRuntime } from './voice-runtime'

// Guards the module's shape — that `backend.ts` has something importable to call.
test('exports addVoiceRuntime', () => {
  expect(typeof addVoiceRuntime).toBe('function')
})

// Local dev mode must be un-deployable. This is the first of two independent
// locks: the container env carries neither flag, so the runtime can never be
// started in local mode from infra. (The second lock lives in
// VoiceKitSettings, which refuses BRIDGE_LOCAL when ENV=production.)
test('never injects the local-dev flags into the runtime container', () => {
  const source = readFileSync(new URL('./voice-runtime.ts', import.meta.url), 'utf8')

  expect(source).not.toContain('BRIDGE_LOCAL')
  expect(source).not.toContain('VOICE_INVOKER')
})

// AWS_BEDROCK_BASE_URL picks the Bedrock endpoint, and the two OpenAI-compatible
// endpoints authorize on different actions. A missing grant is an AccessDenied
// on every LLM call, found only after a deploy — so both stay granted.
test('grants both Bedrock chat-completions endpoints', () => {
  const source = readFileSync(new URL('./voice-runtime.ts', import.meta.url), 'utf8')

  expect(source).toContain("'bedrock-mantle:CreateInference'")
  expect(source).toContain("'bedrock:InvokeModel'")
  // Cross-region inference profiles route to the model in any region.
  expect(source).toContain("'arn:aws:bedrock:*::foundation-model/*'")
})

// --- KVS channel pool: a real synth -----------------------------------------
// Synth needs no docker: the image asset is only staged, so a one-file context
// keeps it fast and leaves the repo out of it. The account and region are
// pinned so the wildcard ARN resolves to a plain string.
describe('KVS signaling-channel pool', () => {
  const prefix = 'bridge-test-signaling'

  function synth(channelCount?: number) {
    const dockerContext = mkdtempSync(join(tmpdir(), 'voice-ctx-'))
    writeFileSync(join(dockerContext, 'Dockerfile.voice'), 'FROM scratch\n')
    const app = new App()
    const stack = new Stack(app, 'Test', {
      env: { account: '123456789012', region: 'us-east-1' },
    })
    const apiFn = new LambdaFunction(stack, 'Api', {
      runtime: LambdaRuntime.PYTHON_3_11,
      handler: 'index.handler',
      code: Code.fromInline('def handler(e, c): pass'),
    })
    addVoiceRuntime({
      stack,
      dockerContext,
      channelPrefix: prefix,
      channelCount,
      invokers: [apiFn],
    })
    return Template.fromStack(stack)
  }

  const template = synth(KVS_CHANNEL_COUNT)
  const poolArn = `arn:aws:kinesisvideo:us-east-1:123456789012:channel/${prefix}-*/*`

  test('creates KVS_CHANNEL_COUNT uniquely named channels in kvsChannelName format', () => {
    const channels = Object.values(
      template.findResources('AWS::KinesisVideo::SignalingChannel'),
    )
    expect(channels).toHaveLength(KVS_CHANNEL_COUNT)
    const names = channels.map((c) => c.Properties.Name as string)
    expect(new Set(names).size).toBe(KVS_CHANNEL_COUNT)
    expect([...names].sort()).toEqual(
      Array.from({ length: KVS_CHANNEL_COUNT }, (_, i) => kvsChannelName(prefix, i)).sort(),
    )
    for (const c of channels) expect(c.Properties.Type).toBe('SINGLE_MASTER')
  })

  test('grants the three KVS actions on one wildcard ARN to both roles', () => {
    const kvsStatements = Object.values(template.findResources('AWS::IAM::Policy'))
      .flatMap((p) => p.Properties.PolicyDocument.Statement)
      .filter((st) => [st.Action].flat().some((a: string) => a.startsWith('kinesisvideo:')))
    // One statement on the runtime role, one on the API role.
    expect(kvsStatements).toHaveLength(2)
    for (const st of kvsStatements) {
      expect([...[st.Action].flat()].sort()).toEqual([
        'kinesisvideo:DescribeSignalingChannel',
        'kinesisvideo:GetIceServerConfig',
        'kinesisvideo:GetSignalingChannelEndpoint',
      ])
      expect(st.Resource).toBe(poolArn)
    }
  })

  test('hands both sides the prefix and count, and never KVS_CHANNEL_NAME', () => {
    const expected = { KVS_CHANNEL_PREFIX: prefix, KVS_CHANNEL_COUNT: String(KVS_CHANNEL_COUNT) }
    const [runtime] = Object.values(template.findResources('AWS::BedrockAgentCore::Runtime'))
    expect(runtime.Properties.EnvironmentVariables).toMatchObject(expected)
    const [fn] = Object.values(template.findResources('AWS::Lambda::Function'))
    expect(fn.Properties.Environment.Variables).toMatchObject(expected)

    expect(JSON.stringify(template.toJSON())).not.toContain('KVS_CHANNEL_NAME')
    const source = readFileSync(new URL('./voice-runtime.ts', import.meta.url), 'utf8')
    expect(source).not.toContain('KVS_CHANNEL_NAME')
  })

  test('defaults to a one-channel pool so the module stands alone', () => {
    const single = synth()
    single.resourceCountIs('AWS::KinesisVideo::SignalingChannel', 1)
    single.hasResourceProperties('AWS::KinesisVideo::SignalingChannel', {
      Name: kvsChannelName(prefix, 0),
    })
  })
})
