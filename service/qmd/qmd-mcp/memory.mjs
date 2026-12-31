import { createStore } from '@tobilu/qmd'
import glob from 'fast-glob'
import { lstat } from 'node:fs/promises'

export const model = 'https://api.siliconflow.cn/v1#BAAI/bge-m3'
const ignore = ['**/{node_modules,vendor,dist,build,attachments,Attachments,assets,附件,回收站,临时文件,tmp,temp}/**',
  '**/*.sync-conflict-*', '**/~*', '**/*.tmp.md']

function selection(include) {
  if (include === 'all') return { pattern: '**/*.[mM][dD]', ignore }
  const pattern = include.length === 1 ? include[0] : '{' + include.join(',') + '}'
  return { pattern, ignore }
}

export async function openIndex(dbPath, folders, embed = model) {
  const collections = Object.fromEntries(Object.entries(folders).map(([name, { path, include }]) =>
    [name, { path, ...selection(include) }]))
  return createStore({ dbPath, config: {
    collections, models: { embed, embedOptions: { apiKeyEnv: 'QMD_EMBED_KEY' } },
  } })
}

export function recent(store, { collection, since, until, by = 'indexed', limit = 10 } = {}) {
  const start = since ? Date.parse(since + 'T00:00:00+08:00') : -Infinity
  const end = until ? Date.parse(until + 'T23:59:59.999+08:00') : Infinity
  if (start > end) throw new Error('invalid_range')

  // QMD retains the path creation time when a file changes, and shares content across paths.
  const rows = store.internal.db.prepare(`
    SELECT 'qmd://' || d.collection || '/' || d.path AS source, d.title,
           max(d.created_at, c.created_at) AS indexedAt, d.modified_at AS modifiedAt
    FROM documents d JOIN content c USING (hash)
    WHERE d.active = 1 AND (? IS NULL OR d.collection = ?)
    ORDER BY source
  `).all(collection ?? null, collection ?? null)

  const matches = []
  for (const { source, title, indexedAt, modifiedAt } of rows) {
    const activityAt = sessionTime(source) ?? modifiedAt
    const time = Date.parse(by === 'indexed' ? indexedAt : activityAt)
    if (time >= start && time <= end) matches.push({ source, title, indexedAt, activityAt, time })
  }
  matches.sort((a, b) => b.time - a.time || Date.parse(b.activityAt) - Date.parse(a.activityAt))
  const results = matches.slice(0, limit).map(({ time, ...entry }) => entry)
  return { by, total: matches.length, results }
}

export async function ready(store, name, { path, id, include }, rest) {
  for (const dir of [path, path + '/.stfolder']) {
    if (!(await lstat(dir)).isDirectory()) return 'missing_marker'
  }
  const config = await rest('config/folders/' + id)
  if (config.paused || config.path !== path || config.type !== 'receiveonly') return 'folder_config'
  const status = await rest('db/status', { folder: id })
  if (!Object.values(status.remoteSequence ?? {}).some(seq => seq > 0)) return 'initial_sync'
  if (status.state !== 'idle' || status.needTotalItems !== 0 || status.pullErrors !== 0 ||
      status.receiveOnlyTotalItems !== 0 || status.invalid || status.error ||
      status.errors || status.watchError || !status.ignorePatterns) return 'sync_pending'

  const { pattern, ignore } = selection(include)
  const files = await glob(pattern, { cwd: path, ignore, followSymbolicLinks: false })
  if (files.length) return
  const previous = store.internal.getActiveDocumentPaths(name)
  if (!previous.length) return 'empty'
  for (const file of previous) {
    const { local, global } = await rest('db/file', { folder: id, file })
    if (!local?.deleted || !global?.deleted) return 'unconfirmed_empty'
  }
}

export async function update(store, name) {
  const result = await store.update({ collections: [name] })
  const { indexed, updated, unchanged, removed, skipped, staleVectorsRemoved } = result
  return { indexed, updated, unchanged, removed, skipped, staleVectorsRemoved }
}

const segmenter = new Intl.Segmenter('zh', { granularity: 'word' })

