const opening = /^(\$\$?|\\[([]|\\begin\s*\{([A-Za-z]+\*?)\})/
const reference = /^\\(?:eq)?ref\s*\{[^{}\n]+\}/
const closing = { '$': '$', '$$': '$$', '\\(': '\\)', '\\[': '\\]' }

function readFormula(source) {
  source = source.slice(0, 16384)
  const ref = reference.exec(source)
  if (ref) return { raw: ref[0], formula: ref[0], display: false }
  const match = opening.exec(source)
  if (!match) return
  const [open, , environment] = match
  const singleDollar = open === '$'
  if (singleDollar && /^\s/.test(source.slice(1))) return
  const close = closing[open] ?? `\\end{${environment}}`
  // Escaped delimiters and delimiters inside a group or \verb are part of the formula.
  const boundaries = /\\(?:verb\*?(?![a-zA-Z])[^\s]|begin\s*\{[A-Za-z]+\*?\}|end\s*\{[A-Za-z]+\*?\}|[^\n])|\$\$?|[{}%\n]/g
  boundaries.lastIndex = open.length
  let depth = 0
  let nested = 0
  for (let part; (part = boundaries.exec(source));) {
    const token = part[0]
    if (singleDollar && token === '\n') return
    if (token.startsWith('\\verb') && token.length > 5) {
      const delimiter = source.indexOf(token.at(-1), boundaries.lastIndex)
      if (delimiter < 0 || source.slice(boundaries.lastIndex, delimiter).includes('\n')) return
      boundaries.lastIndex = delimiter + 1
    } else if (token === '%') {
      const newline = source.indexOf('\n', boundaries.lastIndex)
      if (newline >= 0 && !singleDollar) boundaries.lastIndex = newline + 1
    } else if (token === '{') {
      depth++
    } else if (token === '}') {
      depth = Math.max(0, depth - 1)
    } else if (environment && token.replace(/\s/g, '') === `\\begin{${environment}}`) {
      nested++
    } else if (token === close || (environment && token.replace(/\s/g, '') === close)) {
      if (nested) {
        nested--
        continue
      }
      if (depth) continue
      const formula = source.slice(open.length, part.index)
      if (!formula.trim() || (singleDollar && (/\s$/.test(formula) || /\d/.test(source[boundaries.lastIndex] ?? '')))) return
      const raw = source.slice(0, boundaries.lastIndex)
      return { raw, formula: environment ? raw : formula, display: !singleDollar && open !== '\\(' }
    }
  }
}

export function latexExtensions(escapeHtml) {
  function render(token, tag) {
    const mode = token.display ? ' class="md-latex-display"' : ''
    return `<${tag}${mode} data-message-latex="${escapeHtml(token.formula)}">${escapeHtml(token.fallback ?? token.raw.trimEnd())}</${tag}>`
  }
  return [
    {
      name: 'latexBlock',
      level: 'block',
      start: (source) => /(?:^|\n)(?= {0,3}(?:\$\$|\\(?:\[|begin\s*\{)))/.exec(source)?.index,
      tokenizer(source) {
        const indent = /^ {0,3}/.exec(source)[0].length
        if (!/^(?:\$\$|\\(?:\[|begin\s*\{))/.test(source.slice(indent))) return
        const token = readFormula(source.slice(indent))
        if (!token) return
        const rest = /^[ \t]*(?:\n|$)/.exec(source.slice(indent + token.raw.length))
        if (rest) return { ...token, type: 'latexBlock', raw: source.slice(0, indent + token.raw.length + rest[0].length) }
      },
      renderer: (token) => render(token, 'div')
    },
    {
      name: 'latexInline',
      level: 'inline',
      start: (source) => source.search(/\$|\\(?:[([]|(?:begin|(?:eq)?ref)\s*\{)/),
      tokenizer(source) {
        const token = readFormula(source)
        if (!token) return
        // Marked removes the newline when a paragraph ends before a block.
        const hasTrailingBreak = source.slice(token.raw.length) === '\\'
        return {
          ...token,
          type: 'latexInline',
          raw: hasTrailingBreak ? source : token.raw,
          fallback: token.raw
        }
      },
      renderer: (token) => render(token, 'span')
    }
  ]
}
