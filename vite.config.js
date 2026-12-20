import { readFileSync, unlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { gzipSync } from 'node:zlib'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 面板服务按原 URL 返回 gzip 或解压后的内容。独立静态部署用 --mode static。
function compressPanelAssets() {
  return {
    name: 'compress-panel-assets',
    apply: (_, env) => env.command === 'build' && env.mode !== 'static',
    writeBundle({ dir }, bundle) {
      for (const name of Object.keys(bundle)) {
        if (!/^assets\/.+\.(js|css)$/.test(name) || name === 'assets/index.js') continue
        const path = join(dir, name)
        const data = readFileSync(path)
        if (data.length < 128 * 1024) continue
        writeFileSync(path + '.gz', gzipSync(data, { level: 9 }))
        unlinkSync(path)
      }
    }
  }
}

export default defineConfig({
  plugins: [vue(), compressPanelAssets()],
  base: '/web/',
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
      load(id) {
        // 聊天图形使用系统字体，清理 SVG 时会移除样式，不打包内嵌字体。
        if (id.endsWith('/@gezhi-io/tikzkit/src/fonts/index.js')) {
          return 'export const fontFamiliesInMarkup = () => [], fontStyleSheet = () => ""'
        }
      }
    }],
    rollupOptions: { output: { entryFileNames: 'assets/[name].js' } }
  },
  server: {
    proxy: {
      '/api': 'http://localhost:8080',
      '/ws': { target: 'ws://localhost:8080', ws: true },
    },
  },
  build: {
    target: 'es2015',
    outDir: '../ElainaBot_v2/web/dist',
    emptyOutDir: true,
    rollupOptions: {
      output: {
        // 资源使用固定文件名，禁止添加内容哈希；更新由服务器缓存控制处理。
        chunkFileNames: 'assets/[name].js',
        entryFileNames: 'assets/[name].js',
        assetFileNames: 'assets/[name].[ext]',
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('/@mathjax/') || id.includes('/mhchemparser/')) return
          if (id.includes('naive-ui')) return 'naive-ui'
          if (id.includes('chart.js') || id.includes('vue-chartjs') || id.includes('chartjs-plugin')) return 'charts'
          if (id.includes('js-yaml')) return 'js-yaml'
          // Keep qrcode and its CommonJS dependencies together to avoid initialization cycles.
          return 'vendor'
        },
      },
    },
  },
})
