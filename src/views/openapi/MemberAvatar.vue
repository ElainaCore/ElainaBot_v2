<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  id: String,
  name: String,
  src: String,
  group: Boolean,
  size: { type: Number, default: 36 },
})
const failed = ref(false)
const source = computed(() => {
  if (props.src) return props.src.replace(/^http:\/\//i, 'https://')
  if (!/^\d+$/.test(props.id)) return ''
  return props.group ? `https://p.qlogo.cn/gh/${props.id}/${props.id}/` :
    `https://q1.qlogo.cn/g?b=qq&nk=${props.id}&s=100`
})
watch(source, () => { failed.value = false })
</script>

<template>
  <span class="member-picture" :style="{ width: size + 'px', height: size + 'px' }">
    <img v-if="source && !failed" :src="source" :alt="name" referrerpolicy="no-referrer" @error="failed=true" />
    <span v-else>{{ Array.from(name || (group ? '群' : 'QQ'))[0] }}</span>
  </span>
</template>

<style scoped>
.member-picture { display:grid; flex:none; place-items:center; background:var(--accent-soft); color:var(--accent); border-radius:50%; overflow:hidden; font-size:12px; }
.member-picture img { display:block; width:100%; height:100%; object-fit:cover; }
</style>
