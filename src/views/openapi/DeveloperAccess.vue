<script setup>
import { computed, ref } from 'vue'
import AppIcon from './AppIcon.vue'
import MemberAvatar from './MemberAvatar.vue'
import PanelDialog from './PanelDialog.vue'
import RosterBlock from './RosterBlock.vue'

const props = defineProps({
  appid: String, dev: Object, account: Object, admin: Object, members: Array, request: Function,
  reloadMembers: Function, memberState: Object, decodeName: Function,
})
const emit = defineEmits(['toast','update'])
const bot_appid = Number(props.appid)
const dialog = ref(''), value = ref(''), error = ref(''), busy = ref(false)
const selected = ref([]), removing = ref(null), helperQr = ref(false)
const fields = {
  ip: { title:'添加 IP 白名单', placeholder:'请输入 IPv4', help:'仅支持单个 IPv4；不支持 CIDR 网段。', confirm:'添加' },
  tester: { title:'添加用户', placeholder:'请输入 QQ 号' },
  group: { title:'添加群聊', placeholder:'请输入群号', help:'支持添加当前账号为群主或管理员的群聊；QQ机器人开放平台小助手需已入群，并开启主动消息权限。' },
  user: { title:'选择协作者', confirm:'确认添加' },
  helper: { title:'确认添加开放平台小助手为好友', confirm:'确认' },
}
const field = computed(() => fields[dialog.value] || {})
const self = String(props.account.uin || '').replace(/^o0*/, '')
const candidates = computed(() => {
  const adminId = props.admin.adminUin || (Number(props.account.userType) === 1 ? self : '')
  const people = new Map()
  if (adminId) people.set(adminId, {
    uin:adminId, name:props.admin.adminNickName || (adminId===self && props.account.userName) || '管理员',
    avatar:adminId===self ? props.account.userAvatar : '', roles:[],
  })
  for (const member of props.members) if (!people.has(member.uin)) people.set(member.uin, member)
  return [...people.values()].map(person => ({
    ...person, added:props.dev.sensitiveUsers.some(u => u.id===person.uin),
  }))
})
const full = computed(() => selected.value.length + props.dev.sensitiveUsers.length >= 20)
const valid = computed(() => {
  if (busy.value) return false
  if (removing.value || dialog.value==='helper') return true
  if (dialog.value==='user') return selected.value.length > 0 && !props.memberState.loading
  return !!value.value
})
function open(type, item=null) {
  if (busy.value) return
  helperQr.value = false
  error.value = ''
  value.value = ''
  selected.value = []
  removing.value = item
  dialog.value = type
  if (type==='user' && !item) props.reloadMembers()
}
function update(key, items) { emit('update', { [key]:items }) }
function validateId(type, id) {
  if (type==='ip') {
    if (!/^(?:\d{1,3}\.){3}\d{1,3}$/.test(id) || id.split('.').some(v=>Number(v)>255)) throw new Error('请输入有效 IPv4 地址')
    if (props.dev.ips.includes(id)) throw new Error('该 IP 已存在')
    if (props.dev.ips.length >= 50) throw new Error('最多添加 50 个 IP 地址')
    return
  }
  if (type==='tester' && !/^[1-9]\d{4,10}$/.test(id)) throw new Error('QQ 号需为 5~11 位数字')
  if (type==='group' && !/^[1-9]\d{5,10}$/.test(id)) throw new Error('群号格式有误，请输入 6~11 位数字的群号')
  const rows = type==='tester' ? props.dev.testers : props.dev.sensitiveGroups
  if (rows.some(item => item.id===id)) throw new Error(type==='tester' ? '该用户已添加' : '该群已添加')
  if (rows.length >= 20) throw new Error('已达到添加上限')
}
async function submit() {
  if (!valid.value) return
  const type = dialog.value
  const id = removing.value?.id || value.value
  const action = removing.value ? 2 : 1
  const post = (path,body) => props.request('/cgi-bin/v2/bot_dev_setting/' + path, { bot_appid, action, ...body })
  busy.value = true
  error.value = ''
  try {
    if (action===1 && field.value.placeholder) validateId(type,id)
    if (type==='helper') {
      await props.request('/cgi-bin/v2/bot_dev_setting/helper/add', {})
      update('helperFriend',true)
    } else if (type==='ip') {
      await post('ip_whitelist/modify',{ip_addresses:[id]})
      update('ips',action===1 ? [...props.dev.ips,id] : props.dev.ips.filter(ip=>ip!==id))
    } else if (type==='tester') {
      await props.request('/cgi-bin/v2/bot_scope_manager/white_list/modify',{
        bot_appid, whitelist_filter:{ set_friend_whitelist:action }, friend_whitelist:{ white_ids:[Number(id)] },
      })
      update('testers',action===1 ? [...props.dev.testers,{id,name:'QQ 用户'}] : props.dev.testers.filter(t=>t.id!==id))
      if (action===1) {
        try {
          const result = await props.request('/cgi-bin/v2/bot_scope_manager/scope_cfg/query',{bot_appid,query_filter:{white_list:1}})
          if (Array.isArray(result.friend_infos)) update('testers',result.friend_infos.map(t=>({id:String(t.uin), name:props.decodeName(t.nick_name), avatar:t.avatar_url})))
        } catch { emit('toast','已添加用户，暂时无法更新昵称') }
      }
    } else if (type==='group') {
      const result = await post('sensitive_alert/group/modify',{group_codes:[Number(id)]})
      const info = result.groups?.find(g=>String(g.group_code)===id)
      const added = { id, name:info?.group_name || '群聊', avatar:info?.avatar_url }
      update('sensitiveGroups',action===1 ? [...props.dev.sensitiveGroups,added] : props.dev.sensitiveGroups.filter(g=>g.id!==id))
    } else {
      const ids = action===1 ? selected.value : [id]
      await post('sensitive_alert/user/modify',{uins:ids.map(Number)})
      const added = candidates.value.filter(p=>ids.includes(p.uin)).map(p=>({id:p.uin,name:p.name,avatar:p.avatar}))
      update('sensitiveUsers',action===1 ? [...props.dev.sensitiveUsers,...added] : props.dev.sensitiveUsers.filter(u=>u.id!==id))
    }
    dialog.value = ''
    emit('toast',type==='helper' ? '已成功发起添加好友申请，请等待小助手通过' : action===1 ? '添加成功' : '已移除')
  } catch(e) { error.value = e.message || '操作失败，请稍后重试' }
  finally { busy.value = false }
}
</script>

