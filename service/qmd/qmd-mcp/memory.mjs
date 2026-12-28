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

export async function search(store, query, collection) {
  const lex = { type: 'lex', query }
  const options = { collection, rerank: false, limit: 3, chunkStrategy: 'regex' }
  let hits
  let mode = 'hybrid'
  try {
    hits = await store.search({ ...options, queries: [lex, { type: 'vec', query }] })
  } catch {
    mode = 'lex'
    hits = await store.searchLex(query, { collection, limit: 3 })
  }
  return { mode, results: hits.map(hit => ({
    source: hit.file ?? hit.filepath,
    excerpt: (hit.bestChunk || hit.body).slice(0, 280),
  })) }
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
