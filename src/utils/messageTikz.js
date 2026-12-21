import DOMPurify from 'dompurify'

let worker
let idleTimer
let queue = Promise.resolve()
let activeBatches = 0
let cancelDraw

export function isTikz(source) {
  return /^\s*\\(?:begin\s*\{(?:tikzpicture|tikzcd|circuitikz|axis|semilogxaxis|semilogyaxis|loglogaxis|polaraxis)\}|tikz\b|usetikzlibrary\b|usepgfplotslibrary\b)/.test(source)
}

// 同一轮 DOM 更新可能同时卸载和挂载多条消息，最后一处预览消失后才回收。
export function renderTikzBatch(elements) {
  activeBatches++
  for (const element of elements) renderTikz(element, element.dataset.messageLatex)
  return () => {
    activeBatches--
    if (!activeBatches) queueMicrotask(() => {
      if (activeBatches) return
      cancelDraw?.()
      stopWorker()
    })
  }
}

function stopWorker() {
  clearTimeout(idleTimer)
  worker?.terminate()
  worker = null
}

function draw(source) {
  clearTimeout(idleTimer)
  worker ??= new Worker(new URL('./messageTikz.worker.js', import.meta.url), { type: 'module' })
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => fail('TikZ 绘图超时'), 6000)
    cancelDraw = () => fail('绘图已取消')
    function fail(message) {
      clearTimeout(timer)
      cancelDraw = null
      stopWorker()
      reject(new Error(message))
    }
    worker.onerror = () => fail('TikZ 绘图引擎加载失败')
    worker.onmessage = ({ data }) => {
      clearTimeout(timer)
      cancelDraw = null
      worker.onmessage = worker.onerror = null
      idleTimer = setTimeout(stopWorker, 30000)
      if (data.error) reject(new Error(data.error))
      else resolve(data.svg)
    }
    worker.postMessage(source)
  })
}

// 整页只启动一个绘图线程。消息滚出虚拟列表或草稿已修改时跳过失效任务。
function renderTikz(element, source) {
  queue = queue.then(async () => {
    if (!element.isConnected) return
    const svg = await draw(source)
    if (!element.isConnected) return
    const clean = DOMPurify.sanitize(svg, {
      USE_PROFILES: { svg: true },
      FORBID_TAGS: ['a', 'style', 'foreignobject', 'image', 'use', 'animate', 'set', 'filter'],
      FORBID_ATTR: ['style', 'href', 'xlink:href']
    })
    // 作为独立图片解码，绘图中的 ID 和样式不进入面板 DOM。
    const image = new Image()
    image.alt = source
    image.style.maxWidth = '100%'
    image.style.maxHeight = '70vh'
    image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(clean)
    await image.decode()
    if (!element.isConnected) return
    element.replaceChildren(image)
    element.classList.add('md-latex-rendered')
    element.dispatchEvent(new Event('load'))
  }).catch(error => {
    if (!element.isConnected) return
    element.title = error.message || 'TikZ 绘图失败'
    element.classList.add('md-latex-error')
  })
}
