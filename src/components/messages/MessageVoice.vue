<script setup>
import { nextTick, onBeforeUnmount, ref } from 'vue'
import VoiceWorker from '../../utils/messageVoice.worker?worker'

const props = defineProps({ src: { type: String, required: true } })
const emit = defineEmits(['media-load'])
const local = props.src.startsWith(window.location.origin + '/api/media/') && props.src.endsWith('.silk')
const source = ref(local ? '' : props.src)
const player = ref(null)
const loading = ref(false)
const failed = ref(false)
let worker, timer

function stop() {
  worker?.terminate()
  clearTimeout(timer)
  loading.value = false
}

function fail() {
  stop()
  failed.value = true
  emit('media-load')
}

function play() {
  loading.value = true
  try {
    worker = new VoiceWorker()
    timer = setTimeout(fail, 30000)
    worker.onerror = fail
    worker.onmessage = async ({ data }) => {
      if (!data) return fail()
      stop()
      source.value = URL.createObjectURL(data)
      await nextTick()
      // 部分移动浏览器要求再次点按原生播放键。
      player.value?.play().catch(() => {})
    }
    worker.postMessage(props.src)
  } catch {
    fail()
  }
}

onBeforeUnmount(() => {
  stop()
  if (source.value.startsWith('blob:')) URL.revokeObjectURL(source.value)
})
</script>

<template>
  <span v-if="failed">[语音] 文件已过期或无法播放</span>
  <audio v-else-if="source" ref="player" :src="source" controls preload="none" class="message-audio"
    @loadedmetadata="emit('media-load')" @error="fail" />
  <button v-else type="button" class="play-voice" :disabled="loading" @click="play">
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="M3 2v12l10-6z"/></svg>
    {{ loading ? '正在加载…' : '播放语音' }}
  </button>
</template>

<style scoped>
.message-audio {
  display: block;
  max-width: 100%;
  height: 38px;
  margin-top: 5px;
}
.play-voice {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  background: var(--accent-soft);
  border: 0;
  border-radius: 16px;
  color: var(--accent);
  font: inherit;
}
</style>
