<script setup>
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, reactive, ref } from 'vue'
import { copyText } from '../../utils/clipboard'
import AppIcon from './AppIcon.vue'
import PanelDialog from './PanelDialog.vue'

const props = defineProps({ appid: String, request: Function })
const emit = defineEmits(['toast'])
const types = {
  friend: { name:'机器人用户列表', description:'当前机器人的用户：openid、union_openid（当前绑定AppId下的关联数据）、添加时间。' },
  group: { name:'机器人群聊列表', description:'机器人当前还在群内的群：group_openid、union_group_openid（当前绑定AppId下的关联数据）、进群时间。' },
}
const tasks = ref([]), quota = ref({}), loading = ref(true), error = ref(''), quotaError = ref('')
const selected = ref(null), busy = reactive(new Set()), now = ref(Date.now()), polling = ref(false)
let timer, running = false
const beijingDate = time => Math.floor((time + 8 * 3600000) / 86400000)
const post = (operation, fields = {}) => props.request('/cgi-bin/v2/relation_export/' + operation, { bot_appid:Number(props.appid), ...fields })
const active = task => [0,1].includes(Number(task.status ?? 0))
const creating = key => tasks.value.some(t => t.relation_type === key && active(t))
const expired = t => Number(t.status) === 4 || Number(t.expire_time) > 0 && Number(t.expire_time) * 1000 <= now.value
const date = value => value ? new Date(value * 1000).toLocaleString('zh-CN',{hour12:false}) : ''
const visible = computed(() => tasks.value.filter(t => types[t.relation_type] && Number(t.status ?? 0) < 5))
function remaining(t) {
  if (!Number(t.expire_time)) return '可下载'
  const hours = Math.ceil((Number(t.expire_time)*1000-now.value)/3600000)
  return hours >= 24 ? Math.ceil(hours/24) + ' 天内可下载' : hours + ' 小时内可下载'
}
async function loadQuota() {
  quotaError.value = ''
  try {
    const result = await post('get_quota')
    quota.value = Object.fromEntries((result.quotas || []).map(q => [q.relation_type,Number(q.remaining)]))
  } catch (e) { quotaError.value = e.message || '额度查询失败' }
}
async function load() {
  loading.value = true
  error.value = ''
  try {
    const result = await post('list', { cursor:'', limit:20 })
    tasks.value = result.tasks || []
  } catch (e) { error.value = e.message || '导出记录加载失败' }
  finally { loading.value = false }
}
const get = (t, download) => post('get',{ task_id:t.task_id, with_download_urls:download })
async function poll() {
  const previous = now.value
  now.value = Date.now()
  if (beijingDate(now.value) !== beijingDate(previous)) loadQuota()
  if (!running || polling.value || loading.value) return
  polling.value = true
  try {
    await Promise.all(tasks.value.filter(active).map(async task => {
      try {
        const { task: updated } = await get(task,false)
        if (updated && running) Object.assign(task,updated)
      } catch (e) { task.exec_status_info = e.message || '查询失败，将自动重试' }
    }))
  } finally { polling.value = false }
}
function start() {
  if (running) return
  running = true
  loadQuota()
  load()
  timer = setInterval(poll,5000)
}
function stop() { running = false; clearInterval(timer) }
onMounted(start)
onActivated(start)
onBeforeUnmount(stop)
onDeactivated(stop)

