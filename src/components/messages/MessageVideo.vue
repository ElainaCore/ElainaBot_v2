<script setup>
import { ref, onBeforeUnmount } from 'vue'
import SvgIcon from '../SvgIcon.vue'

defineProps({ src: { type: String, required: true } })
const emit = defineEmits(['media-load', 'error'])

const dialog = ref(null)
const inlinePlayer = ref(null)
const previewOpen = ref(false)
const placeholderSize = ref(null)
const viewport = window.visualViewport
const supportsPreview = typeof window.HTMLDialogElement?.prototype.showModal === 'function'

function fitPreviewToViewport() {
  const style = dialog.value.style
  style.left = `${viewport.offsetLeft}px`
  style.top = `${viewport.offsetTop}px`
  style.width = `${viewport.width}px`
  style.height = `${viewport.height}px`
}

function openPreview() {
  // Keep the timeline row's size while its player is moved into the dialog.
  const { width, height } = inlinePlayer.value.getBoundingClientRect()
  placeholderSize.value = { width: `${width}px`, height: `${height}px` }
  if (viewport) {
    fitPreviewToViewport()
    viewport.addEventListener('resize', fitPreviewToViewport)
    viewport.addEventListener('scroll', fitPreviewToViewport)
  }
  dialog.value.showModal()
  previewOpen.value = true
}

function stopTrackingViewport() {
  viewport?.removeEventListener('resize', fitPreviewToViewport)
  viewport?.removeEventListener('scroll', fitPreviewToViewport)
}

function returnToInline() {
  previewOpen.value = false
  placeholderSize.value = null
  stopTrackingViewport()
}

onBeforeUnmount(stopTrackingViewport)
</script>

<template>
  <div class="video-message">
    <div ref="inlinePlayer" class="inline-player" :style="placeholderSize">
      <Teleport :to="dialog || 'body'" :disabled="!previewOpen">
        <video
          :src="src"
          controls
          :controlslist="supportsPreview ? 'nofullscreen' : undefined"
          playsinline
          preload="none"
          @loadedmetadata="emit('media-load')"
          @error="emit('error')"
        />
      </Teleport>
    </div>
    <button v-if="supportsPreview" class="open-preview" type="button" @click="openPreview">
      <SvgIcon name="open-outline" :size="16" aria-hidden="true" />放大播放
    </button>
    <dialog v-if="supportsPreview" ref="dialog" class="video-preview" aria-label="视频预览" @close="returnToInline">
      <button class="close-preview" type="button" aria-label="关闭视频预览" autofocus @click="dialog.close()">
        <SvgIcon name="x" :size="24" aria-hidden="true" />
      </button>
    </dialog>
  </div>
</template>

<style scoped>
.video-message {
  margin-top: 5px;
}
.inline-player {
  max-width: 100%;
}
.inline-player video {
  display: block;
  max-width: 100%;
  max-height: 200px;
  border-radius: 8px;
}
video[controlslist~='nofullscreen']::-webkit-media-controls-fullscreen-button {
  display: none;
}
.open-preview {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 32px;
  margin-top: 4px;
  padding: 0 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--accent);
  font-size: 12px;
}
.open-preview:hover {
  background: var(--bg3);
}
.video-preview {
  position: fixed;
  inset: 0 auto auto 0;
  box-sizing: border-box;
  width: 100%;
  height: 100%;
  max-width: none;
  max-height: none;
  margin: 0;
  padding: max(8px, env(safe-area-inset-top, 0px)) max(8px, env(safe-area-inset-right, 0px))
    max(8px, env(safe-area-inset-bottom, 0px)) max(8px, env(safe-area-inset-left, 0px));
  overflow: hidden;
  border: 0;
  background: #000;
  color: #fff;
}
.video-preview[open] {
  display: flex;
  flex-direction: column;
}
.video-preview::backdrop {
  background: #000;
}
.video-preview video {
  flex: 1;
  min-height: 0;
  width: 100%;
  object-fit: contain;
}
.close-preview {
  display: grid;
  flex: none;
  align-self: flex-end;
  place-items: center;
  width: 44px;
  height: 44px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: #242424;
  color: inherit;
}
</style>
