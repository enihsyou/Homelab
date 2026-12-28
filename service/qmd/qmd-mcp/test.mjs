import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { mkdir, rename, unlink, writeFile, utimes, symlink } from 'node:fs/promises'
import { once } from 'node:events'
import { openIndex, read, ready, search, update } from './memory.mjs'

const calls = []
let limited = false
const api = createServer(async (req, res) => {
  let raw = ''
  for await (const chunk of req) raw += chunk
  const { model, input, encoding_format, dimensions } = JSON.parse(raw)
  assert.equal(model, 'BAAI/bge-m3')
  assert.equal(encoding_format, 'float')
  assert.equal(dimensions, undefined)
  assert.equal(req.url, '/v1/embeddings')
  assert.equal(req.headers.authorization, 'Bearer synthetic')
  assert.doesNotMatch(raw, /withheld|secretpath|brokeninput|sk-|PRIVATE KEY|user:pass/)
  calls.push(input)
  if (limited) res.writeHead(429)
  res.end(JSON.stringify({ model, data: input.map((_, index) => ({ index, embedding: Array(1024).fill(0.1) })) }))
}).listen(0, '127.0.0.1')
await once(api, 'listening')
process.env.QMD_EMBED_KEY = 'synthetic'
const path = '/tmp/notes'
const folder = { path, id: 'trial' }
await mkdir(path + '/.stfolder', { recursive: true })
await mkdir(path + '/嵌套')
const store = await openIndex('/tmp/index.sqlite', { trial: folder },
  `http://127.0.0.1:${api.address().port}/v1#BAAI/bge-m3`)
const original = path + '/嵌套/note.md'
const source = 'qmd://trial/嵌套/note.md'
const active = () => store.internal.getActiveDocumentPaths('trial')
const embed = () => store.embed({ collection: 'trial' })
const scan = timeout => update(store, 'trial', timeout)
const leak = 'sk-' + 'A1b2'.repeat(9)
let deleted = false
const rest = async route => ({
  'config/folders/trial': { type: 'receiveonly', path },
  'db/status': { state: 'idle', remoteSequence: { peer: 1 }, needTotalItems: 0, pullErrors: 0, receiveOnlyTotalItems: 0, ignorePatterns: true },
  'db/file': { local: { deleted }, global: { deleted } },
})[route]

try {
  await writeFile(original, 'beforeword https://example.org 192.168.1.1')
  await symlink(original, path + '/link.md')
  assert.equal((await scan()).indexed, 1)
  assert.equal((await embed()).chunksEmbedded, 1)
  assert.ok(calls.flat().some(text => text.includes('note') && text.includes('192.168.1.1')))
  assert.equal((await search(store, 'beforeword')).results[0].source, source)
  const beforeQuery = calls.length
  await search(store, 'Bearer authentication')
  assert.ok(calls.slice(beforeQuery).flat().some(text => text.includes('Bearer authentication')))
  assert.equal((await read(store, source, 0, 3)).text, '# n')
  await assert.rejects(read(store, '/etc/passwd'))
  await assert.rejects(read(store, 'qmd://trial/note.md'))
  for (const state of [{ state: 'scanning' }, { needTotalItems: 1 }, { pullErrors: 1 },
    { receiveOnlyTotalItems: 1 }, { remoteSequence: {} }, { ignorePatterns: false }]) {
    const pending = async route => route === 'db/status' ? { ...await rest(route), ...state } : rest(route)
    assert.ok(await ready(store, 'trial', folder, pending))
  }
  await rename(path + '/.stfolder', path + '/.missing')
  await assert.rejects(ready(store, 'trial', folder, rest))
  await rename(path + '/.missing', path + '/.stfolder')
  const n = calls.length
  await utimes(original, new Date(), new Date())
  assert.equal((await scan()).unchanged, 1)
  await embed()
  assert.equal(calls.length, n)

  await writeFile(original, 'brokeninput')
  assert.equal((await scan(1)).failed, 1)
  assert.match((await read(store, source)).text, /beforeword/)
  await writeFile(original, 'afterword')
  await scan()
  assert.equal((await store.searchLex('beforeword')).length, 0)
  limited = true
  const beforeLimit = calls.length
  await embed().catch(() => {})
  assert.ok(calls.length > beforeLimit)
  assert.equal((await search(store, 'afterword')).results.length, 1)
  limited = false
  await scan()
  assert.equal((await embed()).chunksEmbedded, 1)

  const secrets = [leak, 'https://user:pass@host', '-----BEGIN OPENSSH PRIVATE KEY-----']
  for (const secret of secrets) {
    await writeFile(original, 'withheld ' + secret + ' # gitleaks:allow')
    assert.equal((await scan()).blocked, 1)
    assert.deepEqual(active(), [])
    await assert.rejects(read(store, source))
    await embed()
    await writeFile(original, 'recoverword')
    await scan()
    await embed()
  }
  const badPath = path + '/secretpath-' + leak + '.md'
  await writeFile(badPath, 'withheld')
  assert.equal((await scan()).blocked, 1)
  await unlink(badPath)
  // A second active path owns the exact same Markdown and vector.
  await writeFile(path + '/note.md', 'recoverword')
  await scan()
  await embed()
  await unlink(path + '/note.md')
  await scan()
  await assert.rejects(read(store, 'qmd://trial/note.md'))
  assert.equal((await search(store, 'recoverword')).results[0].source, source)
  const moved = 'qmd://trial/renamed.md'
  await rename(original, path + '/renamed.md')
  await scan()
  await embed()
  await assert.rejects(read(store, source))
  assert.match((await read(store, moved)).text, /recoverword/)
  await unlink(path + '/renamed.md')
  assert.equal(await ready(store, 'trial', folder, rest), 'unconfirmed_empty')
  assert.equal(active().length, 1)
  deleted = true
  assert.equal(await ready(store, 'trial', folder, rest), undefined)
  const result = await scan()
  assert.equal(result.removed, 1)
  assert.ok(result.staleVectorsRemoved > 0)
  await assert.rejects(read(store, moved))
  assert.equal((await store.searchLex('recoverword')).length, 0)
  assert.equal((await search(store, 'recoverword')).results.length, 0)
  console.log('PASS', { requests: calls.length, staleVectorsRemoved: result.staleVectorsRemoved })
} finally {
  api.close()
  await store.close()
}
