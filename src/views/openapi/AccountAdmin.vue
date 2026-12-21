<script setup>
import { computed, ref, nextTick } from 'vue'
import AppIcon from './AppIcon.vue'
import PanelDialog from './PanelDialog.vue'
import MemberAvatar from './MemberAvatar.vue'
import RoleChoices from './RoleChoices.vue'

const props = defineProps({
  appid:String, admin:Object, members:Array, state:Object, canEdit:Boolean, account:Object, request:Function, reload:Function,
})
const emit = defineEmits(['toast'])
const visible = ref(false), invite = ref(false), busy = ref(false), error = ref('')
const target = ref(null), removing = ref(false), roleIds = ref([]), qq = ref(''), note = ref(''), input = ref(null)
const locked = computed(() => busy.value || !!target.value)
const canInvite = computed(() => /^\d{5,11}$/.test(qq.value) && roleIds.value.length && !busy.value)
const header = { sub_platform_id:1904619620, appid:Number(props.appid) }
function api(path, uin, roles, remark) {
  const body = { header, id:{uin} }
  if (roles) body.roles = roles
  if (remark) body.remark = remark
  return props.request('/bopen/v2/' + path, body)
}
function open() {
  visible.value = true
  invite.value = false
  error.value = qq.value = note.value = ''
  roleIds.value = [5002]
  props.reload()
}
async function tab(value) {
  if (locked.value) return
  error.value = ''
  invite.value = value
  if (value) { await nextTick(); input.value?.focus() }
}
function edit(member, remove=false) {
  error.value = ''
  target.value = member
  removing.value = remove
  if (member) roleIds.value = [...member.roleIds]
  else roleIds.value = [5002]
}
async function submit() {
  if (busy.value || (!removing.value && !roleIds.value.length)) return
  const member = target.value
  if (!member && !canInvite.value) return
  busy.value = true
  error.value = ''
  try {
    if (!member) {
      if (qq.value===props.admin.adminUin) throw new Error('该用户已经是管理员！')
      if (props.members.some(m=>m.uin===qq.value)) throw new Error('该用户已经是该机器人的协作者！')
      await api('member/add',qq.value,roleIds.value,note.value)
      emit('toast','已发起邀请')
      qq.value = note.value = ''
      invite.value = false
    } else if (removing.value) {
      await api('member/del',member.uin)
      emit('toast',props.canEdit ? '已移除协作者' : '已退出协作')
    } else {
      const add = roleIds.value.filter(id=>!member.roleIds.includes(id))
      const remove = member.roleIds.filter(id=>!roleIds.value.includes(id))
      if (add.length) await api('role/add',member.uin,add)
      if (remove.length) await api('role/delete',member.uin,remove)
      emit('toast','协作者权限已更新')
    }
    edit(null)
    await props.reload()
  } catch (e) {
    error.value = e.message || '操作失败，请稍后重试'
    if (member && !removing.value) {
      await props.reload()
      target.value = props.members.find(m=>m.uin===member.uin) || member
    }
  } finally { busy.value = false }
}
</script>

