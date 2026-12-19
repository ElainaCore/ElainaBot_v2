import DOMPurify from 'dompurify'

let worker
let idleTimer
let queue = Promise.resolve()

function stopWorker() {
  worker?.terminate()
  worker = null
}

function draw(source) {
  clearTimeout(idleTimer)
  worker ??= new Worker(new URL('./messageTikz.worker.js', import.meta.url), { type: 'module' })
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => fail('TikZ 绘图超时'), 6000)
    function fail(message) {
      clearTimeout(timer)
      stopWorker()
      reject(new Error(message))
    }
    worker.onerror = () => fail('TikZ 绘图引擎加载失败')
    worker.onmessage = ({ data }) => {
      clearTimeout(timer)
      worker.onmessage = worker.onerror = null
      idleTimer = setTimeout(stopWorker, 30000)
      if (data.error) reject(new Error(data.error))
      else resolve(data.svg)
    }
    worker.postMessage(source)
  })
}

// 整页只启动一个绘图线程。消息滚出虚拟列表或草稿已修改时跳过失效任务。
export function renderTikz(element, source) {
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
    element.title = error.message || 'TikZ 绘图失败'
    element.classList.add('md-latex-error')
  })
}
