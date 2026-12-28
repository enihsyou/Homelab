const markdown = /^(?:[\p{L}\p{N}_ -]+\/)*(?:[\p{L}\p{N}_ -]+|\*)\.md$/u

export function foldersFrom(entries, env = process.env) {
  const ids = new Set()
  const dirs = new Set()
  const folders = {}
  for (const [name, { dir, id, include }] of Object.entries(entries)) {
    const folderId = /^\$[A-Z0-9_]+_FOLDER_ID$/.test(id) ? env[id.slice(1)] : id
    if (!/^[a-zA-Z][a-zA-Z0-9_-]*$/.test(name) || !/^[a-z0-9][a-z0-9_-]*$/.test(dir) ||
        !folderId || !/^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/.test(folderId)) throw new Error('Invalid folder: ' + name)
    if (dirs.has(dir) || ids.has(folderId)) throw new Error('Duplicate folder: ' + name)
    dirs.add(dir)
    ids.add(folderId)
    if (include !== 'all' && (!Array.isArray(include) || !include.length ||
        !include.every(file => markdown.test(file)))) {
      throw new Error('Expected a Markdown file or directory/*.md: ' + name)
    }
    folders[name] = { path: '/receive/' + dir, id: folderId, include }
  }
  return folders
}
