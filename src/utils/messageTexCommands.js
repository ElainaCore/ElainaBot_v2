import { Configuration } from '@mathjax/src/js/input/tex/Configuration.js'
import { CommandMap } from '@mathjax/src/js/input/tex/TokenMap.js'
import TexError from '@mathjax/src/js/input/tex/TexError.js'
import BaseMethods from '@mathjax/src/js/input/tex/base/BaseMethods.js'
import { ColorMethods } from '@mathjax/src/js/input/tex/color/ColorMethods.js'

const macro = (source, count = 1) => [BaseMethods.Macro, source, count]

// 链接只排版其可见内容，不把消息里的 URL 变成可导航的 SVG。
const textCommands = {
  href(parser, name) {
    parser.GetArgument(name)
    parser.Push(parser.ParseArg(name))
  },
  url(parser, name) {
    parser.Push(parser.create('token', 'mtext', { mathvariant: 'monospace' }, parser.GetArgument(name)))
  },
  hspace(parser, name) {
    BaseMethods.Hskip(parser, name, parser.GetStar())
  },
  fgcolor: ColorMethods.TextColor,
  mathcolor: ColorMethods.TextColor,
  bgcolor: ColorMethods.ColorBox,
  textmd: macro('\\textnormal{#1}'),
  textsl: macro('\\textit{#1}'),
  textsc(parser, name) {
    const runs = parser.GetArgument(name).split(/([a-z]+)/)
    const nodes = runs.filter(Boolean).map(run => parser.create('token', 'mtext',
      /^[a-z]/.test(run) ? { mathsize: '0.8em' } : {}, run.toUpperCase()))
    parser.Push(parser.create('node', 'mrow', nodes))
  },
  bfseries: macro('\\bf', 0),
  itshape: macro('\\it', 0),
  sffamily: macro('\\sf', 0),
  ttfamily: macro('\\tt', 0),
  rmfamily: macro('\\rm', 0)
}

new CommandMap('message-text', {
  ...textCommands,
  text: (parser, name) => parser.Push(parser.ParseArg(name)),
  TeX: macro('$\\TeX$', 0),
  LaTeX: macro('$\\LaTeX$', 0),
  KaTeX: macro('$\\KaTeX$', 0)
})
Configuration.create('message-text', { parser: 'text', handler: { macro: ['message-text'] } })

// 限定在单位参数内替换，避免覆盖物理公式里的同名命令。
const units = {
  metre: 'm', meter: 'm', second: 's', gram: 'g', kilogram: 'kg', ampere: 'A', kelvin: 'K',
  mole: 'mol', candela: 'cd', hertz: 'Hz', newton: 'N', pascal: 'Pa', joule: 'J', watt: 'W',
  coulomb: 'C', volt: 'V', ohm: '\\Omega ', farad: 'F', weber: 'Wb', tesla: 'T', henry: 'H',
  degreeCelsius: '{}^\\circ C', degree: '{}^\\circ ', percent: '\\%', litre: 'L', liter: 'L',
  minute: 'min', hour: 'h', day: 'd', radian: 'rad', byte: 'B', bit: 'bit', decibel: 'dB',
  giga: 'G', mega: 'M', kilo: 'k', centi: 'c', milli: 'm', micro: '\\mu ', nano: 'n', pico: 'p',
  per: '/', squared: '^{2}', cubed: '^{3}'
}

function unit(parser, name) {
  const raw = parser.GetArgument(name)
  const value = raw.replace(/\\([a-zA-Z]+)/g, (token, key) => Object.hasOwn(units, key) ? units[key] : token)
  BaseMethods.Macro(parser, name, '\\mathrm{' + value + '}', 0)
}

function angle(parser, name) {
  const parts = parser.GetArgument(name).split(';')
  if (parts.length > 3) throw new TexError('InvalidAngle', '角度最多包含度、分、秒三项')
  const signs = ['^\\circ', '^{\\prime}', '^{\\prime\\prime}']
  BaseMethods.Macro(parser, name, parts.map((v, i) => v ? '{' + v + '}' + signs[i] : '').join(''), 0)
}

new CommandMap('message-commands', {
  ...textCommands,
  bold: macro('\\boldsymbol{#1}'),
  bm: macro('\\boldsymbol{#1}'),
  emph: macro('\\textit{#1}'),
  KaTeX: macro('\\mathrm{K}\\kern-.17em\\lower.5ex{\\mathrm{A}}\\kern-.13em\\TeX', 0),
  vspace(parser, name) {
    parser.GetStar()
    const size = parser.GetDimen(name)
    parser.Push(parser.create('node', 'mspace', [], { height: size }))
  },
  linebreak: [BaseMethods.CrLaTeX, true],
  overgroup: [BaseMethods.UnderOver, '23DC'],
  undergroup: [BaseMethods.UnderOver, '23DD'],
  overarc: [BaseMethods.UnderOver, '23DC'],
  underarc: [BaseMethods.UnderOver, '23DD'],
  widecheck: [BaseMethods.Accent, '02C7', true],
  utilde: [BaseMethods.UnderOver, '007E'],
  ch: macro('\\ce{#1}'),
  mhchem: macro('\\ce{#1}'),
  ang: angle,
  unit,
  si: unit,
  SI: macro('{#1}\\,\\unit{#2}', 2)
})
Configuration.create('message-commands', { handler: { macro: ['message-commands'] } })