function keywords(query) {
  const terms = new Set()
  for (const { segment, isWordLike } of segmenter.segment(query.toLowerCase())) {
    if (isWordLike && segment.length > 1) terms.add(segment)
  }
  return [...terms]
}

function sessionTime(source) {
  // Codex can regenerate all summaries together. Their mtimes then describe the batch.
  const session = source.match(/^qmd:\/\/codex-[^/]+\/(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})-/)
  if (session) return session[1] + 'T' + session.slice(2).join(':') + '.000Z'
}

async function datedHit(store, hit) {
  const source = hit.file ?? hit.filepath
  const time = sessionTime(source) ?? (await store.get(source, { includeBody: false })).modifiedAt
  return { source, time, body: hit.body, chunk: hit.bestChunk }
}

export async function preferRecent(store, hits, terms) {
  if (!hits.length) return hits
  const first = hits[0]
  const text = first.body.toLowerCase()
  const matched = terms.filter(term => text.includes(term))
  if (!matched.length) return hits

  // A single generic word is only useful as a tie-breaker among the top three.
  const collection = first.source.split('/')[2]
  const candidates = matched.length === 1 ? hits.slice(1, 3) : hits.slice(1)
  const missing = terms.filter(term => !matched.includes(term))
  if (matched.length > 1 && missing.length) {
    // Recover literal matches outside QMD's top 20 vectors, without another embedding.
    const exact = await store.searchLex(matched.join(' '), { collection, limit: 20 })
    const seen = new Set(hits.map(hit => hit.source))
    for (const hit of exact) {
      if (seen.has(hit.filepath)) continue
      const span = excerpt(hit, terms).toLowerCase()
      if (matched.every(term => span.includes(term)) && missing.some(term => span.includes(term))) {
        candidates.push(await datedHit(store, hit))
      }
    }
  }
  let best = first
  for (const hit of candidates) {
    if (hit.source.split('/')[2] !== collection || Date.parse(hit.time) <= Date.parse(best.time)) continue
    const body = hit.body.toLowerCase()
    if (matched.every(term => body.includes(term))) best = hit
  }
  return best === first ? hits : [best, ...hits.filter(hit => hit !== best)]
}

// A rollout's opening lines usually describe the session, not the answer.
function excerpt({ body, chunk }, terms) {
  let best = (chunk || body).slice(0, 280)
  let score = 0
  for (const line of body.split('\n')) {
    for (let start = 0; start < line.length; start += 140) {
      const span = line.slice(start, start + 280)
      const text = span.toLowerCase()
      const count = terms.filter(term => text.includes(term)).length
      if (count > score) {
        best = span
        score = count
      }
    }
  }
  return best
}

export async function search(store, query, collection) {
  const lex = { type: 'lex', query }
  const options = { collection, limit: 20 }
  let hits
  let mode = 'hybrid'
  try {
    hits = await store.search({ ...options, rerank: false, chunkStrategy: 'regex', queries: [lex, { type: 'vec', query }] })
  } catch {
    mode = 'lex'
    hits = await store.searchLex(query, options)
  }
  const dated = await Promise.all(hits.map(hit => datedHit(store, hit)))
  const terms = keywords(query)
  const ranked = await preferRecent(store, dated, terms)
  const results = ranked.slice(0, 3).map(hit => ({
    source: hit.source, date: hit.time.slice(0, 10), excerpt: excerpt(hit, terms),
  }))
  return { mode, results }
}

export async function read(store, source, offset = 0, limit = 2000) {
  if (!source.startsWith('qmd://') || source.split('/').includes('..')) throw new Error('invalid_source')
  // SDK lookups can also match suffixes or physical paths. Only admit exact active entries.
  const [collection, ...parts] = source.slice(6).split('/')
  if (!store.internal.getActiveDocumentPaths(collection).includes(parts.join('/'))) {
    throw new Error('not_found')
  }
  const doc = await store.get(source, { includeBody: true })
  if (doc.filepath !== source) throw new Error('not_found')
  const text = doc.body.slice(offset, offset + limit)
  return { source, text, next: offset + text.length < doc.body.length ? offset + text.length : null }
}
