import { pathToFileURL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// TFM 数值都是 2^-20 的整数倍。按字体保存整数，绘图用到时才还原该字体的度量表。
function buildMathMetrics(metrics) {
  const scale = 2 ** 20
  const tables = {}
  for (const [name, font] of Object.entries(metrics)) {
    tables[name] = JSON.stringify(font, (_, value) => {
      if (typeof value !== 'number') return value
      const fixed = value * scale
      if (!Number.isSafeInteger(fixed)) throw new Error(`无法无损转换字体 ${name}`)
      return fixed
    })
  }
  return `
    const tables = ${JSON.stringify(tables)}
    export const cmMathMetrics = {}
    for (const name of Object.keys(tables)) {
      Object.defineProperty(cmMathMetrics, name, {
        enumerable: true, configurable: true,
        get() {
          const font = JSON.parse(tables[name], (_, n) => typeof n === 'number' ? n / ${scale} : n)
          Object.defineProperty(cmMathMetrics, name, { value: font })
          delete tables[name]
          return font
        }
      })
    }
  `
}

export default defineConfig({
  plugins: [vue()],
  base: '/web/',
  resolve: {
    alias: {
      // messageLatex 显式使用 TeX 字体，避免 SVG 输出器再打包一整套未使用的 NewCM。
      '#default-font/svg/default.js': '@mathjax/mathjax-tex-font/mjs/svg/default.js',
      // 使用同一版本的 Vue 3 源码入口，避免 UMD 包内的全局 core-js 补丁。
      'vuedraggable': 'vuedraggable/src/vuedraggable.js',
    }
  },
  worker: {
    plugins: () => [{
      name: 'message-tikz',
      configResolved(config) {
        // 只为绘图线程保留 BigInt，并转义依赖里的多行字符串，避免换行符转换。
        config.esbuild = {
          ...config.esbuild,
          supported: { ...config.esbuild.supported, bigint: true, 'template-literal': false }
        }
      },
      async load(id) {
        // 聊天图形使用系统字体，清理 SVG 时会移除样式，不打包内嵌字体。
        if (id.endsWith('/@gezhi-io/tikzkit/src/fonts/index.js')) {
          return 'export const fontFamiliesInMarkup = () => [], fontStyleSheet = () => ""'
        }
        if (id.endsWith('/@gezhi-io/tikzkit/src/tex/cmMathMetrics.js')) {
          const { cmMathMetrics } = await import(pathToFileURL(id).href)
          return buildMathMetrics(cmMathMetrics)
        }
      }
    }],
    rollupOptions: { output: { entryFileNames: 'assets/[name].js', assetFileNames: 'assets/[name].[ext]' } }
  },
  server: {
    proxy: {
      '/api': 'http://localhost:8080',
      '/ws': { target: 'ws://localhost:8080', ws: true },
    },
  },
  build: {
    target: 'es2015',
    reportCompressedSize: false,
    outDir: '../ElainaBot_v2/web/dist',
    emptyOutDir: true,
    rollupOptions: {
      output: {
        // 资源使用固定文件名，禁止添加内容哈希；更新由服务器缓存控制处理。
        chunkFileNames: 'assets/[name].js',
        entryFileNames: 'assets/[name].js',
        assetFileNames: 'assets/[name].[ext]',
        manualChunks(id) {
          // 消息和日志共用头像后，保持 Vue 导出辅助模块独立，避免其他页面的图标导入随之变化。
          if (id === '\0plugin-vue:export-helper') return '_plugin-vue_export-helper'
          if (!id.includes('node_modules')) return
          if (id.includes('/@mathjax/') || id.includes('/mhchemparser/')) return
          // 数据库组件的主题仍由全局 darkTheme 管理，仅实现随数据库路由加载。
          if (/\/naive-ui\/es\/(data-table|tree|pagination)\/src\//.test(id)) return 'database-ui'
          if (id.includes('/naive-ui/')) return 'naive-ui'
          if (/\/(marked|dompurify)\//.test(id)) return 'markdown'
          if (/\/(vuedraggable|sortablejs|qrcode|dijkstrajs)\//.test(id)) return 'openapi-tools'
          if (id.includes('chart.js') || id.includes('vue-chartjs') || id.includes('chartjs-plugin')) return 'charts'
          if (id.includes('js-yaml')) return 'js-yaml'
          return 'vendor'
        },
      },
    },
  },
})