<template>
  <div class="sec-group account-admin">
    <div class="sec-group-title">管理员信息</div>
    <div class="row static">
      <div class="row-main"><div class="row-label">管理员</div><div class="row-sub">该机器人的管理员 QQ 账号，拥有该机器人全部管理权限</div></div>
      <div class="admin-value"><div class="admin-value-name">{{ admin.adminNickName || 'QQ 管理员' }}</div><div class="admin-value-qq">QQ号：{{ admin.adminUin || '—' }}</div></div>
    </div>
    <button class="row collaborators" aria-haspopup="dialog" @click="open">
      <span class="row-main"><span class="row-label">协助者成员</span><span class="row-sub">添加或移除可协助管理该机器人的成员</span></span>
      <span v-if="members.length" class="member-avatars">
        <MemberAvatar v-for="member in members.slice(0,5)" :key="member.uin" :id="member.uin" :src="member.avatar" :name="member.name" :size="24"/>
      </span>
      <AppIcon name="chevron" class="row-chev"/>
    </button>
  </div>
  <PanelDialog v-if="visible" compact title="协作者管理" :width="640" :busy="locked" :error="target ? '' : error" @close="visible=false">
    <div v-if="canEdit" class="member-tabs" role="tablist" aria-label="协作者管理">
      <button role="tab" :aria-selected="!invite" :disabled="locked" @click="tab(false)">成员名单</button>
      <button role="tab" :aria-selected="invite" :disabled="locked" @click="tab(true)">添加协作者</button>
    </div>
    <div v-if="!invite" role="tabpanel" :aria-label="'当前协作者 '+members.length">
      <h4>当前协作者 <span>{{ members.length }}</span></h4>
      <div v-if="state.loading" class="empty">正在加载…</div>
      <div v-else-if="state.error" class="empty">{{ state.error }} <button class="qq-small" @click="reload">重试</button></div>
      <div v-else-if="!members.length" class="empty">暂无协作者</div>
      <div v-else aria-label="当前协作者名单">
        <div v-for="member in members" :key="member.uin" class="member">
          <MemberAvatar :id="member.uin" :src="member.avatar" :name="member.name"/>
          <div class="details">
            <div><b>{{ member.name }}</b><i v-for="role in member.roles" :key="role" class="qq-tag">{{ role==='dev' ? '开发' : '运营' }}</i></div>
            <small>QQ 号：{{ member.uin }}</small>
          </div>
          <div v-if="canEdit || String(account.uin)===member.uin" class="member-actions">
            <button v-if="canEdit" class="qq-small" :disabled="locked" @click="edit(member)">修改权限</button>
            <button class="qq-small remove" :disabled="locked" @click="edit(member,true)">{{ canEdit ? '移除' : '退出' }}</button>
          </div>
        </div>
      </div>
    </div>
    <form v-else role="tabpanel" aria-label="添加协作者" @submit.prevent="submit">
      <div class="fields">
        <label>协作者 QQ 号<input ref="input" v-model.trim="qq" class="qq-field" aria-label="协作者 QQ 号" inputmode="numeric" maxlength="11" :disabled="busy" placeholder="请输入对方 QQ 号" /><small>对方接受邀请后正式加入。</small></label>
        <label><span>备注名 <small>（选填）</small></span><input v-model.trim="note" class="qq-field" maxlength="20" :disabled="busy" placeholder="请输入备注名"/></label>
      </div>
      <div class="roles">权限<RoleChoices v-model="roleIds" aria-label="权限" :disabled="busy"/></div>
    </form>
    <template #footer>
      <button v-if="invite" class="btn primary" :disabled="!canInvite" @click="submit">{{ busy ? '发送中…' : '发起邀请' }}</button>
    </template>
  </PanelDialog>
  <PanelDialog v-if="target" compact :title="removing ? canEdit ? '移除协作者' : '退出协作' : '修改权限'" :busy="busy" :error="error" @close="edit(null)">
    <p v-if="removing" class="qq-copy">{{ canEdit ? '确定移除协作者「'+target.name+'」（'+target.uin+'）？' : '确定退出该机器人的协作管理？' }}</p>
    <RoleChoices v-else v-model="roleIds" aria-label="协作者权限，可多选" :disabled="busy"/>
    <template #footer>
      <button class="btn" :disabled="busy" @click="edit(null)">取消</button>
      <button class="btn" :class="removing?'danger':'primary'" :disabled="busy || !removing && !roleIds.length" @click="submit">{{ removing ? '确认' : '保存' }}</button>
    </template>
  </PanelDialog>
</template>

<style scoped>
.account-admin .admin-value { display:flex; flex-direction:column; gap:4px; max-width:44%; text-align:right; overflow-wrap:anywhere; }
.account-admin .admin-value-name { color:var(--ink); font-size:14px; line-height:1.4; font-weight:600; }
.account-admin .admin-value-qq { font-size:12px; line-height:1.45; color:var(--ink-4); }
.account-admin .collaborators { width:100%; text-align:left; background:none; border:0; }
.member-avatars,.member-tabs,.member,.member-actions,.details>div,h4 { display:flex; align-items:center; }
.member-avatars > span + span { margin-left:-8px; box-shadow:0 0 0 2px var(--bg-elev); }
.member-tabs { gap:4px; background:var(--qq-control); padding:2px; border-radius:8px; width:fit-content; margin-bottom:12px; }
.member-tabs button { border-radius:8px; padding:0 12px; height:22px; color:var(--ink-4); font-size:13px; line-height:20px; }
.member-tabs button[aria-selected=true] { color:var(--ink); background:var(--bg-elev); box-shadow:0 1px 3px #0001; }
h4,.roles,label { font:500 13px/20px var(--font-sans); }
h4 { gap:8px; margin:0 0 16px; }
h4 span,small { font-weight:400; font-size:12px; color:var(--ink-3); }
.member { gap:12px; padding-bottom:16px; }
.member + .member { padding-top:16px; border-top:1px solid var(--op-border); }
.details { flex:1; min-width:0; }
.details>div,.member-actions { gap:8px; flex-wrap:wrap; }
.details b { font-size:14px; font-weight:600; line-height:20px; overflow-wrap:anywhere; }
.details small { display:block; margin-top:4px; line-height:18px; }
.member-actions button.remove { color:#ff3b30; background:#ff3b3014; }
.fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
label,.roles { display:flex; flex-direction:column; gap:8px; }
label small { line-height:18px; }
.roles { margin-top:20px; }
.empty { color:var(--ink-4); text-align:center; padding:20px; }
@media(max-width:520px) {
  .fields { grid-template-columns:1fr; }
  .member { flex-wrap:wrap; }
  .member-actions { width:100%; justify-content:flex-end; }
  .member-avatars > span:nth-child(n+4) { display:none; }
}
</style>
