import { Configuration } from '@mathjax/src/js/input/tex/Configuration.js'
import { CommandMap } from '@mathjax/src/js/input/tex/TokenMap.js'
import { ParseUtil } from '@mathjax/src/js/input/tex/ParseUtil.js'
import TexError from '@mathjax/src/js/input/tex/TexError.js'
import TexParser from '@mathjax/src/js/input/tex/TexParser.js'
import { TextParser } from '@mathjax/src/js/input/tex/textmacros/TextParser.js'
import { TextMacrosMethods } from '@mathjax/src/js/input/tex/textmacros/TextMacrosMethods.js'
import BaseMethods from '@mathjax/src/js/input/tex/base/BaseMethods.js'
import { SvgMpadded } from '@mathjax/src/js/output/svg/Wrappers/mpadded.js'
import { length2em } from '@mathjax/src/js/util/lengths.js'

function number(value, name) {
  const n = Number(value)
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(value.trim()) || !Number.isFinite(n)) {
    throw new TexError('InvalidNumber', '%1 需要有效的数字', name)
  }
  return n
}

// 同时接受面板常用的数学参数和 LaTeX 文本盒子里的 $...$。
function pushBox(parser, name, transform) {
  let children
  if (parser instanceof TextParser) {
    children = [parser.ParseArg(name)]
  } else {
    const source = parser.GetArgument(name)
    children = /(^|[^\\])\$/.test(source) || (/^[\p{L}\p{N} ]+$/u.test(source) && source.includes(' '))
      ? ParseUtil.internalMath(parser, source)
      : [new TexParser(source, parser.stack.env, parser.configuration).mml()]
  }
  const box = parser.create('node', 'mpadded', children)
  box.setProperty('messageBox', transform)
  parser.Push(box)
}

function rotation(parser, name) {
  const options = parser.GetBrackets(name, '')
  const args = { origin: 'lB', units: '360' }
  for (const option of options.split(',')) {
    if (!option.trim()) continue
    const pair = /^(origin|x|y|units)\s*=\s*(.+)$/.exec(option.trim())
    if (!pair) throw new TexError('InvalidRotation', '无效的旋转参数')
    args[pair[1]] = pair[2].trim()
  }
  const units = number(args.units, name)
  const angle = number(parser.GetArgument(name), name) * (360 / units) % 360
  if (!Number.isFinite(angle) || !/^[clrtbB]{1,2}$/.test(args.origin)) {
    throw new TexError('InvalidRotation', '无效的旋转单位或原点')
  }
  pushBox(parser, name, { ...args, angle })
}

function scale(parser, name) {
  const sx = number(parser.GetArgument(name), name)
  const vertical = parser.GetBrackets(name)
  const sy = vertical == null ? sx : number(vertical, name)
  pushBox(parser, name, { sx, sy })
}

function resize(parser, name) {
  const total = parser.GetStar()
  const width = parser.GetArgument(name).trim()
  const height = parser.GetArgument(name).trim()
  pushBox(parser, name, { width, height, total })
}

function raise(parser, name) {
  const offset = parser.GetArgument(name)
  const height = parser.GetBrackets(name)
  const depth = parser.GetBrackets(name)
  pushBox(parser, name, { offset, height, depth })
}

function enclose(parser, name, notation) {
  parser.Push(parser.create('node', 'menclose', [parser.ParseArg(name)], { notation }))
}

function fontSize(parser, name) {
  const size = parser.GetArgument(name).trim()
  const leading = parser.GetArgument(name).trim()
  const toEm = (arg) => {
    const match = /^(\d+\.?\d*|\.\d+)\s*(pt|px|em|ex|pc|mm|cm|in)?$/.exec(arg)
    if (!match) throw new TexError('InvalidSize', '无效的字号或行距')
    return length2em(match[1] + (match[2] || 'pt'))
  }
  const em = toEm(size)
  toEm(leading)
  if (!(em > 0 && em <= 32)) throw new TexError('InvalidSize', '字号超出显示范围')
  // 行距由消息排版控制。
  const methods = parser instanceof TextParser ? TextMacrosMethods : BaseMethods
  methods.SetSize(parser, name, em)
}

new CommandMap('message-boxes', {
  rotatebox: rotation,
  raisebox: raise,
  scalebox: scale,
  resizebox: resize,
  reflectbox: (parser, name) => pushBox(parser, name, { sx: -1, sy: 1 }),
  fontsize: fontSize,
  selectfont: () => {},
  textcircled: [enclose, 'circle'],
  circled: [enclose, 'circle'],
  ovalbox: [enclose, 'roundedbox'],
  doublebox: (parser, name) => {
    const inner = parser.create('node', 'menclose', [parser.ParseArg(name)], { notation: 'box' })
    parser.Push(parser.create('node', 'menclose', [inner], { notation: 'box' }))
  },
  shadowbox: (parser, name) => pushBox(parser, name, { shadow: true }),
  uwave: (parser, name) => pushBox(parser, name, { wave: true }),
  longdiv: [enclose, 'longdiv'],
  sout: [enclose, 'horizontalstrike'],
  st: [enclose, 'horizontalstrike'],
  uline: [BaseMethods.UnderOver, '2015'],
  underbar: [BaseMethods.UnderOver, '2015'],
  uuline: [BaseMethods.Macro, '\\underline{\\underline{#1}}', 1]
})
Configuration.create('message-boxes', { handler: { macro: ['message-boxes'] } })

