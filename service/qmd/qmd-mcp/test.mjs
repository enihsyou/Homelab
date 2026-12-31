import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { mkdir, rename, unlink, writeFile, utimes, symlink } from 'node:fs/promises'
import { once } from 'node:events'
import { openIndex, preferRecent, read, recent, ready, search, update } from './memory.mjs'
import { changedCollections } from './syncthing.mjs'
import { foldersFrom } from './folders.mjs'

const item = { dir: 'project', id: 'qmd-project', include: ['notes/*.md'] }
const { Project } = foldersFrom({ Project: item })
assert.equal(Project.path, '/receive/project')
assert.throws(() => foldersFrom({ Project: item, Copy: { ...item, dir: 'copy' } }))
assert.throws(() => foldersFrom({ Project: item, Copy: { ...item, id: 'other' } }))
for (const include of [[], ['../outside.md'], ['**/*'], ['/absolute.md'], ['*.txt']]) {
  assert.throws(() => foldersFrom({ Project: { ...item, include } }))
}

const collect = changedCollections({ trial: { id: 'folder' }, Project })
assert.deepEqual([...collect([
  { type: 'LocalIndexUpdated', data: { folder: Project.id } },
  { type: 'StateChanged', data: { folder: Project.id, to: 'idle' } },
])], ['Project'])
const state = to => ({ type: 'StateChanged', data: { folder: 'folder', to } })
const change = { type: 'LocalIndexUpdated', data: { folder: 'folder' } }
assert.equal(collect([state('scanning'), state('idle')]).size, 0)
assert.equal(collect([state('syncing'), change, change]).size, 0)
assert.deepEqual([...collect([state('sync-preparing'), state('idle')])], ['trial'])
assert.equal(collect([state('idle')]).size, 0)
assert.deepEqual([...collect([change, state('idle')])], ['trial'])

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
  assert.doesNotMatch(raw, /excludedcontent/)
  calls.push(input)
  if (limited) res.writeHead(429)
  res.end(JSON.stringify({ model, data: input.map((_, index) => ({ index, embedding: Array(1024).fill(0.1) })) }))
}).listen(0, '127.0.0.1')
await once(api, 'listening')
process.env.QMD_EMBED_KEY = 'synthetic'
const path = '/tmp/notes'
const folder = { path, id: 'trial', include: 'all' }
await mkdir(path + '/.stfolder', { recursive: true })
await mkdir(path + '/嵌套')
const persona = { path: '/tmp/dotfiles', id: 'dotfiles', include: [
  'personas/USER.md', 'personas/lore/*.md', 'personas/genki-kanojo/SOUL.md',
  'personas/genki-kanojo/MEMORY.md', 'personas/genki-kanojo/journal/*.md', 'personas/genki-kanojo/lore/*.md',
] }
const personas = persona.path + '/personas'
for (const dir of ['genki-kanojo/journal', 'genki-kanojo/lore', 'other', 'lore']) {
  await mkdir(personas + '/' + dir, { recursive: true })
}
const project = { ...Project, path: '/tmp/project' }
await mkdir(project.path + '/notes', { recursive: true })
await writeFile(project.path + '/notes/example.md', 'projectword')
await writeFile(project.path + '/other.md', 'excludedcontent')
const store = await openIndex('/tmp/index.sqlite', { trial: folder, Persona: persona, Project: project },
  `http://127.0.0.1:${api.address().port}/v1#BAAI/bge-m3`)
const original = path + '/嵌套/note.md'
const source = 'qmd://trial/嵌套/note.md'
const active = () => store.internal.getActiveDocumentPaths('trial')
const embed = () => store.embed({ collection: 'trial' })
const scan = () => update(store, 'trial')
let deleted = false
const rest = async route => ({
  'config/folders/trial': { type: 'receiveonly', path },
  'db/status': { state: 'idle', remoteSequence: { peer: 1 }, needTotalItems: 0, pullErrors: 0, receiveOnlyTotalItems: 0, ignorePatterns: true },
  'db/file': { local: { deleted }, global: { deleted } },
})[route]

