<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useDialog } from 'naive-ui'
import axios from '../utils/axios'
import { responseMessage, responsePayload, responseOk } from '../utils/api'
import { urlHost } from '../utils/format'
import SvgIcon from '../components/SvgIcon.vue'

const dialog = useDialog()
const ver = ref({})
const check = ref(null)
const checking = ref(false)
const updating = ref(false)
const skipBackup = ref(false)
const progress = ref({ stage: 'idle', message: '', progress: 0, is_updating: false })
const logs = ref([])
const logsLoading = ref(false)
const logsError = ref('')
const mirrors = ref([])
const tested = ref([])
const testing = ref(false)
const customMirror = ref('')
const uploadFile = ref(null)
const uploadFileRef = ref(null)
const uploadVersion = ref('')
const uploadSkip = ref(false)
const uploading = ref(false)
const uploadMsg = ref('')
const uploadErr = ref(false)
const dependencies = ref({ stage: 'idle' })
const updateBusy = computed(() => updating.value || uploading.value || progress.value.is_updating || dependencies.value.is_updating)
const dependenciesText = computed(() => {
  const status = dependencies.value
  if (status.is_updating) return status.message || '正在后台更新依赖…'
  if (status.stage === 'failed') return status.message || '依赖更新失败，请重试。'
  if (status.restart_required) return status.message || '依赖已更新，下次重启框架时生效。'
  if (status.stage === 'completed') return status.message || '依赖已是最新版本。'
  return ''
})

const STAGE_MAP = { checking: '检查中', downloading: '下载中', backing_up: '备份中', updating: '更新中', completed: '完成', failed: '失败', preparing: '准备中' }
const stageLabel = computed(() => STAGE_MAP[progress.value.stage] || progress.value.stage)

const statusText = computed(() => {
  if (checking.value) return '检查中'
  if (!check.value) return '未检查'
  if (check.value.error) return '检查失败'
  return check.value.has_update ? '有新版本' : '已是最新'
})
const statCards = computed(() => [
  { label: '当前版本', value: ver.value.version || 'unknown', icon: 'cloud-download', color: 'c-blue' },
  { label: '最新版本', value: check.value?.latest_version || '—', icon: 'rocket', color: 'c-purple' },
  { label: '更新状态', value: statusText.value, icon: 'alert-circle', color: check.value?.error || check.value?.has_update ? 'c-orange' : 'c-green' },
  { label: '更新时间', value: ver.value.update_time || '—', icon: 'time', color: 'c-teal' },
])

const mergedMirrors = computed(() => {
  if (tested.value.length) {
    const set = new Set(tested.value.map(m => m.mirror))
    const rest = testing.value ? mirrors.value.filter(m => !set.has(m)).map(m => ({ mirror: m, latency: 0, success: false, _tested: false })) : []
    if (!set.has('') && testing.value) rest.push({ mirror: '', latency: 0, success: false, _tested: false })
    return [...tested.value, ...rest]
  }
  const list = mirrors.value.map(m => ({ mirror: m, latency: 0, success: false, _tested: false }))
  list.push({ mirror: '', latency: 0, success: false, _tested: false })
  return list
})

async function fetchVersion() { try { ver.value = responsePayload(await axios.get('/api/update/version')); customMirror.value = ver.value.custom_mirror || '' } catch {} }
async function checkUpdate() { checking.value = true; try { check.value = responsePayload(await axios.get('/api/update/check')) } catch (e) { check.value = { has_update: false, error: e.normalizedMessage || e.message } } finally { checking.value = false } }
async function fetchLogs() {
  logsLoading.value = true; logsError.value = ''
  try { const r = await axios.get('/api/update/changelog'); if (!responseOk(r)) { logsError.value = responseMessage(r, 'API 请求失败'); logs.value = [] } else logs.value = responsePayload(r) || [] }
  catch (e) { logsError.value = e.normalizedMessage || responseMessage(e.response, e.message || '获取失败'); logs.value = [] }
  finally { logsLoading.value = false }
}

