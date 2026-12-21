<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import AppIcon from './AppIcon.vue'

const props = defineProps({ title: String, width: { type: Number, default: 480 }, busy: Boolean, error: String, compact: Boolean, editor: Boolean })
const emit = defineEmits(['close'])
const panel = ref(null)
const previous = document.activeElement
function close() { if (!props.busy) emit('close') }
function cycle(event) {
  const nodes = panel.value.querySelectorAll('button:enabled,input:enabled,select:enabled,a[href],[tabindex="0"]')
  const first = nodes[0], last = nodes[nodes.length - 1]
  if (!nodes.length || event.shiftKey && [first, panel.value].includes(document.activeElement) ||
      !event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    const target = event.shiftKey ? last : first
    target?.focus()
  }
}
onMounted(() => {
  const target = panel.value.querySelector('[autofocus]') || panel.value
  target.focus({ preventScroll: true })
})
onBeforeUnmount(() => previous?.focus({ preventScroll: true }))
</script>
<template>
  <div class="qq-overlay" @click.self="close" @keydown.esc.stop="close" @keydown.tab="cycle">
    <section ref="panel" class="qq-dialog" :class="{ compact, editor }" role="dialog" aria-modal="true" tabindex="-1" :aria-label="title" :style="{ width: width + 'px' }">
      <header><h3>{{ title }}</h3><button class="qq-x" aria-label="关闭弹窗" :disabled="busy" @click="close"><AppIcon name="close" /></button></header>
      <div class="qq-content"><slot /></div>
      <p v-if="error" role="alert">{{ error }}</p>
      <footer v-if="$slots.footer"><slot name="footer" /></footer>
    </section>
  </div>
</template>
<style scoped>
.qq-overlay { --accent:#09f; position:fixed; inset:0; z-index:2000; display:grid; place-items:center; padding:16px; background:rgba(0,0,0,.38); backdrop-filter:blur(5px); grid-template-columns:minmax(0,1fr); }
.qq-dialog { display:flex; flex-direction:column; padding:24px; max-height:calc(100dvh - 32px); max-width:100%; border-radius:28px; background:var(--bg-elev); color:var(--ink); box-shadow:0 10px 54px #0002; outline:none; font-size:13px; line-height:1.55; }
header, footer { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
header { justify-content:space-between; margin-bottom:12px; }
header h3 { margin:0; font-size:18px; line-height:22px; font-weight:650; }
.qq-x { display:grid; place-items:center; width:28px; height:28px; margin:-4px; color:var(--ink-4); border-radius:8px; }
.qq-x:hover { background:var(--bg-sunken); color:var(--ink); }
.qq-content { overflow:auto; overscroll-behavior:contain; min-height:0; }
[role=alert] { margin:10px 0 0; color:var(--danger); overflow-wrap:anywhere; }
footer:empty { display:none; }
footer { justify-content:flex-end; margin-top:24px; }
.qq-dialog footer :deep(.btn) { border:none; height:30px; min-width:64px; justify-content:center; padding:0 13px; border-radius:8px; box-shadow:none!important; font-size:13px; font-weight:500; }
footer :deep(.btn:not(.primary,.danger)) { background:color-mix(in srgb,var(--ink) 6%,transparent); }
footer :deep(small) { font-size:12px; color:var(--ink-3); margin-right:auto; }
.qq-dialog.compact { padding:20px 24px 24px; border:1px solid var(--op-border); font-size:13px; line-height:1.45; }
.compact header { align-items:flex-start; }
.compact h3 { line-height:1.45; font-weight:700; }
.compact.editor h3 { line-height:24px; }
.compact .qq-x { padding:0; width:24px; height:24px; margin:0 -4px 0 0; }
.compact .qq-content { overflow-x:hidden; }
.compact footer :deep(.btn) { display:inline-flex; align-items:center; padding:4px 12px; line-height:20px; border:1px solid transparent; }
.compact footer :deep(.btn:not(.primary,.danger)) { color:var(--ink); background:var(--qq-control); }
.compact footer :deep(.btn.primary) { color:#fff; background:var(--accent); }
.compact footer :deep(.btn.danger) { background:#ff3b30; color:#fff; }
.compact footer :deep(.btn:hover:not(:disabled)) { filter:brightness(.96); }
@media(max-width:520px) { .qq-dialog { padding:18px; border-radius:20px; } footer :deep(small) { width:100%; } }
</style>
