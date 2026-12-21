<script setup>
import { computed, ref, onMounted } from 'vue'
import AppIcon from './AppIcon.vue'
import PanelDialog from './PanelDialog.vue'

const props = defineProps({ appid: String, request: Function, avatarVisible: Boolean })
const emit = defineEmits(['toast','avatar'])
const types = [
  [14,'QQ机器人','QUNPRO_ROBOT'], [4,'QQ小程序','MQQ_APP'], [3,'QQ小游戏','MQQ_GAME'],
  [1,'移动应用','MOBILE'], [0,'网站应用','WEB'],
]
const details = ref(false), editing = ref(false), loading = ref(true), failed = ref('')
const state = ref({}), dialog = ref(''), error = ref(''), busy = ref(false)
const candidate = ref(null), admin = ref(''), type = ref(''), target = ref('')
const bound = computed(() => Number(state.value.app_info?.appid) ? state.value.app_info : null)
const exhausted = computed(() => state.value.remaining_modify_count === 0)
const info = candidate
const needsAdmin = computed(() => type.value !== 14)
const noAttempts = computed(() => needsAdmin.value && state.value.remaining_verify_count === 0)
const titles = { avatar:'私聊显示机器人头像', example:'私聊显示机器人头像示意', replace:'更换互联应用APPID', remove:'删除互联应用确认', bind:'确认绑定应用' }
const appid = Number(props.appid)
function appType(app) {
  return types.find(([id,,key]) => id === Number(app.app_type) || app.app_type === 'UNION_APP_TYPE_' + key)?.[1] || '—'
}
function account(app) {
  const value = String(app.admin_uin || '')
  return !Number(value) ? '—' : dialog.value === 'bind' ? '*'.repeat(Math.max(3,value.length-2)) + value.slice(-2) : value
}
async function load() {
  loading.value = true
  failed.value = ''
  try {
    const result = await props.request('/cgi-bin/v2/info/query', { bot_appid: appid, filter: { union_app: 1 } })
    state.value = result.union_app || {}
    editing.value = !bound.value
  } catch (e) { failed.value = e.message || '读取绑定信息失败' }
  finally { loading.value = false }
}
onMounted(load)
function open(name) { dialog.value = name; error.value = ''; admin.value = '' }
function change() {
  open('')
  target.value = ''
  type.value = ''
  editing.value = true
}
async function search() {
  if (busy.value || exhausted.value) return
  if (type.value === '') { error.value = '请选择互联应用类型'; return }
  if (!/^[1-9]\d{0,11}$/.test(target.value)) { error.value = '请输入有效的数字 APPID'; return }
  busy.value = true
  error.value = ''
  try {
    const res = await props.request('/cgi-bin/v2/info/union_app/query', {
      bot_appid: appid, union_appid: Number(target.value), app_type: type.value,
    })
    const app = res.app_info
    if (String(app?.appid) !== target.value || appType({app_type: app.app_type ?? type.value}) !== appType({app_type:type.value}))
      throw new Error('未找到可绑定应用，请核对应用类型、APPID及应用审核状态')
    candidate.value = { ...app, app_type: type.value }
    open('bind')
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
async function confirm() {
  if (busy.value) return
  const action = dialog.value
  if (action === 'replace') return change()
  if (action === 'bind' && needsAdmin.value && (!/^[1-9]\d{4,10}$/.test(admin.value) || noAttempts.value)) {
    error.value = '请输入完整、有效的互联应用管理员账号'
    return
  }
  busy.value = true
  error.value = ''
  try {
    if (action === 'avatar') {
      const next = !props.avatarVisible
      await props.request('/cgi-bin/v2/info/modify', { bot_appid: appid, filter: { display_robot_avatar: 1 }, display_avatar: next })
      emit('avatar', next)
      open('')
      return
    }
    const removing = action === 'remove'
    const payload = { bot_appid: appid }
    if (!removing) {
      payload.union_appid = Number(candidate.value.appid)
      payload.app_type = type.value
      if (needsAdmin.value) payload.admin_uin = Number(admin.value)
    }
    await props.request('/cgi-bin/v2/info/union_app/' + (removing ? 'unbind' : 'modify'), payload)
    open('')
    await load()
    if (!failed.value && (removing ? !bound.value : Number(bound.value?.appid) === payload.union_appid))
      emit('toast', removing ? '已删除配置' : '绑定成功')
    else emit('toast', '操作结果未确认，请重新加载查看')
  } catch (e) {
    error.value = e.message
    if (action === 'bind' && needsAdmin.value) {
      await load()
      editing.value = true
      admin.value = ''
    }
  } finally { busy.value = false }
}
</script>

<template>
  <template v-if="!details">
    <slot />
    <div class="sec-group">
      <div class="sec-group-title">账号互通</div>
      <button class="row union-entry" @click="details=true">
        <span class="row-main"><span class="row-label">关联第三方App的用户</span><span class="row-sub">绑定后，机器人接口事件会透传关联应用的用户OpenID（union_openid）</span></span>
        <span v-if="loading || failed || !bound" class="row-value">{{ loading ? '读取中…' : failed ? '读取失败' : '未绑定' }}</span>
        <span v-else class="bound-value"><small>{{ appType(bound) }}</small><img v-if="bound.icon_url" :src="bound.icon_url" alt="" /><span>{{ bound.app_name || bound.appid }}</span></span>
        <AppIcon name="chevron" :size="16" class="row-chev"/>
      </button>
    </div>
    <div class="sec-group">
      <div class="sec-group-title">对话设置</div>
      <div class="row static">
        <div class="row-main">
          <div class="row-label">私聊显示机器人头像 <button class="help-link" aria-label="查看私聊显示头像示意" @click="open('example')"><AppIcon name="info" :size="15"/></button></div>
          <div class="row-sub">开启后，此机器人跟所有好友私聊均显示头像，消息气泡变窄。</div>
        </div>
        <button class="switch" role="switch" aria-label="私聊显示机器人头像" :class="{on:avatarVisible}" :aria-checked="avatarVisible" :disabled="busy" @click="open('avatar')"/>
      </div>
    </div>
  </template>
  <div v-else class="union-page">
    <nav class="breadcrumb-bar"><button class="breadcrumb-parent" aria-label="返回高级设置" :disabled="busy" @click="details=false; editing=!bound; error=''"><AppIcon name="back" :size="14" />高级设置</button><span class="breadcrumb-sep">/</span><span>关联第三方App的用户</span></nav>
    <section class="sec-group union-box">
      <h3>机器人union_openid配置</h3>
      <p>机器人 union_openid 只能绑定一个互联应用APPID。</p>
      <p v-if="loading">正在读取绑定信息…</p>
      <p v-else-if="failed" role="alert">{{ failed }} <button class="btn small" @click="load">重新加载</button></p>
      <template v-else>
        <div v-if="bound && !editing" class="bound-table">
          <strong><img v-if="bound.icon_url" :src="bound.icon_url" alt=""/>{{ bound.app_name || bound.appid }}</strong>
          <dl><div><dt>应用类型</dt><dd>{{ appType(bound) }}</dd></div><div><dt>应用APPID</dt><dd>{{ bound.appid }}</dd></div><div><dt>互联应用管理员账号</dt><dd>{{ account(bound) }}</dd></div><div><dt>认证主体</dt><dd>{{ bound.subject_name || '—' }}</dd></div></dl>
        </div>
        <form v-else class="union-form" @submit.prevent="search">
          <label>互联应用类型<select v-model="type" :disabled="busy || exhausted"><option disabled value="">请选择互联应用类型</option><option v-for="[id,name] in types" :key="id" :value="id">{{ name }}</option></select></label>
          <label>互联应用APPID<input v-model.trim="target" :disabled="busy || exhausted" maxlength="12" inputmode="numeric" placeholder="请输入互联应用AppID（如：1905272121）" /></label>
          <p>可前往「QQ开放平台–QQ互联–应用管理」查看已审核通过的互联应用 AppID</p>
          <p v-if="error && !dialog" role="alert">{{ error }}</p>
        </form>
        <div class="union-actions">
          <span v-if="!editing" class="badge">已绑定</span>
          <small v-if="state.remaining_modify_count!=null">本月还可修改 {{ state.remaining_modify_count }} 次</small>
          <template v-if="!editing">
            <button class="btn small remove" :disabled="exhausted" @click="open('remove')">删除配置</button>
            <button class="btn small primary" :disabled="exhausted" @click="open('replace')">重新绑定</button>
          </template>
          <template v-else>
            <button v-if="bound" class="btn small" :disabled="busy" @click="editing=false;error=''">取消修改</button>
            <button class="btn small primary" :disabled="busy || exhausted || type==='' || !target" @click="search">{{ busy ? '验证中…' : '提交' }}</button>
          </template>
        </div>
        <p v-if="exhausted">本月修改次数已用完，请下月再试。</p>
      </template>
    </section>
  </div>
  <PanelDialog v-if="dialog" :title="titles[dialog]" :width="dialog==='bind' ? 760 : 480" :busy="busy" :error="error" @close="open('')">
    <img v-if="dialog==='example'" class="avatar-example" src="https://qq-ai.cdn-go.cn/web/neon/-/a9adc6e2/q.qq.com_qqbot_dashboard/assets/avatar-display-preview.png" alt="私聊头像开启前后对比" />
    <template v-else-if="dialog==='avatar'">所有人与机器人的私聊均受影响，确定操作？</template>
    <template v-else-if="dialog==='replace'">更换互联应用APPID，将直接影响现网业务id数据，操作无法撤回，请确认后继续。</template>
    <template v-else-if="dialog==='remove'">删除绑定互联应用APPID，将直接影响现网业务id数据，操作无法撤回，请仔细确认后继续。</template>
    <div v-else-if="dialog==='bind'" class="union-form">
      <strong>{{ info.app_name }} · {{ appType(info) }} · {{ info.appid }}</strong>
      <p>认证主体　{{ info.subject_name || '—' }}</p>
      <template v-if="needsAdmin">
        <label>互联应用管理员账号　{{ account(info) }}<input v-model.trim="admin" placeholder="请输入完整的管理员账号" maxlength="11" inputmode="numeric" :disabled="noAttempts || busy" /></label>
        <p>{{ noAttempts ? '管理员账号验证次数已用完，请在24小时后再尝试验证' : '管理员账号还可验证 ' + (state.remaining_verify_count ?? 5) + ' 次' }}</p>
      </template>
    </div>
    <template #footer>
      <template v-if="dialog!=='example'">
      <button class="btn" :disabled="busy" @click="open('')">取消</button>
      <button class="btn" :class="dialog==='remove'?'danger':'primary'" :disabled="busy || dialog==='bind' && noAttempts" @click="confirm">{{ busy ? '处理中…' : dialog==='replace' ? '确认更换' : dialog==='remove' ? '确认删除' : '确定' }}</button>
      </template>
    </template>
  </PanelDialog>
</template>

<style scoped>
.union-entry { width:100%; text-align:left; }
.bound-value,.union-actions,.bound-table strong { display:flex; align-items:center; gap:10px; }
.bound-value { max-width:43%; flex-wrap:wrap; justify-content:flex-end; }
.bound-value span { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.bound-value img { width:24px; height:24px; border-radius:6px; }
.bound-value small,.union-actions small,.union-box p,.union-form p,dt,.help-link { color:var(--ink-3); font-size:12px; }
.help-link { vertical-align:middle; }
.union-page { min-width:0; }
.union-box { padding:22px!important; font-size:13px; }
.union-box h3 { font-size:16px; margin:0; }
.union-box p,.union-form p { margin:6px 0 0; line-height:1.5; }
.union-box [role=alert] { color:var(--danger); }
.bound-table { margin:28px 0 20px; overflow:auto; }
.bound-table img { width:40px; height:40px; border-radius:10px; }
dl { margin:18px 0; display:grid; grid-template-columns:1.15fr 1fr 1.4fr 1fr; min-width:620px; }
dd { margin:8px 0 0; overflow-wrap:anywhere; }
.union-actions { flex-wrap:wrap; justify-content:flex-end; margin-top:22px; }
.badge { border-radius:9px; padding:5px 10px; font-size:11px; background:#21976414; color:#219764; }
.union-actions small { margin-right:auto; }
.union-actions .remove { color:var(--danger); background:#ff3b3010; border-color:transparent; }
.union-form label { display:grid; gap:6px; margin-top:18px; }
.union-form input,.union-form select { border:1px solid var(--line); padding:9px 12px; border-radius:9px; width:100%; background:var(--bg-elev); color:var(--ink); }
.avatar-example { width:100%; }
</style>
