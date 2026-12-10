export function renderTemplateString(
  template: string,
  context: Record<string, string>,
): string {
  let output = template
  output = output.replace(
    /\{\{\s*"%02d"\s*\|\s*format\(\s*([a-zA-Z_]+)\s*\)\s*\}\}/g,
    (_match, key: string) => {
      const raw = context[key] ?? ''
      const value = Number(raw)
      return Number.isFinite(value) ? String(value).padStart(2, '0') : raw
    },
  )
  output = output.replace(
    /\{%\s*if\s+episode_end\s+and\s+episode_end\s*!=\s*episode\s*%\}[\s\S]*?\{%\s*endif\s*%\}/g,
    '',
  )
  output = output.replace(
    /\{%\s*if\s+episode_title\s*%\}([\s\S]*?)\{%\s*endif\s*%\}/g,
    '$1',
  )
  output = output.replace(/\{%[\s\S]*?%\}/g, '')
  return output.replace(
    /\{\{\s*([a-zA-Z_]+)\s*\}\}/g,
    (_match, key: string) => context[key] ?? '',
  )
}
