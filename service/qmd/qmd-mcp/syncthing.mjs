import { request } from 'node:http'
import { readFileSync } from 'node:fs'

export function rest(route, params = {}) {
  return new Promise((resolve, reject) => {
    const req = request({
      socketPath: '/ipc/api.sock',
      path: '/rest/' + route + '?' + new URLSearchParams(params),
      headers: { 'X-API-Key': readFileSync('/ipc/api.key', 'utf8').trim() },
      signal: AbortSignal.timeout(10000),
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
