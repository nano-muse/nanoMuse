// Exercise the actual pinned composer after the desktop staging patch.
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'
import { chatImagesSource, patchChatImages } from '../../desktop/scripts/chat-images.mjs'

const require = createRequire(import.meta.url)
const source = readFileSync(require.resolve('@deepseek-ai/dsh-client-ui-conversation/client'), 'utf8')
const patched = chatImagesSource(source)

class FileReader {
  async readAsDataURL(file) {
    const data = file.testPayload ?? Buffer.from(await file.arrayBuffer()).toString('base64')
    this.result = `data:${file.type};base64,${data}`
    this.onload()
  }
}

let client
const window = { __ModuleLoader__: { load({ factory }) {
  client = factory(id => id.startsWith('react') || id === '@deepseek-ai/cordis' ? require(id) : {})
} } }
runInNewContext(patched.replace('return module.exports;', 'return { ...module.exports, attachmentErrorText };'), {
  window, FileReader, atob, crypto, URL, setTimeout,
})
const encode = client.ConversationController.prototype.encodeImage

test('chat image staging is idempotent and rejects changed or duplicate hooks', () => {
  assert.equal(chatImagesSource(patched), patched)
  assert.throws(() => chatImagesSource(source.replace('async encodeImage(file)', 'async encode(file)')), /handling changed/)
  assert.throws(() => chatImagesSource(source + patched), /handling changed/)
})

test('staging stops on an unreviewed conversation version before touching the bundle', t => {
  const stage = mkdtempSync(join(tmpdir(), 'nm-chat-images-'))
  t.after(() => rmSync(stage, { recursive: true, force: true }))
  const root = join(stage, 'node_modules', '@deepseek-ai', 'dsh-client-ui-conversation')
  mkdirSync(root, { recursive: true })
  writeFileSync(join(root, 'package.json'), JSON.stringify({ version: 'unknown' }))
  assert.throws(() => patchChatImages(stage), /Review chat images/)
})

test('a WebP saved as .jpg reaches a chat prompt as the original WebP', async () => {
  const bytes = readFileSync(new URL('../assets/dragon-idle.webp', import.meta.url))
  const controller = Object.create(client.ConversationController.prototype, { ctx: { value: { get() {} } } })
  controller.draftAttachments = new Map()
  controller.fileUploads = { getSnapshot: () => ({}) }
  const [draft] = controller.createDrafts('chat', [new File([bytes], 'photo.jpg', { type: 'image/jpeg' })])
  try {
    let retire, image
    const session = {
      getSnapshot: () => ({ subagent: null }),
      beginSubmission({ onRetire }) { retire = onRetire; return { requestId: 'test' } },
      async prompt(content) {
        image = content[0]
        retire({ reason: 'observed', attachments: [image] })
        return { ok: true }
      },
    }
    const outcome = await controller.sendSession(session, '', [draft.id], 'queue')
    assert.equal(outcome.kind, 'success')
    assert.equal(image.type, 'image')
    assert.equal(image.mediaType, 'image/webp')
    assert.equal(image.name, 'photo.jpg')
    assert.deepEqual(Buffer.from(image.data, 'base64'), bytes)
  } finally {
    URL.revokeObjectURL(draft.previewUrl)
  }
})

test('chat uses the image signature without changing bytes or the display name', async () => {
  for (const [header, expected] of [
    ['\xff\xd8\xff\xe1', 'image/jpeg'],
    ['\x89PNG\r\n\x1a\n', 'image/png'],
    ['GIF87a', 'image/gif'],
    ['GIF89a', 'image/gif'],
    ['RIFF\x10\0\0\0WEBP', 'image/webp'],
  ]) {
    const bytes = Buffer.from(header + 'payload', 'latin1')
    for (const type of ['image/jpeg', 'image/png', 'image/webp', 'image/gif']) {
      const result = await encode(new File([bytes], 'photo.jpg', { type }))
      assert.equal(result.mediaType, expected)
      assert.equal(result.name, 'photo.jpg')
      assert.equal(result.data, bytes.toString('base64'))
    }
  }
})

