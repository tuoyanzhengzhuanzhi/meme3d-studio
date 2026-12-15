// dsh-meme3d-studio — registers the bundled meme3d Studio skill in DeepSeek Harness.
// The skill body is the same SKILL.md that is published for skills.sh; the Host plugin
// only contributes it as a runtime skill so DSH knows when and how to use it.
import { readFileSync } from 'node:fs'

export const inject = ['skills']

function parseSkill(raw) {
  const m = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/.exec(raw)
  if (!m) throw new Error('meme3d-studio: SKILL.md is missing YAML front matter')
  const meta = m[1]
  const get = (key) => {
    const line = meta.split(/\r?\n/).find((l) => l.startsWith(key + ':'))
    if (!line) return ''
    return line.slice(key.length + 1).trim().replace(/^['"]|['"]$/g, '')
  }
  const name = get('name')
  const description = get('description')
  if (!name || !description) throw new Error('meme3d-studio: SKILL.md needs name and description')
  return { name, description, content: m[2].trimStart() }
}

export function apply(ctx) {
  const skill = parseSkill(readFileSync(new URL('./SKILL.md', import.meta.url), 'utf8'))
  ctx.effect(() =>
    ctx.skills.register({
      name: skill.name,
      description: skill.description,
      whenToUse:
        'Use when the user wants a photo/meme turned into a 3D-printable keychain, fridge magnet or pendant, a multi-color 3MF for Bambu Studio/OrcaSlicer, or wants help with meme3d Studio settings (magnets, pauses, layer height, shrink, AMS warnings).',
      content: skill.content,
      invocation: { modelInvocable: true, userInvocable: true },
      provider: 'dsh-meme3d-studio'
    })
  )
}
