<script setup>
import { nextTick, onBeforeUnmount, ref } from 'vue'

const props = defineProps({ file: { type: Object, required: true } })
const emit = defineEmits(['preview'])
const expanded = ref(false)
const actions = { image: '预览图片', video: '播放视频', audio: '播放音频', file: '查看文件' }
const player = ref(null)
const audioOpen = ref(false)
const playing = ref(false)
const failed = ref(false)

function audioFailed() {
  playing.value = audioOpen.value = false
  failed.value = true
}

async function toggleAudio() {
  if (player.value && !player.value.paused) return player.value.pause()
  if (!audioOpen.value) {
    failed.value = false
    audioOpen.value = true
    await nextTick()
  }
  const audio = player.value
  if (!audio) return
  try {
    await audio.play()
  } catch (error) {
    // 移动浏览器若要求额外手势，仍可使用下方原生播放控件。
    if (player.value === audio && !['AbortError', 'NotAllowedError'].includes(error.name)) audioFailed()
  }
}

onBeforeUnmount(() => player.value?.pause())

function open() {
  if (props.file.kind === 'file') expanded.value = !expanded.value
  else if (props.file.kind === 'audio') toggleAudio()
  else emit('preview', props.file.src, props.file.kind)
}
</script>

<template>
  <div class="group-file">
    <button
      class="group-file-card"
      type="button"
      :aria-label="(playing ? '暂停音频' : actions[file.kind]) + ' ' + file.filename"
      :aria-pressed="file.kind === 'audio' ? playing : undefined"
      :aria-expanded="file.kind === 'file' ? expanded : undefined"
      :title="file.filename"
      :disabled="!file.src"
      @click="open"
    >
      <span class="group-file-info">
        <span v-if="expanded" class="full-name">{{ file.filename }}</span>
        <span v-else class="file-name"><bdi>{{ file.stem }}</bdi>{{ file.suffix }}</span>
        <small v-if="expanded">普通文件 · {{ file.bytes === null ? file.size : file.bytes.toLocaleString() + ' 字节' }}</small>
        <small v-else>{{ file.size }}{{ !file.src ? ' / 链接不可用' : '' }}</small>
      </span>
      <svg viewBox="0 0 38 44" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M5 1h20l11 11v27q0 4-4 4H5q-4 0-4-4V5q0-4 4-4Z" fill="var(--bg3)" stroke="var(--border)" stroke-width="1.3"/>
        <path d="M25 2v7q0 3 3 3h7" stroke="var(--border)" stroke-width="1.3"/>
        <path v-if="file.kind === 'video'" d="M15 19v13l10-6.5Z" fill="currentColor" stroke="none"/>
        <g v-else-if="file.kind === 'audio'">
          <path d="M15 31V20l11-3v11M15 23l11-3"/>
          <g fill="currentColor" stroke="none">
            <ellipse cx="12" cy="31" rx="4" ry="3"/>
            <ellipse cx="23" cy="28" rx="4" ry="3"/>
          </g>
        </g>
        <g v-else-if="file.kind === 'image'">
          <circle cx="14" cy="21" r="2"/>
          <path d="M9 31l6-5 4 3 5-7 5 9"/>
        </g>
        <path v-else d="M10 19h17M10 25h11M10 31h7"/>
      </svg>
    </button>
    <a
      v-if="file.download"
      class="group-file-download"
      :href="file.download"
      :download="file.filename"
      :aria-label="'下载 ' + file.filename"
      title="保存文件"
      referrerpolicy="no-referrer"
    >
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M10 4h4v9h5l-7 7-7-7h5Z" fill="currentColor"/></svg>
    </a>
    <audio
      v-if="audioOpen"
      ref="player"
      :src="file.src"
      :aria-label="file.filename"
      controls
      controlslist="nodownload"
      preload="none"
      @play="playing = true"
      @pause="playing = false"
      @ended="playing = false"
      @error="audioFailed"
    />
    <small v-if="failed" class="audio-error" role="alert">音频无法播放，链接可能已过期或格式不支持，可尝试下载。</small>
    <span class="group-file-tag">群文件</span>
  </div>
</template>

<style scoped>
.group-file {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 40px;
  align-items: end;
  row-gap: 5px;
  width: 290px;
  max-width: 100%;
}
.group-file + .group-file,
.message-bubble + .group-file {
  margin-top: 7px;
}
.group-file-card {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  min-height: 72px;
  padding: 11px 13px;
  border: 1px solid var(--message-line);
  border-radius: 10px;
  background: var(--bg2);
  color: var(--text);
  text-align: left;
  box-shadow: 0 1px 2px #00000006;
}
.group-file-card:enabled:hover {
  border-color: color-mix(in srgb, var(--accent) 42%, var(--message-line));
}
.group-file-info {
  flex: 1;
  min-width: 0;
  font-size: 15px;
  line-height: 1.45;
}
.file-name {
  display: flex;
  white-space: nowrap;
}
.file-name bdi {
  overflow: hidden;
  text-overflow: ellipsis;
}
.full-name {
  overflow-wrap: anywhere;
}
.group-file-info small {
  display: block;
  margin-top: 5px;
  font-size: 11px;
  color: var(--text2);
}
.group-file-card svg {
  width: 36px;
  flex: none;
  color: var(--text3);
}
.group-file-card[aria-pressed='true'] svg {
  color: var(--accent);
}
.group-file audio {
  grid-column: 1 / -1;
  width: 100%;
  min-width: 0;
  height: 38px;
}
.audio-error {
  grid-column: 1 / -1;
  color: var(--text2);
  font-size: 12px;
}
.group-file-download {
  display: grid;
  place-items: center;
  height: 40px;
  margin-bottom: -7px;
  color: var(--text);
  border-radius: 50%;
}
.group-file-download svg {
  width: 26px;
  height: 26px;
  padding: 3px;
  background: var(--bg2);
  border: 1px solid var(--message-line);
  border-radius: 50%;
}
.group-file-download:hover svg {
  color: var(--accent);
  border-color: currentColor;
}
.group-file-tag {
  grid-column: 1;
  justify-self: start;
  padding: 2px 7px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--text2) 9%, transparent);
  color: var(--text2);
  font-size: 11px;
}
</style>
