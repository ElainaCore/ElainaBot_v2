<script setup>
import { computed, ref } from 'vue'
import PanelDialog from './PanelDialog.vue'

const props = defineProps({ src: String, cover: Boolean })
const emit = defineEmits(['done', 'close'])
const photo = ref(null), frame = ref(null), zoom = ref(1), x = ref(0), y = ref(0)
const error = ref(''), busy = ref(false), size = ref(null)
const ratio = props.cover ? 9 / 16 : 1
const region = computed(() => {
  if (!size.value) return null
  const { width, height } = size.value
  const w = Math.min(width, height * ratio) / zoom.value, h = w / ratio
  return { w, h, left: (width - w) * (0.5 + x.value), top: (height - h) * (0.5 + y.value) }
})
const placement = computed(() => {
  const r = region.value
  if (!r) return {}
  return { width: size.value.width / r.w * 100 + '%', height: size.value.height / r.h * 100 + '%',
    left: -r.left / r.w * 100 + '%', top: -r.top / r.h * 100 + '%' }
})
function ready() {
  const { naturalWidth: width, naturalHeight: height } = photo.value
  if (width <= 750) {
    error.value = '请上传宽度大于 750 px 的图片'
    return
  }
  size.value = { width, height }
}
let drag
function stopDrag() { drag = null }
function start(e) {
  if (!region.value) return
  frame.value.setPointerCapture(e.pointerId)
  drag = { cx: e.clientX, cy: e.clientY, x: x.value, y: y.value }
}
const clamp = n => Math.max(-.5, Math.min(.5, n))
function move(e) {
  if (!drag || !frame.value.hasPointerCapture(e.pointerId)) return
  const { w, h } = region.value, box = frame.value.getBoundingClientRect()
  const dx = size.value.width - w, dy = size.value.height - h
  x.value = dx > 0 ? clamp(drag.x - (e.clientX - drag.cx) * w / (box.width * dx)) : 0
  y.value = dy > 0 ? clamp(drag.y - (e.clientY - drag.cy) * h / (box.height * dy)) : 0
}
async function confirm() {
  if (busy.value || !region.value) return
  busy.value = true
  try {
    const { left, top, w, h } = region.value
    const canvas = document.createElement('canvas')
    canvas.width = props.cover ? 750 : Math.min(1600, Math.max(751, Math.round(w)))
    canvas.height = Math.round(canvas.width / ratio)
    const ctx = canvas.getContext('2d')
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    ctx.imageSmoothingQuality = 'high'
    ctx.drawImage(photo.value, left, top, w, h, 0, 0, canvas.width, canvas.height)
    for (const quality of [.96, .9, .8, .7]) {
      const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', quality))
      if (blob && blob.size <= 2 * 1024 * 1024) {
        emit('done', new File([blob], 'profile.jpg', { type: blob.type }))
        return
      }
    }
    error.value = '裁剪后图片超过 2 MB，请调整选区'
  } catch { error.value = '图片处理失败，请重新选择' }
  finally { busy.value = false }
}
</script>

<template>
  <PanelDialog :title="cover ? '编辑资料卡封面' : '编辑功能介绍图'" :busy="busy" :error="error" @close="emit('close')">
    <p>拖动或缩放选框裁剪图片</p>
    <div class="crop-stage">
      <div ref="frame" class="crop-frame" :style="{ aspectRatio: ratio, width: 'min(100%,' + 52 * ratio + 'dvh)' }"
        @pointerdown="start" @pointermove="move" @lostpointercapture="stopDrag">
        <img ref="photo" :src="src" alt="裁剪预览" draggable="false" :style="placement" @load="ready" @error="error = '无法读取图片'" />
        <span v-if="cover">资料卡展示区域</span>
      </div>
    </div>
    <label>缩放<input v-model.number="zoom" type="range" min="1" max="4" step=".01" />{{ Math.round(zoom * 100) }}%</label>
    <template #footer>
      <button class="btn" :disabled="busy" @click="emit('close')">取消</button>
      <button class="btn primary" :disabled="busy || !region" @click="confirm">确定</button>
    </template>
  </PanelDialog>
</template>
<style scoped>
p { margin:0 0 12px; color:var(--ink-3); }
.crop-stage { background:#161616; border-radius:10px; overflow:hidden; }
.crop-frame { position:relative; margin:auto; overflow:hidden; touch-action:none; cursor:grab; user-select:none; }
.crop-frame:active { cursor:grabbing; }
.crop-frame img { position:absolute; max-width:none; pointer-events:none; }
.crop-frame span { position:absolute; inset:10% 0 60%; border:1px dashed #fff; box-shadow:0 0 0 100vmax #0005; text-shadow:0 1px 3px #000; color:white; text-align:center; font-size:11px; }
label { margin:14px 0 0; display:flex; gap:12px; align-items:center; font-variant-numeric:tabular-nums; }
input { flex:1; accent-color:var(--accent); }
</style>