export class MessagePadded extends SvgMpadded {
  // 长度在排版时解析，此时才知道内层公式的宽、高及基线下深度。
  dimension(value, { w, h, d }) {
    const match = /^([+-]?(?:\d+\.?\d*|\.\d+)?)\s*(pt|px|em|ex|mu|pc|in|mm|cm|\\(?:width|height|depth|totalheight|linewidth|textwidth|columnwidth))?$/.exec(value.trim())
    if (!match || (match[1] && Math.abs(Number(match[1])) > 100000)) throw new Error('无效的公式尺寸')
    const [, amount, unit] = match
    if (unit?.startsWith('\\')) {
      const length = { width: w, height: h, depth: d, totalheight: h + d }[unit.slice(1)] ?? this.metrics.containerWidth / this.jax.pxPerEm
      return length * Number(/^[+-]?$/.test(amount) ? amount + '1' : amount)
    }
    if (!amount || amount === '+' || amount === '-' || (!unit && Number(amount) !== 0)) throw new Error('公式尺寸需要单位')
    return this.length2em(amount + (unit || 'pt'))
  }

  computeBBox(bbox, recompute) {
    const box = this.node.getProperty('messageBox')
    if (!box) return super.computeBBox(bbox, recompute)
    const child = this.childNodes[0].getOuterBBox()
    const { w, h, d } = child
    const length = value => this.dimension(value, child)
    if (box.shadow || box.wave) {
      bbox.w = w + (box.shadow ? 0.6 : 0)
      bbox.h = h + (box.shadow ? 0.2 : 0)
      bbox.d = d + (box.shadow ? 0.4 : 0.24)
    } else if (box.angle != null) {
      this.rotate(bbox, child, box, length)
    } else if (box.offset != null) {
      const shift = length(box.offset)
      bbox.w = w
      bbox.h = box.height == null ? Math.max(0, h + shift) : length(box.height)
      bbox.d = box.depth == null ? Math.max(0, d - shift) : length(box.depth)
      this.transform = 'translate(0,' + this.fixed(shift) + ')'
    } else {
      let { sx, sy } = box
      if (box.width != null) {
        const height = box.total ? h + d : h
        if (box.width !== '!') sx = length(box.width) / w
        if (box.height !== '!') sy = length(box.height) / height
        sx ??= sy ?? 1
        sy ??= sx
      }
      if (![sx, sy].every(n => Number.isFinite(n) && Math.abs(n) <= 1024)) throw new Error('缩放比例无效或超出显示范围')
      bbox.w = Math.abs(w * sx)
      bbox.h = Math.max(h * sy, -d * sy)
      bbox.d = Math.max(d * sy, -h * sy)
      this.transform = 'translate(' + this.fixed(sx < 0 ? bbox.w : 0) + ',0) scale(' + sx + ',' + sy + ')'
    }
    if (![bbox.w, bbox.h, bbox.d].every(n => Number.isFinite(n) && Math.abs(n) <= 1024)) throw new Error('公式尺寸超出显示范围')
  }

  rotate(bbox, { w, h, d }, { angle, origin, x, y }, length) {
    const radians = angle * Math.PI / 180
    const cos = Math.cos(radians)
    const sin = Math.sin(radians)
    // MathJax 的 y 轴向上。基线默认在左侧，origin 可改用中心、边缘或角点。
    const cx = x != null ? length(x) : origin.includes('l') ? 0 : origin.includes('r') ? w : w / 2
    const cy = y != null ? length(y) : origin.includes('B') ? 0 : origin.includes('t') ? h : origin.includes('b') ? -d : (h - d) / 2
    const corners = [[0, -d], [0, h], [w, -d], [w, h]]
    const xs = corners.map(([a, b]) => (a - cx) * cos - (b - cy) * sin + cx)
    const ys = corners.map(([a, b]) => (a - cx) * sin + (b - cy) * cos + cy)
    const left = Math.min(...xs)
    bbox.w = Math.max(...xs) - left
    bbox.h = Math.max(0, ...ys)
    bbox.d = -Math.min(0, ...ys)
    const pivot = cx || cy ? ' ' + this.fixed(cx) + ' ' + this.fixed(cy) : ''
    this.transform = 'translate(' + this.fixed(-left) + ',0) rotate(' + angle + pivot + ')'
  }

  toSVG(parents) {
    const box = this.node.getProperty('messageBox')
    if (!box) return super.toSVG(parents)
    const { w, h, d } = this.getBBox()
    const [parent] = this.standardSvgNodes(parents)
    if (box.wave || box.shadow) {
      const width = this.fixed(w - (box.shadow ? 0.2 : 0))
      const bottom = this.fixed(-d + 0.2)
      if (box.wave) {
        const n = Math.max(1, Math.round(w / 0.45))
        const dx = this.fixed(w / (4 * n))
        const wave = 'q' + dx + ' 100 ' + 2 * dx + ' 0t' + 2 * dx + ' 0'
        this.adaptor.append(parent, this.svg('path', {
          d: 'M0 ' + this.fixed(-d + 0.12) + wave.repeat(n), fill: 'none', 'stroke-width': 42
        }))
      } else {
        const top = this.fixed(h)
        this.adaptor.append(parent, this.svg('rect', {
          x: 25, y: bottom, width: width - 25, height: top - bottom - 25, fill: 'none', 'stroke-width': 50
        }))
        this.adaptor.append(parent, this.svg('path', {
          d: 'M150 ' + bottom + 'v-150H' + this.fixed(w - 0.05) + 'V' + (top - 150) + 'h-150V' + bottom + 'Z'
        }))
      }
      const content = this.svg('g')
      this.adaptor.append(parent, content)
      if (box.shadow) this.place(0.2, 0, content)
      this.addChildren([content])
      return
    }
    const group = this.svg('g', { transform: this.transform })
    this.adaptor.append(parent, group)
    this.addChildren([group])
  }
}
