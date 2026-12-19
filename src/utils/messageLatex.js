import DOMPurify from 'dompurify'
import { mathjax } from '@mathjax/src/js/mathjax.js'
import { browserAdaptor } from '@mathjax/src/js/adaptors/browserAdaptor.js'
import { RegisterHTMLHandler } from '@mathjax/src/js/handlers/html.js'
import { TeX } from '@mathjax/src/js/input/tex.js'
import { Configuration } from '@mathjax/src/js/input/tex/Configuration.js'
import { CommandMap } from '@mathjax/src/js/input/tex/TokenMap.js'
import TexError from '@mathjax/src/js/input/tex/TexError.js'
import { SVG } from '@mathjax/src/js/output/svg.js'
import { SvgMpadded } from '@mathjax/src/js/output/svg/Wrappers/mpadded.js'
import { MathJaxTexFont } from '@mathjax/mathjax-tex-font/js/svg.js'
import { MathJaxBbmFontExtension } from '@mathjax/mathjax-bbm-font-extension/js/svg.js'
import { MathJaxBboldxFontExtension } from '@mathjax/mathjax-bboldx-font-extension/js/svg.js'
import { MathJaxDsfontFontExtension } from '@mathjax/mathjax-dsfont-font-extension/js/svg.js'
import { MathJaxMhchemFontExtension } from '@mathjax/mathjax-mhchem-font-extension/js/svg.js'
import '@mathjax/src/js/input/tex/ams/AmsConfiguration.js'
import '@mathjax/src/js/input/tex/amscd/AmsCdConfiguration.js'
import '@mathjax/src/js/input/tex/bbm/BbmConfiguration.js'
import '@mathjax/src/js/input/tex/bboldx/BboldxConfiguration.js'
import '@mathjax/src/js/input/tex/bbox/BboxConfiguration.js'
import '@mathjax/src/js/input/tex/begingroup/BegingroupConfiguration.js'
import '@mathjax/src/js/input/tex/boldsymbol/BoldsymbolConfiguration.js'
import '@mathjax/src/js/input/tex/braket/BraketConfiguration.js'
import '@mathjax/src/js/input/tex/bussproofs/BussproofsConfiguration.js'
import '@mathjax/src/js/input/tex/cancel/CancelConfiguration.js'
import '@mathjax/src/js/input/tex/cases/CasesConfiguration.js'
import '@mathjax/src/js/input/tex/centernot/CenternotConfiguration.js'
import '@mathjax/src/js/input/tex/color/ColorConfiguration.js'
import '@mathjax/src/js/input/tex/colortbl/ColortblConfiguration.js'
import '@mathjax/src/js/input/tex/dsfont/DsfontConfiguration.js'
import '@mathjax/src/js/input/tex/empheq/EmpheqConfiguration.js'
import '@mathjax/src/js/input/tex/enclose/EncloseConfiguration.js'
import '@mathjax/src/js/input/tex/extpfeil/ExtpfeilConfiguration.js'
import '@mathjax/src/js/input/tex/gensymb/GensymbConfiguration.js'
import '@mathjax/src/js/input/tex/mathtools/MathtoolsConfiguration.js'
import '@mathjax/src/js/input/tex/mhchem/MhchemConfiguration.js'
import '@mathjax/src/js/input/tex/newcommand/NewcommandConfiguration.js'
import '@mathjax/src/js/input/tex/physics/PhysicsConfiguration.js'
import '@mathjax/src/js/input/tex/textcomp/TextcompConfiguration.js'
import '@mathjax/src/js/input/tex/textmacros/TextMacrosConfiguration.js'
import '@mathjax/src/js/input/tex/unicode/UnicodeConfiguration.js'
import '@mathjax/src/js/input/tex/units/UnitsConfiguration.js'
import '@mathjax/src/js/input/tex/upgreek/UpgreekConfiguration.js'
import '@mathjax/src/js/input/tex/verb/VerbConfiguration.js'

// Preload the math packages locally. Message content cannot load extensions or add HTML.
const packages = [
  'base', 'ams', 'amscd', 'bbm', 'bboldx', 'bbox', 'begingroup', 'boldsymbol',
  'braket', 'bussproofs', 'cancel', 'cases', 'centernot', 'color', 'colortbl', 'dsfont',
  'empheq', 'enclose', 'extpfeil', 'gensymb', 'mathtools', 'mhchem', 'newcommand',
  'physics', 'textcomp', 'textmacros', 'unicode', 'units', 'upgreek', 'verb', 'message-rotatebox'
]