test('an absent or legacy desktop MIME still stages a supported picture, not a path', async () => {
  const bytes = readFileSync(new URL('../assets/dragon-idle.webp', import.meta.url))
  const controller = Object.create(client.ConversationController.prototype)
  controller.draftAttachments = new Map()
  controller.beginFileUpload = () => {}
  for (const type of ['', 'application/octet-stream', 'image/jpg', 'image/pjpeg', 'image/x-png']) {
    const file = new File([bytes], 'photo.JPEG', { type })
    const [draft] = controller.createDrafts('chat', [file])
    try {
      assert.equal(draft.kind, 'image')
      assert.equal((await encode(file)).mediaType, 'image/webp')
    } finally {
      if (draft.previewUrl) URL.revokeObjectURL(draft.previewUrl)
    }
  }
  for (const [name, type] of [['report', ''], ['report.txt', ''], ['photo.jpg', 'text/plain'], ['photo.svg', 'image/svg+xml']]) {
    const file = new File([bytes], name, { type })
    assert.equal(controller.createDrafts('chat', [file])[0].kind, 'file')
  }
})

test('unknown or incomplete signatures stay subject to Host validation, with the image allowlist intact', async () => {
  for (const header of ['', 'RIFF1234WAVE', 'GIF89', '\xff\xd8', '\x89PNG', '<svg/>']) {
    const file = new File([Buffer.from(header, 'latin1')], '', { type: 'image/jpeg' })
    const result = await encode(file)
    assert.equal(result.mediaType, 'image/jpeg')
    assert.equal(result.name, undefined)
  }
  await assert.rejects(encode(new File(['GIF89a'], 'file.txt', { type: 'text/plain' })), client.UnsupportedImageMediaTypeError)
  const malformed = await encode({ type: 'image/jpeg', name: '', testPayload: 'invalid%' })
  assert.equal(malformed.mediaType, 'image/jpeg')
  assert.equal(malformed.data, 'invalid%')
})

test('unreadable images, type mismatches and size limits have separate messages', () => {
  // Resolve the same injected translator a bound session supplies to InputBar.
  const start = patched.indexOf('const registerComposerBar =')
  const end = patched.indexOf('}, InputBar);', start) + '}, InputBar);'.length
  const { nmImageT } = runInNewContext(patched.slice(start, end) + '\nregisterComposerBar()', {
    slots: { register: ({ inject }) => inject('chat') }, NS: 'conversation', InputBar: {},
    ctx: { locale: { bind: ns => key => `${ns}.${key}` } },
    concreteConversation: () => ({}), inputHub: { shell: () => ({}), inputTriggers() {} },
    hostPathBridge() {}, stopShortcut: {}, submissionPolicy: {}, ABSENT_MENU_LAUNCHER: {},
  })
  const text = reason => client.attachmentErrorText((key, args) => args?.size ?? key, reason, {
    maxImageBytes: 20 * 1024 * 1024, maxImageDimension: 8192,
  }, nmImageT)
  assert.equal(text('INVALID_IMAGE'), 'nanomuse.cpImageUnreadable')
  assert.equal(text('INVALID_IMAGE_BASE64'), 'nanomuse.cpImageUnreadable')
  assert.equal(text('IMAGE_TYPE_MISMATCH'), 'nanomuse.cpImageMismatch')
  assert.equal(text('UNSUPPORTED_IMAGE_TYPE'), 'image.unsupportedType')
  assert.equal(text('IMAGE_TOO_LARGE'), '20MB')
  assert.equal(text('IMAGE_DIMENSION_TOO_LARGE'), 8192)
  assert.equal(text('IMAGE_TOO_MANY_PIXELS'), 'image.tooManyPixels')
  assert.equal(client.attachmentErrorText(key => key, 'INVALID_IMAGE'), 'image.sendFailed')
  assert.equal(client.attachmentErrorText(key => key, 'IMAGE_TYPE_MISMATCH'), 'image.sendFailed')
})
