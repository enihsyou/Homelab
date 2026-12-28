import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { basename } from 'node:path'

const rules = new URL('gitleaks.toml', import.meta.url)
const fingerprint = createHash('sha256').update('gitleaks-8.30.1')
  .update(readFileSync(import.meta.filename)).update(readFileSync(rules)).digest('hex')

export async function safe(text, signal, timeout = 10000) {
  const scan = spawn('gitleaks', [
    'stdin', '--config', rules.pathname, '--ignore-gitleaks-allow',
    '--redact', '--no-banner', '--exit-code', '42',
  ], {
    signal, timeout, killSignal: 'SIGKILL', env: { PATH: process.env.PATH },
    stdio: ['pipe', 'ignore', 'ignore'],
  })
  const code = await new Promise((resolve, reject) => {
    scan.on('error', reject)
    scan.on('close', resolve)
    scan.stdin.on('error', reject)
    scan.stdin.end(text)
  })
  if (code !== 0 && code !== 42) throw new Error('scan_failed')
  return code === 0
}

export function processor(stats, timeout) {
  return {
    fingerprint,
    async process({ relativePath, bytes }, signal) {
      try {
        const body = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
        const title = basename(relativePath).slice(0, -3)
        const markdown = `# ${title}\n\n${body}`
        if (await safe(`${relativePath}\n${markdown}`, signal, timeout)) {
          return [{ key: 'content.md', markdown }]
        }
        stats.blocked++
        return []
      } catch (error) {
        stats.failed++
        throw error
      }
    },
  }
}