async function act(id,operation) {
  if (busy.has(id)) return
  busy.add(id)
  try { await operation() }
  catch (e) { emit('toast',e.message || '操作失败，请重试') }
  finally { busy.delete(id) }
}
function create(key) {
  if (creating(key) || !(quota.value[key] > 0)) return
  act(key, async () => {
    const result = await post('create',{relation_type:key})
    if (!result.task_id) throw new Error('未返回导出任务编号，请刷新后查看')
    quota.value[key] = Math.max(0,quota.value[key]-1)
    tasks.value.unshift({ task_id:result.task_id, relation_type:key, status:0, create_time:Date.now()/1000 })
    await loadQuota()
  })
}
function download(task,copy) {
  act(task.task_id, async () => {
    const { files } = await get(task,true)
    const links = (files || []).filter(f => /^https:\/\//i.test(f.download_url))
    if (!links.length) throw new Error('下载链接获取失败，请重试')
    if (copy) {
      const ok = await copyText(links.map(f => f.download_url).join('\n'))
      emit('toast',ok ? '已复制下载链接，链接短时有效，请尽快使用' : '复制失败')
      return
    }
    for (const file of links) {
      const a = document.createElement('a')
      a.href = file.download_url
      a.rel = 'noopener noreferrer'
      a.download = file.file_name || ''
      a.target = '_blank'
      document.body.appendChild(a)
      a.click()
      a.remove()
    }
  })
}
function remove() {
  const id = selected.value.task_id
  act(id,async () => {
    await post('operate',{ task_id:id, operation_type:2 })
    tasks.value = tasks.value.filter(t=>t.task_id!==id)
    selected.value = null
  })
}
</script>

<template>
  <section class="relations">
    <header><h3>导出用户与群数据</h3>
      <details><summary aria-label="数据导出说明"><AppIcon name="info" :size="16"/></summary>
        <p>在线文件 3 天后过期，请妥善保管 openid 数据，下载后尽快删除在线文件。2026-01-01 前的添加时间或进群时间可能为空。</p>
      </details>
    </header>
    <div class="choices">
      <div v-for="(type,key) in types" :key="key" class="choice">
        <AppIcon v-if="key==='friend'" name="user" :size="23"/>
        <svg v-else width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="13" r="3"/><circle cx="5" cy="6" r="2.5"/><circle cx="19" cy="6" r="2.5"/><path d="M6 22a6 6 0 0 1 12 0M1 14a5 5 0 0 1 6-5M17 9a5 5 0 0 1 6 5"/></svg>
        <div class="choice-copy"><b>{{ type.name }}</b><p tabindex="0" :title="type.description">{{ type.description }}</p></div>
        <button class="btn small" :aria-label="type.name+'：导出'" :disabled="loading || busy.has(key) || creating(key) || !(quota[key]>0)" @click="create(key)">
          {{ busy.has(key) || creating(key) ? '导出中' : quota[key] === 0 ? '今日已导出' : '导出' }}
        </button>
      </div>
    </div>
    <p>每天可操作导出 1 次，次日 00:00（北京时间）重置。</p>
    <p v-if="quotaError" role="alert">{{ quotaError }} <button @click="loadQuota">重试</button></p>
    <h4>最近导出</h4>
    <div class="records">
      <div v-if="error || !visible.length" class="empty">{{ loading ? '加载中…' : error || '暂无导出记录' }} <button v-if="error" @click="load">重试</button></div>
      <div v-for="task in visible" :key="task.task_id" class="task">
        <div class="choice-copy">
          <b>{{ task.file_names?.join('、') || types[task.relation_type].name }}</b>
          <p>{{ date(task.create_time) }}　<template v-if="Number(task.status)===2">{{ Number((task.relation_type==='friend' ? task.friend_cnt : task.group_cnt) || 0).toLocaleString() }} 条　{{ (Number(task.file_bytes || 0)/1024/1024).toFixed(2) }} MB</template></p>
          <p v-if="active(task)" class="progress">{{ task.exec_status_info || '导出中，预估耗时5分钟至1小时' }}</p>
          <p v-else-if="Number(task.status)===3" role="alert">导出失败　{{ task.fail_reason || '请稍后重试' }}</p>
          <p v-else>{{ expired(task) ? '已过期' : remaining(task) }}</p>
        </div>
        <template v-if="Number(task.status)===2 && !expired(task)">
          <button :disabled="busy.has(task.task_id)" @click="download(task,false)">下载</button>
          <button :disabled="busy.has(task.task_id)" @click="download(task,true)">复制链接</button>
        </template>
        <button v-if="!active(task)" aria-label="删除导出记录" :disabled="busy.has(task.task_id)" @click="selected=task"><AppIcon name="trash"/></button>
      </div>
    </div>
  </section>
  <PanelDialog v-if="selected" title="删除导出记录" :busy="busy.has(selected.task_id)" @close="selected=null">
    确认删除这条导出记录及其在线文件？删除后将无法恢复。
    <template #footer><button class="btn" :disabled="busy.has(selected.task_id)" @click="selected=null">取消</button><button class="btn danger" :disabled="busy.has(selected.task_id)" @click="remove">删除</button></template>
  </PanelDialog>
</template>

<style scoped>
.relations { padding:20px 22px; border-radius:22px; background:var(--bg-elev); border:1px solid var(--line); min-width:0; font-size:13px; }
header,.choice,.task { display:flex; align-items:center; gap:12px; }
header { position:relative; gap:8px; margin-bottom:14px; }
h3 { margin:0; font-size:18px; }
h4 { margin:22px 0 8px; }
details summary { display:flex; cursor:pointer; color:var(--ink-4); }
details p { position:absolute; top:100%; left:0; z-index:3; max-width:340px; padding:14px; border:1px solid var(--line); background:var(--bg-elev); border-radius:12px; box-shadow:var(--shadow); }
.choices { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; margin-bottom:8px; }
.choice,.records { border:1px solid var(--line); border-radius:12px; }
.choice,.task { padding:16px; }
.choice-copy { flex:1; min-width:0; overflow-wrap:anywhere; }
.choice p { display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
.choice p:focus { display:block; }
p,.empty { margin:4px 0 0; color:var(--ink-3); font-size:12px; line-height:1.45; }
.choice .btn { border:0; border-radius:8px; padding:7px 13px; font-weight:500; background:color-mix(in srgb,var(--ink) 6%,transparent); }
.empty { padding:26px 0; text-align:center; }
.task+.task { border-top:1px solid var(--line); }
.task { flex-wrap:wrap; }
.task button,.progress,.empty button { color:var(--accent); }
[role=alert] { color:var(--danger); }
@container (max-width:520px) { .choices { grid-template-columns:minmax(0,1fr); } .task .choice-copy { min-width:100%; } }
</style>
