<script setup>
import { ref, shallowRef, computed, watch, onMounted, onUnmounted, nextTick } from 'vue'
import { useAppStore } from '../stores/app'
import { on, off } from '../utils/ws'
import axios from '../utils/axios'
import { responsePayload } from '../utils/api'
import { userAvatarUrl } from '../utils/avatars'
import MessageAvatar from '../components/messages/MessageAvatar.vue'

const app = useAppStore()
const MAX = 500
const TABS = [
  { key: 'message', label: '消息' }, { key: 'lifecycle', label: '事件' },
  { key: 'framework', label: '框架' }, { key: 'console', label: '控制台' }, { key: 'error', label: '错误' },
  { key: 'login', label: '登录日志' },
]
const tab = ref('message')
const autoScroll = ref(true)
// 日志条目写入后只读，以整个批次更新，避免为每行及其上下文创建响应式代理。
const messages = shallowRef([]), framework = shallowRef([]), errors = shallowRef([])
const lifecycle = shallowRef([]), logins = shallowRef([]), consoles = shallowRef([])
const logContainer = ref(null)
const expandedRaw = ref({})
const expandedErr = ref({})
const expandedMsg = ref({})

function escapeHtml(s) {
  return s ? s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\n/g, '<span class="t-nl">↵</span>') : ''
}
function fmtMsgContent(s) {
  if (!s) return ''
  const ki = s.indexOf('\n[keyboard] ')
  if (ki === -1) return escapeHtml(s)
  const body = s.slice(ki + 12)
  let short = body
  if (body.startsWith('{')) {
    try { const kb = JSON.parse(body); const rows = kb?.content?.rows || []; short = rows.flatMap(r => (r.buttons||[]).map(b => b?.render_data?.label || '?')).join(' | ') } catch {}
  }
  return escapeHtml(s.slice(0, ki)) + '<span class="t-nl">↵</span>[keyboard] ' + escapeHtml(short)
}
function toggleMsg(i) { expandedMsg.value[i] = !expandedMsg.value[i] }
function toggleErr(i, type) { expandedErr.value[i] = expandedErr.value[i] === type ? null : type }
function fmtJson(s) { if (!s) return ''; try { return JSON.stringify(JSON.parse(s), null, 2) } catch { return s } }
function fmtCtx(v) { if (!v) return '无'; if (typeof v === 'string') try { return JSON.stringify(JSON.parse(v), null, 2) } catch { return v } return JSON.stringify(v, null, 2) }
function errorLabel({ module_type: type, module_name: name }) {
  if (type === '框架' && name === 'QQ 接口') name = '开放平台接口'
  return [type, name].filter(Boolean).join(':')
}
function formatErrorPreview(value) {
  // traceback 也可能是普通异常堆栈，只在列表中预览 JSON 响应。
  if (typeof value === 'string') {
    if (!/^\s*[\[{]/.test(value)) return ''
    try {
      value = JSON.parse(value, (key, item, context) => {
        // 保留超过安全整数范围的原始 ID。
        if (Number.isInteger(item) && !Number.isSafeInteger(item) && context?.source) {
          return JSON.rawJSON ? JSON.rawJSON(context.source) : context.source
        }
        return item
      })
    } catch {
      return ''
    }
  }
  const { message, err_code } = value
  if (message !== undefined || err_code !== undefined) {
    const preview = typeof message === 'string' && message.length > 512 ? message.slice(0, 512) + '…' : message
    return JSON.stringify({ message: preview, err_code })
  }
  const text = JSON.stringify(value, (key, item) => key === 'code' || key === 'trace_id' ? undefined : item)
  return text.length > 512 ? text.slice(0, 512) + '…' : text
}
const LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']
const activeLevels = ref(new Set(LEVELS))
function toggleLevel(lv) {
  const s = new Set(activeLevels.value)
  if (s.has(lv)) s.delete(lv); else s.add(lv)
  activeLevels.value = s
}
function consoleLevel(e) {
  if (e.level && LEVELS.includes(e.level)) return e.level
  const c = e.content || ''
  if (e.stream === 'stderr' || /\bERROR\b|Traceback|\bError\b/.test(c)) return 'ERROR'
  if (/\bCRITICAL\b/.test(c)) return 'CRITICAL'
  if (/\bWARNING\b|\bWARN\b/.test(c)) return 'WARNING'
  if (/\bDEBUG\b/.test(c)) return 'DEBUG'
  return 'INFO'
}
const CONSOLE_CLASS = { DEBUG: 'c-dim', WARNING: 'c-warn', ERROR: 'c-err', CRITICAL: 'c-crit' }
function consoleClass(e) { return CONSOLE_CLASS[consoleLevel(e)] || '' }

const LC_LABELS = {
  group_add:'机器人入群', group_del:'机器人退群', group_member_add:'用户入群', group_member_del:'用户退群',
  group_join_request:'入群申请', friend_add:'加好友', friend_del:'删好友',
  group_msg_reject:'群消息接收关闭', group_msg_receive:'群消息接收开启',
  group_bot_proactive_msg_change:'主动消息开关变更', group_bot_recv_scope_change:'消息接收范围变更',
  group_member_role_change:'群成员角色变更', group_bot_permission_change:'管理员权限变更',
  subscribe_status:'订阅开启', subscribe_close:'订阅关闭',
  MESSAGE_REACTION_ADD:'表态', MESSAGE_REACTION_REMOVE:'取消表态', GUILD_UPDATE:'频道更新'
}
function lcTag(e) {
  let t = e.event_type || e.type || ''
  // 订阅事件根据 result[].op 区分开启(1)/关闭(2)
  if (t === 'subscribe_status') {
    try {
      const res = JSON.parse(e.raw_message || e.content || '{}')?.d?.result || []
      if (res.length && res.every(r => r?.op === 2)) t = 'subscribe_close'
    } catch {}
  }
  return { cls: 't-lc-' + t, label: LC_LABELS[t] || t }
}

const filteredConsoles = computed(() => consoles.value.filter(e => activeLevels.value.has(consoleLevel(e))))
const filteredMessages = computed(() => app.currentBotId ? messages.value.filter(m => m.appid === app.currentBotId) : messages.value)
const filteredLifecycle = computed(() => app.currentBotId ? lifecycle.value.filter(m => m.appid === app.currentBotId) : lifecycle.value)
const currentLogs = computed(() =>
  tab.value === 'message' ? filteredMessages.value
  : tab.value === 'framework' ? framework.value
  : tab.value === 'console' ? filteredConsoles.value
  : tab.value === 'lifecycle' ? filteredLifecycle.value
  : tab.value === 'login' ? logins.value
  : errors.value
)

let seq = 0
function withId(e) {
  e._id = ++seq
  if (e.traceback) e._responsePreview = formatErrorPreview(e.traceback)
  return e
}
function trim(list) { return (Array.isArray(list) ? list.slice(-MAX) : []).map(withId) }
const logTargets = { message: messages, lifecycle, framework, console: consoles, error: errors }

let pendingLogs = []
let flushTimer = null
function flushLogs() {
  flushTimer = null
  const batches = new Map()
  for (const { type, entry } of pendingLogs) {
    const target = logTargets[type]
    if (!batches.has(target)) batches.set(target, [])
    batches.get(target).push(withId(entry))
  }
  pendingLogs = []
  for (const [target, batch] of batches) {
    replaceLogs(target, target.value.concat(batch))
  }
}
function replaceLogs(target, rows) {
  for (let i = 0; i < rows.length - MAX; i++) {
    const id = rows[i]._id
    delete expandedMsg.value[id]
    delete expandedRaw.value[id]
    delete expandedErr.value[id]
  }
  target.value = rows.length > MAX ? rows.slice(-MAX) : rows
}
function pushLog(type, entry) {
  if (!logTargets[type]) return
  pendingLogs.push({ type, entry })
  if (pendingLogs.length > MAX * 2) pendingLogs.splice(0, pendingLogs.length - MAX * 2)
  if (!flushTimer) flushTimer = setTimeout(flushLogs, 50)
}
function onNewLog(data) { if (!data) return; const t = data.log_type === 'event' ? 'lifecycle' : data.log_type || 'message'; const e = { ...data }; delete e.log_type; pushLog(t, e) }
function clearAll() { messages.value = []; framework.value = []; errors.value = []; lifecycle.value = []; logins.value = []; consoles.value = []; expandedRaw.value = {}; expandedErr.value = {}; expandedMsg.value = {} }

function setInitial(target, rows, startId) {
  if (!rows) return
  const live = target.value.filter(e => e._id > startId)
  replaceLogs(target, [...trim(rows), ...live])
}
async function fetchRecent(type) {
  const startId = seq
  try {
    const data = responsePayload(await axios.get(`/api/logs/recent?type=${type}`))
    setInitial(logTargets[type], data[type], startId)
  } catch {}
}
function fetchLogs() { Promise.allSettled([...Object.keys(logTargets).map(fetchRecent), fetchLoginLogs()]) }
async function fetchLoginLogs() {
  try {
    const data = responsePayload(await axios.get('/api/logs/login'))
    if (Array.isArray(data)) logins.value = data.slice(-MAX).map(r => withId({ ...r, timestamp: r.last_access ? r.last_access.replace('T', ' ').slice(0, 19) : '' }))
  } catch {}
}

watch(() => [currentLogs.value.length, currentLogs.value[currentLogs.value.length - 1]?._id], async () => {
  if (autoScroll.value) { await nextTick(); const el = logContainer.value; if (el) el.scrollTop = el.scrollHeight }
})

onMounted(() => { fetchLogs(); on('new_log', onNewLog) })
onUnmounted(() => { off('new_log', onNewLog); if (flushTimer) { clearTimeout(flushTimer); flushTimer = null }; pendingLogs = [] })
</script>

<template>
  <div class="log-page">
    <div class="log-toolbar">
      <div class="log-tabs ui-pills">
        <button v-for="t in TABS" :key="t.key" :class="['ui-pill', { active: tab === t.key }]" @click="tab = t.key">{{ t.label }}</button>
      </div>
      <div v-if="tab === 'console'" class="level-filter">
        <button v-for="lv in LEVELS" :key="lv" :class="['level-pill', 'lp-' + lv.toLowerCase(), { off: !activeLevels.has(lv) }]" @click="toggleLevel(lv)">{{ lv }}</button>
      </div>
      <div class="log-actions">
        <label class="auto-label"><input type="checkbox" v-model="autoScroll" /> 自动滚动 </label>
        <button class="tool-btn" @click="clearAll">清空</button>
      </div>
    </div>
    <div :class="['terminal', { 'terminal-console': tab === 'console' }]" ref="logContainer">
      <div v-if="!currentLogs.length" class="term-empty">等待日志...</div>
      <div v-for="e in currentLogs" :key="e._id" class="term-line">
        <!-- message -->
        <template v-if="tab === 'message'">
          <span class="t-time">{{ e.timestamp }}</span>
          <span class="t-bot">[{{ e.bot_name || '?' }}({{ e.appid || '?' }})]</span>
          <span v-if="e.direction === 'send'" class="t-dir t-dir-send">发送</span>
          <span v-else-if="e.direction === 'receive'" class="t-dir t-dir-recv">接收</span>
          <span v-if="e.user_id" class="t-uid">
            <MessageAvatar v-if="e.nudge" class="t-event-avatar" :size="18"
              :src="userAvatarUrl(e.appid, e.raw_user_id || e.user_id)" :name="e.nudge.from_name || String(e.user_id)" />U:{{ e.user_id }}
          </span>
          <span v-if="e.group_id" class="t-gid">G:{{ e.group_id }}</span>
          <template v-if="e.nudge">
            <span class="t-dir t-dir-recv">{{ e.nudge.action }}</span>
            <span class="t-content">{{ e.nudge.from_name || e.user_id }} → {{ e.nudge.to_name || (e.nudge.is_you ? '当前机器人' : '群成员') }}{{ e.nudge.is_you && e.nudge.to_name ? '（我）' : '' }}</span>
          </template>
          <span v-else class="t-content" v-html="fmtMsgContent(e.content)" />
          <span v-if="e.raw_message" :class="['t-expand-btn', { active: expandedMsg[e._id] }]" @click="toggleMsg(e._id)">原始事件</span>
          <div v-if="expandedMsg[e._id] && e.raw_message" class="t-detail"><pre class="t-traceback">{{ fmtJson(e.raw_message) }}</pre></div>
        </template>
        <!-- framework -->
        <template v-else-if="tab === 'framework'">
          <span class="t-time">{{ e.timestamp }}</span>
          <span :class="['t-level', (e.level || 'INFO').toLowerCase()]">{{ e.level || 'INFO' }}</span>
          <span v-if="e.source" class="t-source">[{{ e.source }}]</span>
          <span class="t-content">{{ e.content || e.message || '' }}</span>
        </template>
        <!-- lifecycle -->
        <template v-else-if="tab === 'lifecycle'">
          <span class="t-time">{{ e.timestamp }}</span>
          <span v-if="e.bot_name" class="t-bot">[{{ e.bot_name }}({{ e.appid || '?' }})]</span>
          <span :class="['t-lc-type', lcTag(e).cls]">{{ lcTag(e).label }}</span>
          <span v-if="e.user_id" class="t-uid">
            <MessageAvatar class="t-event-avatar" :size="18"
              :src="userAvatarUrl(e.appid, e.user_id)" :name="e.username || String(e.user_id)" />U:{{ e.user_id }}
          </span>
          <span v-if="e.group_id" class="t-gid">G:{{ e.group_id }}</span>
          <span v-if="e.raw_message || e.content" :class="['t-expand-btn', { active: expandedRaw[e._id] }]" @click="expandedRaw[e._id] = !expandedRaw[e._id]">原始响应</span>
          <div v-if="expandedRaw[e._id] && (e.raw_message || e.content)" class="t-detail"><pre class="t-traceback">{{ fmtJson(e.raw_message || e.content) }}</pre></div>
        </template>
        <!-- console -->
        <template v-else-if="tab === 'console'">
          <span :class="['c-content', consoleClass(e)]">{{ e.content }}</span>
        </template>
        <!-- login -->
        <template v-else-if="tab === 'login'">
          <span class="t-time">{{ e.timestamp }}</span>
          <span class="t-login-ip">{{ e.ip }}</span>
          <span :class="['t-login-status', e.is_banned ? 'banned' : 'ok']">{{ e.is_banned ? '已封禁' : '正常' }}</span>
          <span v-if="e.fail_count" class="t-login-fail">失败 {{ e.fail_count }} 次</span>
          <span v-if="e.first_access" class="t-login-first">首次: {{ e.first_access.replace('T',' ').slice(0,19) }}</span>
        </template>
        <!-- error -->
        <template v-else>
          <div class="t-error-line">
            <span class="t-time">{{ e.timestamp }}</span>
            <span class="t-level error">ERROR</span>
            <span v-if="e.appid && e.appid !== '0000'" class="t-appid">({{ e.appid }})</span>
            <span v-if="e.module_type || e.module_name" class="t-source">[{{ errorLabel(e) }}]</span>
            <div class="t-err-actions">
              <span :class="['t-expand-btn', { active: expandedErr[e._id] === 'raw' }]" @click="toggleErr(e._id, 'raw')">原始消息</span>
              <span :class="['t-expand-btn', { active: expandedErr[e._id] === 'payload' }]" @click="toggleErr(e._id, 'payload')">发送内容</span>
              <span :class="['t-expand-btn', { active: expandedErr[e._id] === 'resp' }]" @click="toggleErr(e._id, 'resp')">响应对象</span>
            </div>
            <span v-if="e._responsePreview" class="t-response-preview">{{ e._responsePreview }}</span>
          </div>
          <div v-if="expandedErr[e._id]" class="t-detail">
            <pre v-if="expandedErr[e._id] === 'raw'" class="t-traceback">{{ e.content || '无' }}</pre>
            <pre v-else-if="expandedErr[e._id] === 'payload'" class="t-traceback">{{ fmtCtx(e.context) }}</pre>
            <pre v-else-if="expandedErr[e._id] === 'resp'" class="t-traceback">{{ e.traceback || '无' }}</pre>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.log-page {
  display:flex;
  flex-direction:column;
  height:calc(100vh - 100px)
}
.log-toolbar {
  display:flex;
  align-items:center;
  justify-content:space-between;
  margin-bottom:8px;
  flex-wrap:wrap;
  gap:8px
}
.log-actions {
  display:flex;
  align-items:center;
  gap:10px
}
.auto-label {
  color:var(--text2);
  font-size:12px;
  cursor:pointer;
  display:flex;
  align-items:center;
  gap:4px
}
.auto-label input {
  accent-color:var(--accent)
}
.tool-btn {
  padding:4px 10px;
  border:1px solid var(--border);
  border-radius:4px;
  background:transparent;
  color:var(--text2);
  cursor:pointer;
  font-size:12px
}
.tool-btn:hover {
  color:var(--text);
  border-color:var(--text3)
}
.terminal {
  flex:1;
  min-height:0;
  overflow-y:auto;
  background:var(--bg2);
  border:1px solid var(--border);
  border-radius:var(--radius);
  box-shadow:var(--shadow-sm);
  font-family:Cascadia Code,Fira Code,Consolas,Monaco,monospace;
  font-size:13px;
  line-height:1.7;
  padding:10px 4px
}
.term-empty {
  color:var(--text3);
  text-align:center;
  padding:40px 0
}
.term-line {
  padding:1px 12px;
  white-space:pre-wrap;
  word-break:break-all
}
.term-line:hover {
  background:#5865f20f
}
.t-time {
  color:var(--text3);
  margin-right:6px
}
.t-bot {
  color:var(--info);
  margin-right:4px
}
.t-appid {
  color:var(--text3);
  margin-right:6px;
  font-size:12px
}
.t-uid {
  color:var(--success);
  margin-right:6px
}
.t-event-avatar {
  vertical-align:middle;
  margin-right:4px;
  font-size:10px
}
.t-gid {
  color:var(--warning);
  margin-right:6px
}
.t-content {
  color:var(--text)
}
.t-nl {
  color:var(--text3);
  font-size:10px;
  margin:0 1px;
  opacity:.6
}
.t-dir {
  font-size:10px;
  padding:0 4px;
  border-radius:3px;
  margin-right:4px;
  font-weight:600;
  line-height:16px;
  display:inline-block
}
.t-dir-send {
  color:#2e7d32;
  background:#e8f5e9
}
.t-dir-recv {
  color:#1565c0;
  background:#e3f2fd
}
.t-level {
  padding:0 4px;
  border-radius:3px;
  margin-right:6px;
  font-size:11px;
  font-weight:600
}
.t-level.info {
  color:var(--info)
}
.t-level.debug {
  color:var(--text3)
}
.t-level.warning {
  color:var(--warning)
}
.t-level.error {
  color:var(--danger)
}
.t-level.critical {
  color:#fff;
  background:var(--danger)
}
.t-source {
  color:var(--text2);
  margin-right:6px
}
.t-err {
  color:var(--danger)
}
.t-expand-btn {
  color:var(--accent);
  font-size:11px;
  margin-left:8px;
  cursor:pointer;
  border:1px solid var(--accent);
  border-radius:3px;
  padding:0 4px;
  -webkit-user-select:none;
  -moz-user-select:none;
  user-select:none;
  white-space:nowrap
}
.t-expand-btn:hover,.t-expand-btn.active {
  background:var(--accent);
  color:#fff
}
.t-detail {
  margin:4px 0 2px 20px;
  padding:0;
  border-radius:6px;
  overflow:hidden
}
.t-ctx {
  margin-bottom:6px
}
.t-ctx-item {
  display:flex;
  gap:6px;
  font-size:12px;
  line-height:1.6
}
.t-ctx-key {
  color:var(--warning);
  font-weight:600;
  flex-shrink:0
}
.t-ctx-val {
  color:var(--text);
  word-break:break-all
}
.t-traceback {
  margin:0;
  padding:10px 12px;
  font-size:12px;
  line-height:1.6;
  background:#1e1e1e;
  border-radius:6px;
  color:#d4d4d4;
  font-family:Cascadia Code,Fira Code,Consolas,monospace;
  white-space:pre-wrap;
  word-break:break-all;
  max-height:300px;
  overflow-y:auto
}
.t-error-line {
  display:flex;
  align-items:center;
  white-space:nowrap;
  min-width:max-content
}
.t-response-preview {
  margin-left:10px;
  font-size:12px;
  color:var(--text)
}
.t-err-actions {
  display:inline-flex;
  gap:4px;
  margin-left:6px
}
.t-lc-type {
  font-size:11px;
  padding:0 5px;
  border-radius:3px;
  margin-right:6px;
  font-weight:600;
  display:inline-block
}
.t-lc-group_add {
  color:#1b5e20;
  background:#e8f5e9
}
.t-lc-group_del {
  color:#b71c1c;
  background:#ffebee
}
.t-lc-group_member_add {
  color:#00695c;
  background:#e0f2f1
}
.t-lc-group_join_request {
  color:#827717;
  background:#f9fbe7
}
.t-lc-group_member_del {
  color:#880e4f;
  background:#fce4ec
}
.t-lc-friend_add {
  color:#1565c0;
  background:#e3f2fd
}
.t-lc-friend_del {
  color:#e65100;
  background:#fff3e0
}
.t-lc-group_msg_reject {
  color:#bf360c;
  background:#fbe9e7
}
.t-lc-group_bot_proactive_msg_change,
.t-lc-group_bot_recv_scope_change,
.t-lc-group_member_role_change,
.t-lc-group_bot_permission_change,
.t-lc-group_msg_receive {
  color:#6a1b9a;
  background:#f3e5f5
}
.t-lc-subscribe_status {
  color:#f57f17;
  background:#fffde7
}
.t-lc-subscribe_close {
  color:#4e342e;
  background:#efebe9
}
.t-lc-MESSAGE_REACTION_ADD {
  color:#283593;
  background:#e8eaf6
}
.t-lc-MESSAGE_REACTION_REMOVE {
  color:#455a64;
  background:#eceff1
}
.t-lc-GUILD_UPDATE {
  color:#00838f;
  background:#e0f7fa
}
.t-login-ip {
  color:var(--accent);
  font-weight:600;
  margin-right:8px
}
.t-login-status {
  font-size:11px;
  padding:0 5px;
  border-radius:3px;
  font-weight:600;
  margin-right:6px
}
.t-login-status.ok {
  color:#2e7d32;
  background:#e8f5e9
}
.t-login-status.banned {
  color:#c62828;
  background:#ffebee
}
.t-login-fail {
  color:var(--warning);
  font-size:12px;
  margin-right:6px
}
.t-login-first {
  color:var(--text2);
  font-size:11px
}
.terminal-console {
  background:#0c0c0c;
  border-color:#2a2a2a
}
.terminal-console .term-line:hover {
  background:#ffffff0d
}
.c-content {
  color:#d4d4d4
}
.c-content.c-err {
  color:#f48771
}
.c-content.c-warn {
  color:#dcdcaa
}
.c-content.c-dim {
  color:#808080
}
.c-content.c-crit {
  color:#c586c0
}
.level-filter {
  display:flex;
  gap:6px;
  flex-wrap:wrap
}
.level-pill {
  border:none;
  border-radius:12px;
  padding:3px 12px;
  font-size:11px;
  font-weight:700;
  cursor:pointer;
  color:#fff;
  transition:opacity .15s
}
.level-pill.lp-debug {
  background:#8a8a8a
}
.level-pill.lp-info {
  background:#64b5f6
}
.level-pill.lp-warning {
  background:#f0b400
}
.level-pill.lp-error {
  background:#ef5350
}
.level-pill.lp-critical {
  background:#9c27b0
}
.level-pill.off {
  opacity:.3
}
@media(max-width:767px) {
  .terminal {
  font-size:11px;
  -webkit-overflow-scrolling:touch
}
.log-toolbar {
  flex-direction:column;
  align-items:stretch;
  gap:8px
}
.log-toolbar > * {
  width:100%
}
.log-tabs {
  flex-wrap:nowrap;
  overflow-x:auto;
  -webkit-overflow-scrolling:touch;
  scrollbar-width:none
}
.log-tabs::-webkit-scrollbar {
  display:none
}
.log-tabs .ui-pill {
  flex-shrink:0;
  white-space:nowrap
}
}
</style>