async function startUpdate(version) {
  if (updateBusy.value) return
  updating.value = true; progress.value = { stage: 'preparing', message: '准备中...', progress: 0, is_updating: true }
  try { const params = { skip_backup: skipBackup.value }; version ? params.version = version : params.force = true; await axios.post('/api/update/start', params); pollProgress() }
  catch (e) { progress.value = { stage: 'failed', message: e.normalizedMessage || e.message, progress: 0, is_updating: false }; updating.value = false }
}

let pollId = 0
async function pollProgress(resume = false) {
  const id = ++pollId
  while (id === pollId) {
    try {
      const d = responsePayload(await axios.get('/api/update/progress'))
      if (id !== pollId) return
      if (resume && !d?.is_updating) return
      resume = false
      if (d) progress.value = d
      if (!d?.is_updating) {
        updating.value = false
        if (d?.stage === 'completed') { fetchVersion(); notifyCompleted() }
        return
      }
    } catch { if (resume) return }
    await new Promise(r => setTimeout(r, 1000))
  }
}

const dependenciesUrl = '/api/update/dependencies'
let dependenciesTimer
let dependenciesRequest
async function syncDependencies(start = false) {
  if (start && updateBusy.value) return
  clearTimeout(dependenciesTimer)
  dependenciesRequest?.abort()
  dependenciesRequest = new AbortController()
  const { signal } = dependenciesRequest
  if (start) dependencies.value = { stage: 'running', is_updating: true }
  try {
    const response = start
      ? await axios.post(dependenciesUrl, null, { signal })
      : await axios.get(dependenciesUrl, { signal })
    if (signal.aborted) return
    const status = responsePayload(response)
    if (!responseOk(response) || !status?.stage) {
      dependencies.value = { stage: 'failed', message: responseMessage(response, '无法读取依赖更新状态') }
      return
    }
    dependencies.value = status
    if (status.is_updating) dependenciesTimer = setTimeout(syncDependencies, 1500)
  } catch (error) {
    if (signal.aborted) return
    if (start && error.response?.status === 409) {
      pollProgress(true)
      return syncDependencies()
    }
    if (dependencies.value.is_updating && (!error.response || (!start && error.response.status >= 500))) {
      // 提交结果未知时只查询任务状态，避免重复发起更新。
      dependencies.value.message = '暂时无法获取依赖更新状态，正在重试…'
      dependenciesTimer = setTimeout(syncDependencies, 3000)
    } else {
      dependencies.value = { stage: 'failed', message: error.normalizedMessage || error.message }
    }
  }
}

function notifyCompleted() {
  dialog.success({ title: '更新完成', content: '更新完成，请重启框架和清理浏览器缓存，防止出现异常现象。', positiveText: '知道了' })
}

async function fetchMirrors() { try { const data = responsePayload(await axios.get('/api/update/mirrors')); mirrors.value = data?.mirrors || []; if (data?.custom_mirror) customMirror.value = data.custom_mirror } catch {} }
async function saveMirror() { try { await axios.post('/api/update/mirror', { mirror: customMirror.value }) } catch {} }

function testMirrors() {
  testing.value = true; tested.value = []
  const es = new EventSource('/api/update/test-mirrors')
  es.onmessage = e => { try { const d = JSON.parse(e.data); if (d.done) { es.close(); testing.value = false; return }; tested.value = [...tested.value, { ...d, _tested: true }].sort((a, b) => a.success === b.success ? a.latency - b.latency : a.success ? -1 : 1) } catch {} }
  es.onerror = () => { es.close(); testing.value = false }
}

