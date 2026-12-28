import { execFileSync } from 'node:child_process'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path/posix'
import entries from './qmd-mcp/folders.json' with { type: 'json' }
import { foldersFrom } from './qmd-mcp/folders.mjs'

const [action = 'list', name, ...args] = process.argv.slice(2)
const entry = Object.hasOwn(entries, name) && entries[name]

if (action === 'add') {
  const [id, ...paths] = args
  if (entry || !name || name === '__proto__' || !id || !paths.length) throw new Error('add NEW_NAME FOLDER_ID (--all | PATH...)')
  entries[name] = { dir: name.toLowerCase(), id, include: paths[0] === '--all' && paths.length === 1 ? 'all' : paths }
} else if (action === 'include') {
  if (!entry || entry.include === 'all' || !args.length) throw new Error('include SELECTIVE_NAME PATH...')
  entry.include.push(...args)
}

for (const item of Object.values(entries)) {
  if (Array.isArray(item.include)) item.include = [...new Set(item.include)].sort()
}
const folders = foldersFrom(entries)
switch (action) {
  case 'add':
  case 'include':
    writeFileSync('qmd-mcp/folders.json', JSON.stringify(entries, null, 2) + '\n')
    break
  case 'list':
    for (const [key, { dir, id, include }] of Object.entries(entries)) {
      console.log(key, '/receive/' + dir, id, include === 'all' ? 'Markdown' : include.join(', '))
    }
    break
  case 'prepare':
    prepare()
    break
  case 'share':
    if (!entry || args.length !== 1) throw new Error('share NAME PAIRED_DEVICE_ID')
    share(folders[name], args[0])
    break
  default:
    throw new Error('Expected list, add, include or share')
}

function prepare() {
  mkdirSync('.local/rules', { recursive: true })
  const list = []
  for (const { dir, include } of Object.values(entries)) {
    if (include === 'all') {
      list.push(dir + ' markdown')
      continue
    }
    writeFileSync('.local/rules/' + dir + '.stignore', downloadRules(include))
    list.push(dir + ' selected')
  }
  writeFileSync('.local/rules/folders', list.join('\n') + '\n')
}

function downloadRules(files) {
  const dirs = new Set()
  for (const file of files) {
    for (let dir = dirname(file); dir !== '.'; dir = dirname(dir)) dirs.add(dir)
  }
  // Syncthing uses the first match. Block siblings before admitting each parent.
  return [
    '(?i).*', '(?i)~*', '(?i)*.sync-conflict-*', '(?i)*.tmp.md',
    ...files.map(file => '!/' + file),
    ...[...dirs].sort().reverse().flatMap(dir => ['/' + dir + '/*', '!/' + dir]),
    '*', '',
  ].join('\n')
}

function share({ id, path, include }, peer) {
  const run = (...args) => execFileSync('docker', ['exec', 'qmd-sync', ...args], { encoding: 'utf8' }).trim()
  const config = (...args) => run('syncthing', 'cli', 'config', ...args)
  const has = (key, ...args) => config(...args, 'list').split('\n').includes(key)
  if (!has(peer, 'devices')) throw new Error('Pair the device first')
  const rules = run('cat', path + '/.stignore')
  const deployed = include === 'all'
    ? rules.startsWith(readFileSync('syncthing/markdown.stignore', 'utf8').replace(/\*\s*$/, '')) && rules.endsWith('\n*')
    : rules === downloadRules(include).trim()
  if (!deployed) throw new Error('Deploy the download rules first')
  const folder = (...args) => config('folders', id, ...args)
  if (!has(id, 'folders')) config('folders', 'add', '--id', id, '--path', path, '--type', 'receiveonly')
  if (folder('path', 'get') !== path || folder('type', 'get') !== 'receiveonly') throw new Error('Folder conflict')
  if (!has(peer, 'folders', id, 'devices')) folder('devices', 'add', '--device-id', peer)
}
