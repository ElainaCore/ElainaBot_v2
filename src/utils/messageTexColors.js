import { ColorModel } from '@mathjax/src/js/input/tex/color/ColorUtil.js'
import TexError from '@mathjax/src/js/input/tex/TexError.js'

function components(value, count, max = 1) {
  const parts = value.split(/\s*,\s*/)
  if (parts.length !== count || parts.some(n => !/^(?:\d+\.?\d*|\.\d+)$/.test(n) || Number(n) > max)) {
    throw new TexError('BadColorValue', '无效的颜色分量')
  }
  return parts.map(Number)
}

function hex(rgb) {
  return '#' + rgb.map(n => Math.round(n * 255).toString(16).padStart(2, '0')).join('')
}

// 每条消息有自己的颜色表，保留 MathJax 的 RGB、rgb、gray 和命名颜色。
export class MessageColors extends ColorModel {
  normalizeColor(model, value) {
    value = value.trim()
    if (model === 'HTML') {
      if (!/^[0-9a-f]{6}$/i.test(value)) throw new TexError('BadColorValue', 'HTML 颜色需要六位十六进制数')
      return '#' + value
    }
    if (model === 'cmyk') {
      const [c, m, y, k] = components(value, 4)
      return hex([c, m, y].map(n => 1 - Math.min(1, n + k)))
    }
    if (model === 'hsb' || model === 'Hsb') {
      const [h, s, b] = components(value, 3, model === 'Hsb' ? 360 : 1)
      if (s > 1 || b > 1) throw new TexError('BadColorValue', '无效的饱和度或亮度')
      const hue = model === 'Hsb' ? h / 60 : h * 6
      return hex([5, 3, 1].map(i => {
        const k = (i + hue) % 6
        return b * (1 - s * Math.max(0, Math.min(k, 4 - k, 1)))
      }))
    }
    return super.normalizeColor(model, value)
  }

  getColorByName(name) {
    const [first, ...mix] = name.trim().split(/\s*!\s*/)
    let color = super.getColorByName(first)
    if (!mix.length) {
      if (/^[0-9a-f]{6}$/i.test(color)) return '#' + color
      return color
    }
    // xcolor 的 red!30!blue 表示 30% 红色与 70% 蓝色，省略第二个颜色时用白色。
    const context = document.createElement('canvas').getContext('2d')
    const rgb = value => {
      if (!/^(?:[a-z]+|#[0-9a-f]{3,6})$/i.test(value) || !CSS.supports('color', value)) {
        throw new TexError('BadColorValue', '无法混合此颜色')
      }
      context.fillStyle = value
      const match = /^#(..)(..)(..)$/.exec(context.fillStyle)
      if (!match) throw new TexError('BadColorValue', '需要不透明的 RGB 颜色')
      return match.slice(1).map(part => parseInt(part, 16) / 255)
    }
    let parts = rgb(color)
    for (let i = 0; i < mix.length; i += 2) {
      const ratio = components(mix[i], 1, 100)[0] / 100
      const other = rgb(super.getColorByName(mix[i + 1] || 'white'))
      parts = parts.map((n, index) => n * ratio + other[index] * (1 - ratio))
    }
    return hex(parts)
  }
}