function onFileChange(e) { uploadFile.value = e.target.files?.[0] || null; uploadMsg.value = '' }
async function uploadUpdate() {
  if (!uploadFile.value || updateBusy.value) return; uploading.value = true; uploadMsg.value = ''; uploadErr.value = false
  try { const fd = new FormData(); fd.append('file', uploadFile.value); if (uploadVersion.value) fd.append('version_name', uploadVersion.value); fd.append('skip_backup', uploadSkip.value ? 'true' : 'false'); const r = await axios.post('/api/update/upload', fd, { timeout: 120000 }); uploadMsg.value = responseMessage(r, '上传成功'); pollProgress() }
  catch (e) { uploadMsg.value = e.normalizedMessage || responseMessage(e.response, e.message || '上传失败'); uploadErr.value = true }
  finally { uploading.value = false }
}

onMounted(() => { fetchVersion(); checkUpdate(); fetchLogs(); fetchMirrors(); pollProgress(true); syncDependencies() })
onUnmounted(() => {
  pollId++
  clearTimeout(dependenciesTimer)
  dependenciesRequest?.abort()
})
</script>

<template>
  <div class="upd-page">
    <div class="ui-stat-grid upd-stats">
      <div v-for="s in statCards" :key="s.label" :class="['ui-stat', s.color]">
        <div class="ui-stat-top">
          <div class="ui-stat-ic"><SvgIcon :name="s.icon" :size="17" /></div>
          <div class="ui-stat-label">{{ s.label }}</div>
        </div>
        <div class="ui-stat-val upd-stat-val">{{ s.value }}</div>
        <SvgIcon :name="s.icon" :size="68" class="ui-stat-bg" />
      </div>
    </div>

    <div v-if="check?.has_update || check?.error" class="upd-card">
      <div class="upd-card-header">
        <span class="upd-title"><SvgIcon name="refresh" :size="15" class="upd-title-ic" />{{ check.has_update ? '发现新版本' : '更新检查失败' }}</span>
        <template v-if="check.has_update">
          <span class="upd-badge upd-badge-new">有新版本</span>
          <span v-if="check.latest_version" class="upd-ver">最新: {{ check.latest_version }}</span>
        </template>
      </div>
      <div v-if="check.has_update" class="upd-card-actions">
        <button class="btn btn-primary" @click="startUpdate()" :disabled="updateBusy">一键更新到最新</button>
        <label class="upd-check"><input type="checkbox" v-model="skipBackup" /> 跳过备份</label>
      </div>
      <div v-if="check.error" class="upd-error">{{ check.error }}</div>
    </div>

    <div v-if="progress.is_updating || progress.stage === 'completed' || progress.stage === 'failed'" class="upd-card">
      <div class="upd-card-header">
        <span :class="['upd-badge', { 'upd-badge-new': progress.is_updating, 'upd-badge-ok': progress.stage === 'completed', 'upd-badge-err': progress.stage === 'failed' }]">{{ stageLabel }}</span>
      </div>
      <div class="upd-progress-bar"><div class="upd-progress-fill" :style="{ width: progress.progress + '%' }" /></div>
      <div class="upd-progress-msg">{{ progress.message }}</div>
    </div>

    <div class="upd-cols">
      <div class="upd-card upd-col-log">
        <div class="upd-card-header upd-log-header">
          <span class="upd-title"><SvgIcon name="document-text" :size="15" class="upd-title-ic" />更新日志</span>
          <div class="upd-community-links">
            <button class="btn btn-xs upd-deps-btn" type="button" @click="syncDependencies(true)"
              :disabled="updateBusy" :aria-busy="!!dependencies.is_updating" title="后台更新依赖，下次重启框架时生效">
              <SvgIcon :name="dependencies.is_updating ? 'refresh' : 'cube'" :size="14" aria-hidden="true" />
              {{ dependencies.is_updating ? '更新中…' : '更新依赖' }}
            </button>
            <a href="https://qm.qq.com/q/pQ3sp0xTyg" target="_blank" rel="noopener noreferrer"
              class="upd-icon-action" title="QQ 交流群" aria-label="QQ 交流群">
              <img src="/qq.svg" alt="" width="22" height="22" />
            </a>
            <a href="https://github.com/ElainaCore/ElainaBot_v2" target="_blank" rel="noopener"
              title="GitHub" aria-label="GitHub" class="upd-icon-action upd-github"><SvgIcon name="github" :size="16" /></a>
            <button class="btn btn-xs" @click="fetchLogs" :disabled="logsLoading">{{ logsLoading ? '加载...' : '刷新' }}</button>
          </div>
        </div>
        <div v-if="dependenciesText" class="upd-deps-status" role="status" :class="dependencies.stage">
          <SvgIcon :name="dependencies.stage === 'failed' ? 'alert-circle' : dependencies.is_updating ? 'cube' : 'check'" :size="15" aria-hidden="true" />
          <span>{{ dependenciesText }}</span>
        </div>
        <div class="upd-log-wrap">
        <div class="upd-log-list">
          <div v-for="log in logs" :key="log.sha" class="upd-log-item">
            <div class="upd-log-sha">
              <a v-if="log.url" :href="log.url" target="_blank" class="upd-log-link" :title="'在 GitHub 上查看 ' + log.sha"><code>{{ log.sha }}</code></a>
              <code v-else>{{ log.sha }}</code>
              <span class="upd-log-date">{{ log.date }}</span>
            </div>
            <div class="upd-log-msg">{{ log.message }}</div>
            <div class="upd-log-author">{{ log.author }}</div>
            <div class="upd-log-actions"><button class="btn btn-xs" @click="startUpdate(log.full_sha)" :disabled="updateBusy" title="更新到此版本">更新到此版本</button></div>
          </div>
          <div v-if="logsError" class="upd-error">{{ logsError }}</div>
          <div v-else-if="!logs.length && !logsLoading" class="upd-empty">暂无更新日志</div>
        </div>
        </div>
      </div>

      <div class="upd-col-right">
        <div class="upd-card">
          <div class="upd-card-header">
            <span class="upd-title"><SvgIcon name="globe" :size="15" class="upd-title-ic" />镜像选择</span>
            <span v-if="customMirror" class="upd-cur-mirror">当前: {{ urlHost(customMirror, 'GitHub 直连') }}</span>
            <span class="upd-spacer" />
            <button class="btn btn-xs" @click="testMirrors" :disabled="testing">{{ testing ? '测速中...' : '测速' }}</button>
          </div>
          <div class="upd-mirror-custom">
            <input v-model="customMirror" placeholder="自定义镜像 URL (留空=自动选择最快)" class="upd-input" />
            <button class="btn btn-xs" @click="saveMirror">保存</button>
            <button v-if="customMirror" class="btn btn-xs" @click="customMirror = ''; saveMirror()">清除</button>
          </div>
          <div class="upd-mirror-list">
            <div v-for="(m, i) in mergedMirrors" :key="m.mirror || 'direct'" :class="['upd-mirror-item', { 'upd-mirror-active': customMirror === m.mirror }]">
              <span class="upd-mirror-rank">{{ i + 1 }}</span>
              <span class="upd-mirror-name" :title="m.mirror || 'GitHub 直连'">{{ urlHost(m.mirror, 'GitHub 直连') }}</span>
              <span v-if="m._tested" :class="['upd-mirror-latency', { ok: m.success, fail: !m.success }]">{{ m.success ? m.latency + 's' : '超时' }}</span>
              <span v-else-if="testing" class="upd-mirror-testing">测速中...</span>
              <button class="btn btn-xs" @click="customMirror = m.mirror; saveMirror()">使用</button>
            </div>
          </div>
        </div>

        <div class="upd-card">
          <div class="upd-card-header"><span class="upd-title"><SvgIcon name="upload" :size="15" class="upd-title-ic" />上传更新包</span></div>
          <div class="upd-upload-body">
            <input type="file" ref="uploadFileRef" accept=".zip" @change="onFileChange" class="upd-file-input" />
            <input v-model="uploadVersion" placeholder="版本名 (可选)" class="upd-input" />
            <label class="upd-check"><input type="checkbox" v-model="uploadSkip" /> 跳过备份</label>
            <button class="btn btn-primary btn-sm" @click="uploadUpdate" :disabled="!uploadFile || updateBusy">{{ uploading ? '上传中...' : '上传并更新' }}</button>
            <div v-if="uploadMsg" :class="['upd-upload-msg', { err: uploadErr }]">{{ uploadMsg }}</div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.upd-page { width:100% }
