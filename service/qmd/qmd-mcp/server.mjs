import { createMcpHandler, McpServer } from '@modelcontextprotocol/server'
import { z } from 'zod'
import { createServer } from 'node:http'
import { readFileSync } from 'node:fs'
import { AsyncLocalStorage } from 'node:async_hooks'
import { openIndex, read, recent, ready, search, update, model } from './memory.mjs'
import manifest from './folders.json' with { type: 'json' }
import { foldersFrom } from './folders.mjs'
import { rest, watch } from './syncthing.mjs'

const folders = foldersFrom(manifest)
process.env.QMD_EMBED_KEY = readFileSync('/index/key', 'utf8').trim()
const store = await openIndex('/index/qmd.sqlite', folders)
const operations = new AsyncLocalStorage()
// QMD 2.9 uses fetch for remote embeddings. Limit egress and count each operation separately.
const send = globalThis.fetch
globalThis.fetch = async (url, init) => {
  const [base, name] = model.split('#')
  if (url !== base + '/embeddings' || JSON.parse(init.body).model !== name) throw new Error('endpoint')
  const stats = operations.getStore()
  stats.requests++
  const response = await send(url, init)
  stats.http = response.status
  if (response.ok && stats.dimensions !== 1024) {
    stats.dimensions = (await response.clone().json()).data[0].embedding.length
    if (stats.dimensions !== 1024) throw new Error('dimension')
  }
  return response
}

async function measured(action, fn) {
  const stats = { action, requests: 0 }
  const start = Date.now()
  try {
    return await operations.run(stats, fn, stats)
  } catch {
    stats.error ??= 'failed'
    throw new Error('operation_failed')
  } finally {
    console.log(JSON.stringify({ ...stats, ms: Date.now() - start, at: new Date().toISOString() }))
  }
}

const pending = new Set()
let running = false
async function refresh(names = Object.keys(folders)) {
  for (const name of names) pending.add(name)
  if (running) return
  running = true
  for (const name of pending) {
    pending.delete(name)
    const folder = folders[name]
    await measured(name, async stats => {
      stats.error = 'sync_unavailable'
      stats.error = await ready(store, name, folder, rest)
      if (stats.error) return
      stats.error = 'update_failed'
      Object.assign(stats, await update(store, name))
      stats.error = 'embed_failed'
      const result = await store.embed({ collection: name, chunkStrategy: 'regex' })
      stats.chunks = result.chunksEmbedded
      stats.error = result.errors ? 'embed_failed' : stats.skipped ? 'file_skipped' : undefined
    }).catch(() => {}) // A failed source must not block the others.
  }
  running = false
}

function tools() {
  const server = new McpServer({ name: 'qmd', version: '1.0.0' })
  function tool(name, description, inputSchema, run) {
    server.registerTool(name, {
      description, inputSchema, annotations: { readOnlyHint: true },
    }, async args => {
      try {
        const result = await measured(name, stats => run(args, stats))
        return { content: [{ type: 'text', text: JSON.stringify(result) }] }
      } catch {
        return { isError: true, content: [{ type: 'text', text: '请求被拒绝、来源失效或服务暂不可用' }] }
      }
    })
  }
  tool('memory_search', '搜索历史对话摘要、笔记、人格记忆和其他已收录的 Markdown。默认搜索全部来源。最多返回三条，优先展示相关的较新记录。核对现行规则时请留意来源日期及后续修正。检索词会发送到硅基流动，请勿包含凭据。',
    z.object({
      query: z.string().trim().min(1).max(500).regex(/^[^\r\n]+$/),
      collection: z.enum(Object.keys(folders)).optional(),
    }), async ({ query, collection }, stats) => {
      const result = await search(store, query, collection)
      stats.mode = result.mode
      return result
    })
  tool('memory_recent', '按时间列出最近收录或更新的记忆，无需关键词。by 默认 indexed（入库时间），activity 按 Codex 会话时间或笔记修改时间。since、until 为北京时间日期，含首尾两天。可按 collection 筛选。返回 UTC 时间、标题和 source。只查本地索引。',
    z.object({
      collection: z.enum(Object.keys(folders)).optional(),
      by: z.enum(['indexed', 'activity']).default('indexed'),
      since: z.iso.date().optional(),
      until: z.iso.date().optional(),
      limit: z.int().min(1).max(50).default(10),
    }), args => recent(store, args))
  tool('memory_get', '读取已索引的记忆或笔记。必填参数 source 直接使用 memory_search 或 memory_recent 返回的 qmd:// 地址。可选 offset、limit 按字符计，续读时把 next 传给 offset。',
    z.object({
      source: z.string().max(2048),
      offset: z.int().nonnegative().default(0),
      limit: z.int().min(1).max(4000).default(2000),
    }), ({ source, offset, limit }) => read(store, source, offset, limit))
  return server
}

const handler = createMcpHandler(tools, { responseMode: 'json' })
createServer(async (req, res) => {
  if (req.url === '/health') return res.end('ok')
  if (req.url !== '/mcp') return res.writeHead(404).end()
  if (req.method !== 'POST') return res.writeHead(405, { Allow: 'POST' }).end()
  try {
    const chunks = []
    let size = 0
    for await (const chunk of req) {
      size += chunk.length
      if (size > 65536) return res.writeHead(413).end()
      chunks.push(chunk)
    }
    const response = await handler.fetch(new Request('http://qmd:8181/mcp', {
      method: 'POST', headers: req.headers, body: Buffer.concat(chunks),
    }))
    res.writeHead(response.status, Object.fromEntries(response.headers))
    res.end(Buffer.from(await response.arrayBuffer()))
  } catch {
    res.writeHead(500).end()
  }
}).listen(8181)

process.on('SIGUSR2', () => refresh())
setInterval(refresh, 30 * 60 * 1000)
watch(folders, refresh)
await refresh()