<template>
  <div class="sec-group ip-settings">
    <header>
      <div class="sec-group-title">服务器 IP 白名单</div>
      <button v-if="dev.ips.length" class="qq-small" :disabled="busy || dev.ips.length>=50" @click="open('ip')"><AppIcon name="plus"/>添加 IP</button>
    </header>
    <p>未设置时允许所有来源 IP 调用；设置后仅允许白名单 IP，最多 50 个。</p>
    <div v-if="dev.ips.length" class="ip-cards">
      <div v-for="ip in dev.ips" :key="ip"><b>{{ ip }}</b><button class="qq-remove" aria-label="删除该 IP" :disabled="busy" @click="open('ip',{id:ip})"><AppIcon name="trash"/></button></div>
    </div>
    <div v-else class="ip-empty"><button class="qq-empty" :disabled="busy" @click="open('ip')"><AppIcon name="plus"/>添加 IP</button></div>
  </div>
  <div class="sec-group roster">
    <div class="sec-group-title">开发体验号码设置</div>
    <p>用于内部开发与内邀体验的场景。配置后，不受服务范围的设置影响，测试体验机器人在不同场景的对话能力。</p>
    <RosterBlock title="可添加机器人为好友的开发体验用户" :items="dev.testers" :busy="busy" @add="open('tester')" @remove="open('tester',$event)" />
  </div>
  <div class="sec-group roster" @keydown.esc="helperQr=false">
    <div class="sec-group-title">敏感权限告警设置</div>
    <p class="helper-description">
      <span>该告警用于提醒敏感接口的异常调用。请先</span>
      <button class="helper-add" :disabled="busy" @click="dev.helperFriend ? emit('toast','已添加官方助手，无需重复添加') : open('helper')">添加QQ机器人开放平台小助手</button>
      <span class="helper-anchor" @focusout="helperQr=false">
        <button aria-label="查看小助手二维码" :aria-expanded="helperQr" @click="helperQr=!helperQr"><AppIcon name="qr"/></button>
        <span class="helper-picture" :class="{show:helperQr}"><img src="https://qq-ai.cdn-go.cn/web/neon/-/a9adc6e2/q.qq.com_qqbot_dashboard/assets/qq-platform-assistant-qr.png" alt="QQ机器人开放平台小助手二维码" /></span>
      </span>
      <span>以接收通知消息。如已添加，不用重复操作。</span>
    </p>
    <RosterBlock title="允许接收告警的用户" :items="dev.sensitiveUsers" :busy="busy" @add="open('user')" @remove="open('user',$event)" />
    <RosterBlock title="允许接收告警的群聊" group :items="dev.sensitiveGroups" :busy="busy" @add="open('group')" @remove="open('group',$event)" />
  </div>
  <PanelDialog v-if="dialog" compact :editor="!removing && !!field.placeholder" :width="!removing && dialog==='user' ? 520 : 440"
    :title="removing ? (dialog==='ip' ? '删除 IP 白名单' : dialog==='group' ? '移除群聊' : '移除用户') : field.title"
    :busy="busy" :error="error" @close="dialog=''">
    <p v-if="removing" class="qq-copy">确定移除{{ removing.name ? '「'+removing.name+'」' : '' }}{{ removing.id }}？</p>
    <p v-else-if="dialog==='helper'" class="qq-copy">添加成功后，您将可以通过小助手接收敏感权限告警通知。</p>
    <template v-else-if="dialog==='user'">
      <p class="qq-copy">从协作者成员中选择需要接收敏感权限告警通知的成员。</p>
      <div class="picker">
        <div v-if="memberState.loading">正在读取…</div>
        <div v-else-if="memberState.error" role="alert">{{ memberState.error }} <button class="qq-small" @click="reloadMembers">重试</button></div>
        <div v-else-if="!candidates.length">暂无可添加的协作者</div>
        <label v-for="member in candidates" v-else :key="member.uin" :class="{added:member.added}">
          <input v-model="selected" class="qq-check" type="checkbox" :value="member.uin" :aria-label="'选择'+member.name+'，QQ号 '+member.uin" :disabled="busy || member.added || full && !selected.includes(member.uin)" />
          <MemberAvatar :id="member.uin" :name="member.name" :src="member.avatar" :size="40"/>
          <span class="picker-copy">
            <span><b>{{ member.name }}</b><i v-for="role in member.roles" :key="role" class="qq-tag">{{ role==='dev' ? '开发' : '运营' }}</i></span>
            <small>QQ号：{{ member.uin }}</small>
          </span>
          <i v-if="member.added || member.uin===self" class="qq-tag muted">{{ member.added ? '已添加' : '自己' }}</i>
        </label>
      </div>
    </template>
    <form v-else @submit.prevent="submit">
      <input v-model.trim="value" class="qq-field" autofocus :disabled="busy" :inputmode="dialog==='ip'?'decimal':'numeric'" :maxlength="dialog==='ip'?64:11" :placeholder="field.placeholder" :aria-label="field.placeholder" @input="error=''" />
      <p v-if="field.help" class="field-help">{{ field.help }}</p>
    </form>
    <template #footer>
      <button class="btn" :disabled="busy" @click="dialog=''">取消</button>
      <button class="btn" :class="removing?'danger':'primary'" :disabled="!valid" @click="submit">{{ busy ? '处理中…' : removing ? '确认移除' : field.confirm || '保存' }}</button>
    </template>
  </PanelDialog>
