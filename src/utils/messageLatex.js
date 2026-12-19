import DOMPurify from 'dompurify'
import { mathjax } from '@mathjax/src/js/mathjax.js'
import { browserAdaptor } from '@mathjax/src/js/adaptors/browserAdaptor.js'
import { RegisterHTMLHandler } from '@mathjax/src/js/handlers/html.js'
import { TeX } from '@mathjax/src/js/input/tex.js'
import { SVG } from '@mathjax/src/js/output/svg.js'
import { MessagePadded } from './messageTexBoxes'
import { MessageColors } from './messageTexColors'
import './messageTexCommands'
import { renderTikz } from './messageTikz'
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
  'physics', 'textcomp', 'textmacros', 'unicode', 'units', 'upgreek', 'verb',
  'message-boxes', 'message-commands'
]

RegisterHTMLHandler(browserAdaptor())
const fontData = new MathJaxTexFont()
for (const extension of [MathJaxBbmFontExtension, MathJaxBboldxFontExtension, MathJaxDsfontFontExtension, MathJaxMhchemFontExtension]) {
  fontData.addExtension(extension)
}

export function typesetMessageLatex(elements) {
  const svgOutput = new SVG({ fontData, fontCache: 'none', mtextInheritFont: true })
  svgOutput.factory.setNodeClass('mpadded', MessagePadded)
  const tex = new TeX({
    packages, tags: 'ams',
    textmacros: { packages: ['text-base', 'message-boxes', 'message-text'] },
    formatError(_jax, error) { throw error }
  })
  tex.parseOptions.packageData.get('color').model = new MessageColors()
  const latex = mathjax.document(document, {
    InputJax: tex,
    OutputJax: svgOutput,
    compileError(_document, _item, error) { throw error }
  })
  for (const element of elements) {
    const source = element.dataset.messageLatex
    const display = element.classList.contains('md-latex-display')
    if (/^\s*\\(?:begin\s*\{(?:tikzpicture|tikzcd|circuitikz|axis|semilogxaxis|semilogyaxis|loglogaxis|polaraxis)\}|tikz\b|usetikzlibrary\b|usepgfplotslibrary\b)/.test(source)) {
      renderTikz(element, source)
      continue
    }
    try {
      const output = latex.convert(source, {
        display,
        containerWidth: element.parentElement?.clientWidth || null,
        family: getComputedStyle(element).fontFamily
      })
      // MathJax 将长除号等路径的笔宽放在样式中。只保留数值，样式本身仍会被移除。
      for (const path of output.querySelectorAll('path[style]')) {
        const width = path.style.strokeWidth
        if (/^\d+(?:\.\d+)?(?:px)?$/.test(width)) path.setAttribute('stroke-width', parseFloat(width))
      }
      const baselines = Array.from(output.querySelectorAll('svg'), svg => svg.style.verticalAlign)
      const fragment = DOMPurify.sanitize(output, {
        RETURN_DOM_FRAGMENT: true,
        ADD_TAGS: ['mjx-container'],
        FORBID_TAGS: ['a', 'foreignobject', 'image', 'style'],
        FORBID_ATTR: ['style', 'id', 'name', 'href', 'xlink:href']
      })
      const math = fragment.firstElementChild
      math.querySelectorAll('svg').forEach((svg, i) => {
        if (/^-?[\d.]+ex$/.test(baselines[i])) svg.style.verticalAlign = baselines[i]
      })
      for (const text of math.querySelectorAll('text[font-family="serif"]')) {
        if (/\p{Script=Han}/u.test(text.textContent)) text.removeAttribute('font-family')
      }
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
