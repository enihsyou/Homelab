import { setTimeout as delay } from 'node:timers/promises'
import { request } from 'node:http'
import { readFileSync } from 'node:fs'

export function rest(route, params = {}) {
  return new Promise((resolve, reject) => {
    const req = request({
      socketPath: '/ipc/api.sock',
      path: '/rest/' + route + '?' + new URLSearchParams(params),
      headers: { 'X-API-Key': readFileSync('/ipc/api.key', 'utf8').trim() },
      signal: AbortSignal.timeout(route === 'events' ? 70000 : 10000),
    }, async response => {
      try {
        let body = ''
        response.setEncoding('utf8')
        for await (const chunk of response) body += chunk
        if (response.statusCode !== 200) throw new Error('sync_unavailable')
        resolve(JSON.parse(body))
      } catch (error) {
        reject(error)
      }
    })
    req.on('error', reject)
    req.end()
  })
}

export function changedCollections(folders) {
  const names = new Map(Object.entries(folders).map(([name, { id }]) => [id, name]))
  const changed = new Set()
  return events => {
    const ready = new Set()
    for (const { type, data } of events) {
      const name = names.get(data.folder)
      if (!name) continue
      if (type === 'LocalIndexUpdated' || data.to === 'syncing') changed.add(name)
      if (data.to === 'idle' && changed.delete(name)) ready.add(name)
    }
    return ready
  }
}

export async function watch(folders, refresh) {
  const collect = changedCollections(folders)
  let since = 0
  let reconnecting = false
  for (;;) {
    try {
      const events = await rest('events', { since, timeout: 60, events: 'LocalIndexUpdated,StateChanged' })
      since = events.at(-1)?.id ?? since
      const ready = collect(events)
      if (reconnecting) refresh()
      else if (ready.size) refresh(ready)
      reconnecting = false
    } catch {
      // Syncthing resets event IDs on restart. Reconcile missed changes once.
      since = 0
      reconnecting = true
      await delay(5000)
    }
  }
}