.upd-stats { grid-template-columns:repeat(4,1fr) }
.upd-stat-val { font-size:18px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
.upd-card { background:var(--bg2); border:1px solid var(--border); border-radius:var(--radius); box-shadow:var(--shadow-sm); padding:18px; margin-bottom:12px }
.upd-card-header { display:flex; align-items:center; gap:10px; margin-bottom:12px; font-size:14px; color:var(--text) }
.upd-title { display:inline-flex; align-items:center; gap:6px; font-weight:600; white-space:nowrap; flex-shrink:0 }
.upd-title-ic { color:var(--accent) }
.upd-spacer { flex:1 }
.upd-card-actions { display:flex; align-items:center; gap:12px }
.upd-badge { font-size:11px; padding:2px 10px; border-radius:10px; font-weight:600 }
.upd-badge-new { background:#58a6ff22; color:#58a6ff }
.upd-badge-ok { background:#3fb95022; color:#3fb950 }
.upd-badge-err { background:#f8514922; color:#f85149 }
.upd-ver { color:var(--text2); font-size:12px }
.upd-error { color:#f85149; font-size:12px; margin-top:6px }
.upd-progress-bar { height:6px; background:var(--border); border-radius:3px; overflow:hidden; margin-bottom:6px }
.upd-progress-fill { height:100%; background:var(--accent); border-radius:3px; transition:width .3s }
.upd-progress-msg { color:var(--text2); font-size:12px }
.upd-check { display:flex; align-items:center; gap:4px; font-size:12px; color:var(--text2); cursor:pointer }
.upd-check input { accent-color:var(--accent) }
.upd-cols { display:flex; gap:12px; align-items:stretch }
.upd-card:last-child { margin-bottom:0 }
.upd-col-log { flex:1; min-width:0; min-height:0; display:flex; flex-direction:column }
.upd-col-right { width:380px; flex-shrink:0; display:flex; flex-direction:column; gap:12px }
.upd-log-wrap { flex:1; min-height:0; position:relative }
.upd-log-list { position:absolute; inset:0; overflow-y:auto }
.upd-log-item { padding:8px 0; border-bottom:1px solid var(--border) }
.upd-log-item:last-child { border-bottom:none }
.upd-log-sha { display:flex; align-items:center; gap:8px; margin-bottom:2px }
.upd-log-sha code { font-size:11px; background:var(--bg3); padding:1px 6px; border-radius:4px; color:var(--accent) }
.upd-log-link { text-decoration:none }
.upd-log-link:hover code { background:rgba(var(--accent-rgb,99,102,241),.2); cursor:pointer }
.upd-log-date { color:var(--text3); font-size:11px }
.upd-log-msg { color:var(--text); font-size:13px; line-height:1.5; word-break:break-word }
.upd-log-author { color:var(--text3); font-size:11px; margin-top:2px }
.upd-log-actions { margin-top:4px }
.upd-empty { color:var(--text3); text-align:center; padding:20px 0; font-size:12px }
.upd-log-header { flex-wrap:wrap }
.upd-community-links { display:flex; align-items:center; flex-wrap:wrap; gap:4px; margin-left:auto }
.upd-deps-btn { display:inline-flex; align-items:center; gap:4px; min-height:25px }
.upd-deps-btn .svg-icon { color:var(--accent) }
.upd-deps-status { display:flex; align-items:flex-start; gap:6px; border-radius:6px; background:var(--bg3); margin:0 0 10px; padding:7px 9px; font-size:12px; line-height:1.5; overflow-wrap:anywhere; color:var(--text2) }
.upd-deps-status .svg-icon { margin-top:1px; color:var(--success) }
.upd-deps-status.running .svg-icon { color:var(--accent) }
.upd-deps-status.failed .svg-icon { color:var(--danger) }
@media(prefers-reduced-motion:no-preference) { .upd-deps-btn[aria-busy="true"] .svg-icon { animation:rotate-deps 1.2s linear infinite } }
@keyframes rotate-deps { to { transform:rotate(360deg) } }
.upd-icon-action { display:inline-flex; align-items:center; justify-content:center; width:28px; height:28px; flex-shrink:0; padding:0; border:0; border-radius:6px; background:transparent; color:var(--text2); text-decoration:none; cursor:pointer; transition:color .15s,background .15s }
.upd-icon-action:hover { color:var(--accent); background:var(--accent-soft) }
.upd-icon-action:focus-visible { outline:2px solid var(--accent); outline-offset:2px }
.upd-mirror-custom { display:flex; gap:6px; margin-bottom:8px }
.upd-input { flex:1; background:var(--bg3); border:1px solid var(--border); border-radius:6px; padding:4px 8px; font-size:12px; color:var(--text); outline:none }
.upd-input:focus { border-color:var(--accent) }
.upd-mirror-list { max-height:260px; overflow-y:auto }
.upd-mirror-item { display:flex; align-items:center; gap:6px; padding:4px 0; font-size:12px; border-bottom:1px solid var(--border) }
.upd-mirror-item:last-child { border-bottom:none }
.upd-mirror-active { background:var(--accent-light, rgba(88,166,255,.08)); border-radius:4px }
.upd-mirror-rank { color:var(--text3); font-weight:600; width:20px; text-align:center; flex-shrink:0 }
.upd-mirror-name { flex:1; color:var(--text2); overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
.upd-cur-mirror { font-size:11px; color:var(--accent); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-width:0 }
.upd-mirror-latency { flex-shrink:0; font-weight:600; font-size:11px }
.upd-mirror-latency.ok { color:#3fb950 }
.upd-mirror-latency.fail { color:#f85149 }
.upd-mirror-testing { flex-shrink:0; font-size:11px; color:var(--text3); animation:pulse 1s infinite }
@keyframes pulse { 0%,to { opacity:1 } 50% { opacity:.4 } }
.upd-upload-body { display:flex; flex-direction:column; gap:8px }
.upd-file-input { font-size:12px; color:var(--text2) }
.upd-upload-msg { font-size:12px }
.upd-upload-msg.err { color:#f85149 }
.btn { background:var(--bg3); border:1px solid var(--border); border-radius:6px; padding:6px 14px; cursor:pointer; color:var(--text); font-size:13px; transition:all .15s; white-space:nowrap }
.btn:hover:not(:disabled) { border-color:var(--accent); color:var(--accent) }
.btn:disabled { opacity:.4; cursor:default }
.btn-primary { background:var(--accent); color:#fff; border-color:var(--accent) }
.btn-primary:hover:not(:disabled) { opacity:.85; color:#fff }
.btn-sm { padding:4px 12px; font-size:12px }
.btn-xs { padding:2px 8px; font-size:11px }
@media(max-width:979px) { .upd-cols { flex-direction:column } .upd-log-wrap { min-height:320px } .upd-col-right { width:100% } }
@media(max-width:767px) { .upd-stats { grid-template-columns:repeat(2,1fr) } .upd-card-header { flex-wrap:wrap; gap:8px } .upd-card-actions { flex-wrap:wrap } }
</style>