</template>

<style scoped>
.roster { container:roster / inline-size; }
.qqdash .roster.sec-group { padding:24px; }
.qqdash .roster .sec-group-title,.qqdash .ip-settings .sec-group-title { padding:0; margin:0; }
.roster p,.ip-settings p { margin:4px 0 0; color:var(--ink-4); font-size:12px; line-height:18px; }
.ip-settings header { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:12px 16px 0; }
.ip-settings p { padding:0 16px; margin-bottom:12px; }
.ip-cards { display:grid; grid-template-columns:repeat(auto-fill,minmax(min(100%,190px),1fr)); padding:0 8px 8px; gap:12px; }
.ip-cards > div { display:flex; align-items:center; gap:12px; padding:12px 14px; border:1px solid var(--op-border); border-radius:12px; }
.ip-cards b { flex:1; font:600 14px/1.45 var(--font-mono); overflow-wrap:anywhere; }
.ip-empty { padding:0 16px 16px; }
.helper-description { display:flex; flex-wrap:wrap; align-items:center; column-gap:4px; }
.helper-description .helper-add,.helper-anchor button { display:inline-flex; align-items:center; justify-content:center; height:26px; font-size:13px; font-weight:500; padding:2px 8px; line-height:20px; border:1px solid transparent; border-radius:8px; color:var(--accent); }
.helper-add:hover { background:var(--accent-soft); }
.helper-anchor { position:relative; display:inline-flex; margin-left:3px; }
.helper-anchor button { width:26px; padding:0; color:var(--ink-3); }
.helper-picture { position:absolute; top:calc(100% + 6px); right:-20px; width:178px; height:178px; padding:8px; background:white; border-radius:16px; border:1px solid var(--op-border); box-shadow:0 8px 28px #0002; visibility:hidden; opacity:0; z-index:4; transition:opacity .15s; }
.helper-picture img { display:block; width:100%; height:100%; border-radius:12px; }
.helper-anchor:hover .helper-picture,.helper-picture.show { visibility:visible; opacity:1; }
.picker { display:flex; flex-direction:column; gap:12px; margin-top:16px; }
.picker label { display:flex; align-items:center; gap:12px; padding:16px; border:1px solid var(--op-border); border-radius:8px; cursor:pointer; }
.picker label:hover { background:var(--op-hover); }
.picker label.added { opacity:.55; cursor:default; }
.picker-copy { display:flex; flex:1; min-width:0; flex-direction:column; gap:4px; }
.picker-copy > span { display:flex; gap:6px; align-items:center; flex-wrap:wrap; line-height:20px; }
.picker-copy b { font-size:14px; font-weight:600; overflow-wrap:anywhere; }
.picker-copy small { color:var(--ink-3); font-size:12px; line-height:1.45; overflow-wrap:anywhere; }
.field-help { margin:8px 0 0; font-size:12px; line-height:18px; color:var(--ink-3); }
@container roster (max-width:430px) { .helper-picture { top:auto; bottom:calc(100% + 4px); } }
@media(max-width:520px) { .qqdash .roster.sec-group { padding:18px; } .picker label { padding:10px; gap:8px; } }
</style>
