import { tikzToSvg } from '@gezhi-io/tikzkit'

// 只使用内置的纯 JS 解释器，不提供文件系统、外部 TeX 或自定义加载器。
self.onmessage = ({ data }) => {
  try {
    // tikz-cd 的旧版方向参数会被解释器误当成箭头标签。
    const source = /\\begin\s*\{tikzcd\}/.test(data)
      ? data.replace(/\\(ar|arrow)\s*\{([lrud]+)\}/g, '\\$1[$2]')
      : data
    const { ok, svg, diagnostics } = tikzToSvg(source, { mathRenderer: 'svg-text', fontUrlPrefix: '' })
    if (!ok || !svg || !/<(?:path|text|rect|circle|ellipse|line|polyline|polygon)\b/.test(svg)) {
      throw new Error(diagnostics[0]?.message || '无法绘制 TikZ 图形')
    }
    if (svg.length > 2_000_000) throw new Error('TikZ 图形过于复杂')
    self.postMessage({ svg })
  } catch (error) {
    self.postMessage({ error: error.message || 'TikZ 绘图失败' })
  }
}