try {
  const old = { source: 'qmd://trial/old.md', time: '2026-01-01', body: '行情延迟 周末' }
  const newer = { ...old, source: 'qmd://trial/new.md', time: '2026-01-02' }
  const unrelated = { ...newer, body: '周末出游', time: '2026-01-03' }
  const other = { ...newer, source: 'qmd://other/new.md', time: '2026-01-04' }
  const hits = [old, unrelated, other, newer]
  assert.deepEqual(await preferRecent(store, hits, ['行情', '延迟', '周末']), [newer, old, unrelated, other])
  assert.deepEqual(await preferRecent(store, hits, ['周末']), [unrelated, old, other, newer])
  assert.deepEqual(await preferRecent(store, hits, ['semantic']), hits)

  const correction = path + '/correction.md'
  await writeFile(correction, 'metadata'.repeat(50) + '\n行情 延迟 午休 周末 两分钟')
  await utimes(correction, new Date('2026-01-06'), new Date('2026-01-06'))
  await scan()
  const promoted = await preferRecent(store, [old], ['行情', '延迟', '周末', '两分钟'])
  assert.equal(promoted[0].source, 'qmd://trial/correction.md')
  assert.equal(promoted[1], old)
  const correctionHit = (await search(store, '行情 延迟 周末', 'trial')).results[0]
  assert.equal(correctionHit.date, '2026-01-06')
  assert.match(correctionHit.excerpt, /两分钟/)
  const today = { by: 'activity', since: '2026-01-06', until: '2026-01-06' }
  const beforeRecent = calls.length
  const [entry] = recent(store, today).results
  assert.equal(entry.source, correctionHit.source)
  assert.equal(entry.activityAt, '2026-01-06T00:00:00.000Z')
  assert.equal(recent(store, { until: '2000-01-01' }).total, 0)
  assert.throws(() => recent(store, { ...today, since: '2026-01-07' }), /invalid_range/)
  assert.equal(calls.length, beforeRecent)
  await unlink(correction)
  await scan()

  assert.equal(recent(store, today).total, 0)
  await writeFile(original, 'beforeword https://example.org 192.168.1.1')
  await symlink(original, path + '/link.md')
  assert.equal((await scan()).indexed, 1)
  assert.equal((await embed()).chunksEmbedded, 1)
  assert.ok(calls.flat().some(text => text.includes('192.168.1.1')))
  assert.equal((await search(store, 'beforeword')).results[0].source, source)
  const beforeQuery = calls.length
  await search(store, 'Bearer authentication')
  assert.ok(calls.slice(beforeQuery).flat().some(text => text.includes('Bearer authentication')))
  assert.equal((await read(store, source, 0, 3)).text, 'bef')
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

  await writeFile(original, '')
  await scan()
  await assert.rejects(read(store, source))
  await writeFile(original, 'afterword')
  await scan()
  assert.equal((await store.searchLex('beforeword')).length, 0)
  limited = true
  const beforeLimit = calls.length
  await embed().catch(() => {})
  assert.ok(calls.length > beforeLimit)
  const fallback = await search(store, 'afterword')
  assert.equal(fallback.results.length, 1)
  assert.match(fallback.results[0].date, /^\d{4}-\d{2}-\d{2}$/)
  limited = false
  await scan()
  assert.equal((await embed()).chunksEmbedded, 1)

  await writeFile(original, 'recoverword')
  await scan()
  await embed()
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
  const memories = ['USER.md', 'genki-kanojo/SOUL.md', 'genki-kanojo/MEMORY.md', 'genki-kanojo/journal/2026-12-28.md',
    'genki-kanojo/lore/pets.md', 'lore/README.md', 'lore/home.md']
  for (const file of memories) await writeFile(personas + '/' + file, 'personaword PASSWORD=example')
  await writeFile(persona.path + '/AGENTS.md', 'excludedcontent')
  for (const file of ['README.md', 'genki-kanojo/AGENTS.md', 'other/MEMORY.md', 'other/SOUL.md',
    'genki-kanojo/journal/test.tmp.md', 'lore/test.sync-conflict-1.md']) {
    await writeFile(personas + '/' + file, 'excludedcontent')
  }
  assert.equal((await update(store, 'Persona')).indexed, memories.length)
  await store.embed({ collection: 'Persona' })
  assert.ok(calls.flat().some(text => text.includes('PASSWORD=example')))
  const resultSet = await search(store, 'personaword', 'Persona')
  assert.equal(resultSet.mode, 'hybrid')
  assert.equal(resultSet.results.length, 3)
  assert.deepEqual(store.internal.getActiveDocumentPaths('Persona').sort(),
    memories.map(file => 'personas/' + file).sort())
  await assert.rejects(read(store, 'qmd://Persona/personas/other/MEMORY.md'))
  assert.match((await read(store, 'qmd://Persona/personas/USER.md')).text, /^personaword/)
  await assert.rejects(read(store, 'qmd://Persona/../personas/genki-kanojo/MEMORY.md'))
  assert.match((await read(store, resultSet.results[0].source)).text, /personaword/)
  assert.equal((await update(store, 'Persona')).unchanged, memories.length)
  assert.equal((await update(store, 'Project')).indexed, 1)
  await store.embed({ collection: 'Project' })
  assert.equal((await read(store, 'qmd://Project/notes/example.md')).text, 'projectword')
  await assert.rejects(read(store, 'qmd://Project/other.md'))
  const page = recent(store, { collection: 'Persona', limit: 2 })
  assert.equal(page.total, memories.length)
  assert.equal(page.results.length, 2)
  assert.ok(page.results[0].indexedAt >= page.results[1].indexedAt)
  assert.match((await read(store, page.results[0].source)).text, /^personaword/)

  const codex = await openIndex('/tmp/codex.sqlite', { 'codex-mac': folder })
  for (const time of ['15-59-59', '16-00-00']) {
    await writeFile(path + '/2026-01-05T' + time + '-summary.md', '# Session')
  }
  await update(codex, 'codex-mac')
  const sessions = recent(codex, today)
  assert.equal(sessions.total, 1)
  assert.equal(sessions.results[0].activityAt, '2026-01-05T16:00:00.000Z')
  const latest = recent(codex, { limit: 1 })
  assert.equal(latest.total, 2)
  assert.equal(latest.results[0].source, sessions.results[0].source)
  await codex.close()
  console.log('PASS', { requests: calls.length, staleVectorsRemoved: result.staleVectorsRemoved })
} finally {
  api.close()
  await store.close()
}