new CommandMap('message-rotatebox', {
  rotatebox(parser, name) {
    const value = parser.GetArgument(name).trim()
    const degrees = Number(value)
    if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(value) || !Number.isFinite(degrees)) {
      throw new TexError('InvalidRotation', '%1 的旋转角度必须是数字', name)
    }
    const box = parser.create('node', 'mpadded', [parser.ParseArg(name)])
    box.setProperty('messageRotation', degrees % 360)
    parser.Push(box)
  }
})
Configuration.create('message-rotatebox', { handler: { macro: ['message-rotatebox'] } })

class MessagePadded extends SvgMpadded {
  computeBBox(bbox, recompute) {
    const angle = this.node.getProperty('messageRotation')
    if (angle == null) return super.computeBBox(bbox, recompute)

    // MathJax 的 SVG 坐标轴向上。以左侧基线为原点旋转四角，再把最左端移回盒子起点。
    const { w, h, d } = this.childNodes[0].getOuterBBox()
    const radians = angle * Math.PI / 180
    const cos = Math.cos(radians)
    const sin = Math.sin(radians)
    const corners = [[0, -d], [0, h], [w, -d], [w, h]]
    const xs = corners.map(([x, y]) => x * cos - y * sin)
    const ys = corners.map(([x, y]) => x * sin + y * cos)
    this.shiftX = -Math.min(...xs)
    bbox.w = Math.max(...xs) + this.shiftX
    bbox.h = Math.max(0, ...ys)
    bbox.d = -Math.min(0, ...ys)
  }

  toSVG(parents) {
    const angle = this.node.getProperty('messageRotation')
    if (angle == null) return super.toSVG(parents)
    this.getBBox()
    const [parent] = this.standardSvgNodes(parents)
    const group = this.svg('g', { transform: `rotate(${angle})` })
    this.adaptor.append(parent, group)
    this.place(this.shiftX, 0, group)
    this.addChildren([group])
    // 中文沿用消息字体，避免小字号的衬线笔画在旋转后几乎不可见。
    for (const text of group.querySelectorAll('text[font-family="serif"]')) {
      if (/\p{Script=Han}/u.test(text.textContent)) text.removeAttribute('font-family')
    }
  }
}

RegisterHTMLHandler(browserAdaptor())
const fontData = new MathJaxTexFont()
for (const extension of [MathJaxBbmFontExtension, MathJaxBboldxFontExtension, MathJaxDsfontFontExtension, MathJaxMhchemFontExtension]) {
  fontData.addExtension(extension)
}

export function typesetMessageLatex(elements) {
  const svgOutput = new SVG({ fontData, fontCache: 'none', mtextInheritFont: true })
  svgOutput.factory.setNodeClass('mpadded', MessagePadded)
  const latex = mathjax.document(document, {
    InputJax: new TeX({ packages, tags: 'ams', formatError(_jax, error) { throw error } }),
    OutputJax: svgOutput,
    compileError(_document, _item, error) { throw error }
  })
  for (const element of elements) {
    const source = element.dataset.messageLatex
    const display = element.classList.contains('md-latex-display')
    try {
      const output = latex.convert(source, {
        display,
        family: getComputedStyle(element).fontFamily
      })
      // The only inline CSS needed for these SVGs is the baseline offset.
      const baseline = output.firstElementChild?.style.verticalAlign
      const fragment = DOMPurify.sanitize(output, {
        RETURN_DOM_FRAGMENT: true,
        ADD_TAGS: ['mjx-container'],
        FORBID_TAGS: ['a', 'foreignobject', 'image', 'style'],
        FORBID_ATTR: ['style', 'id', 'name', 'href', 'xlink:href']
      })
      const math = fragment.firstElementChild
      const svg = math?.querySelector('svg')
      if (svg && /^-?[\d.]+ex$/.test(baseline)) svg.style.verticalAlign = baseline
      for (const node of math.querySelectorAll('[fill], [stroke]')) {
        for (const attr of ['fill', 'stroke']) {
          const value = node.getAttribute(attr)
          if (value && value !== 'none' && (!/^(?:[a-z]+|#[\da-f]+|(?:rgba?|hsla?)\([\d.%+\-/,\s]+\))$/i.test(value) || !CSS.supports('color', value))) {
            node.removeAttribute(attr)
          }
        }
      }
      math.setAttribute('role', 'math')
      math.setAttribute('aria-label', source)
      element.replaceChildren(fragment)
      element.classList.add('md-latex-rendered')
    } catch (error) {
      element.title = error.message || '公式渲染失败'
      element.classList.add('md-latex-error')
    }
  }
}
