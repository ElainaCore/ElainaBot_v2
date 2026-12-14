<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import axios from '../../utils/axios'
import { responsePayload } from '../../utils/api'
import { safeResourceUrl } from '../../utils/messageMarkdown'

const props = defineProps({
  groupId: { type: String, required: true },
  appid: { type: String, required: true },
  name: { type: String, required: true }
})
defineEmits(['close'])
const items = ref([])
const cursor = ref('')
const loading = ref(false)
const error = ref('')
const controller = new AbortController()

async function loadPage() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const page = responsePayload(await axios.post('/api/message/group-announces', {
      group_id: props.groupId, appid: props.appid, cursor: cursor.value, limit: 10
    }, { signal: controller.signal }))
    if (!Array.isArray(page?.announces)) throw new Error('群公告数据格式异常')
    items.value.push(...page.announces)
    cursor.value = page.next_cursor || ''
  } catch (e) {
    error.value = e.normalizedMessage || e.message || '群公告加载失败'
  } finally {
    loading.value = false
  }
}

function displayTime(value) {
  const time = new Date(value)
  return Number.isNaN(time.getTime()) ? value : time.toLocaleString('zh-CN', { hour12: false })
}

onMounted(loadPage)
onUnmounted(() => controller.abort())
</script>

<template>
  <n-modal :show="true" preset="card" title="群公告" aria-label="群公告"
    style="width: min(560px, calc(100vw - 32px))" @update:show="$emit('close')">
    <div class="announces">
      <strong>{{ name }}</strong>
      <article v-for="(item, index) in items" :key="index">
        <header>
          <span v-if="item.type === 'instruction'">入群须知</span>
          <span v-else-if="item.pinned">置顶</span>
          <b :title="item.publisher_openid">{{ item.publisher_name || item.publisher_openid }}</b>
          <time v-if="item.publish_time" :datetime="item.publish_time">{{ displayTime(item.publish_time) }}</time>
        </header>
        <p v-if="item.content">{{ item.content }}</p>
        <div v-if="item.images?.length" class="pictures">
          <a v-for="(url, i) in item.images.map(safeResourceUrl).filter(Boolean)" :key="i"
            :href="url" target="_blank" rel="noopener noreferrer">
            <img :src="url" alt="公告图片" loading="lazy" referrerpolicy="no-referrer" />
          </a>
        </div>
        <small v-if="item.type !== 'instruction' && item.read_count != null">{{ item.read_count }} 人已读</small>
      </article>
      <div v-if="loading" role="status">正在加载群公告…</div>
      <div v-else-if="error" role="alert">
        {{ error }}
        <n-button size="small" @click="loadPage">重试</n-button>
      </div>
      <n-button v-else-if="cursor" @click="loadPage">加载更多</n-button>
      <div v-else-if="!items.length">暂无群公告或入群须知</div>
    </div>
  </n-modal>
</template>

<style scoped>
.announces {
  display: grid;
  gap: 16px;
  max-height: 65vh;
  overflow-y: auto;
  overflow-wrap: anywhere;
  padding-right: 6px;
}
article { border-top: 1px solid var(--border); padding-top: 14px; }
header, .pictures, [role="alert"] { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
header span { color: var(--accent); background: var(--accent-soft); padding: 2px 7px; border-radius: 5px; font-size: 12px; }
time, small, [role="status"] { font-size: 12px; color: var(--text2); }
time { margin-left: auto; }
p { margin: 10px 0; white-space: pre-wrap; line-height: 1.75; }
.pictures { margin: 10px 0; }
img { display: block; width: 88px; height: 88px; border-radius: 8px; object-fit: cover; }
[role="alert"] { color: var(--danger); }
</style>
