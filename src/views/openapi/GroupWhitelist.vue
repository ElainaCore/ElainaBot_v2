<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import PanelDialog from './PanelDialog.vue'
import AppIcon from './AppIcon.vue'
const props = defineProps({ appid: String, groups: Array, request: Function })
const emit = defineEmits(['saved','close','toast'])
const draft = ref(props.groups.map(g => ({...g})))
const suggestions = ref([]), loading = ref(true), busy = ref(false), error = ref(''), input = ref('')
const selected = id => draft.value.some(g => g.id === id)
const query = (name, params) => props.request('/cgi-bin/v2/bot_scope_manager/' + name + '/query', { bot_appid:Number(props.appid), ...params })
let closed = false
onBeforeUnmount(() => { closed = true })
async function load() {
  loading.value = true
  error.value = ''
  const seen = new Set(), groups = new Map()
  let paging_cookie = ''
  try {
    do {
      seen.add(paging_cookie)
      const data = await query('bot_group_list',{ page_size:20,paging_cookie })
      if (closed) return
      for (const g of data.groups || []) {
        const id = String(g.group_id || g.group_code || '')
        if (id && g.in_group) groups.set(id,{ id, name:g.group_name || '群 ' + id })
      }
      paging_cookie = data.has_more && data.next_paging_cookie
    } while (paging_cookie && !seen.has(paging_cookie))
    suggestions.value = [...groups.values()]
  } catch (e) { error.value = e.message }
  finally { loading.value = false }
}
onMounted(load)
async function add(id,name) {
  if (busy.value) return
  if (!/^\d{5,10}$/.test(id)) { error.value = '请输入正确的QQ群号'; return }
  if (selected(id)) { error.value = '该群已在白名单中'; return }
  if (draft.value.length >= 20) { error.value = '白名单群最多添加 20 个'; return }
  error.value = ''
  input.value = ''
  draft.value.push({id, name:name || '群 ' + id})
  if (!name) {
    try {
      const data = await query('bot_group_info',{group_codes:[Number(id)]})
      const match = data.groups?.find(g => String(g.group_id)===id)
      const row = draft.value.find(g => g.id===id)
      if (row && match?.group_name) row.name = match.group_name
    } catch { /* 群名称仅用于展示，保留用户输入的群号。 */ }
  }
}
async function save() {
  if (busy.value) return
  const add_group_ids = draft.value.filter(g=>!props.groups.some(p=>p.id===g.id)).map(g=>g.id)
  const remove_group_ids = props.groups.filter(g=>!selected(g.id)).map(g=>g.id)
  if (!add_group_ids.length && !remove_group_ids.length) return emit('close')
  busy.value = true
  try {
    await props.request('/cgi-bin/v2/bot_scope_manager/dev_capability/modify',{
      bot_appid:props.appid, set_dev_filter:{set_group_admin_config:1},
      group_admin_action:{admin_scope:1,add_group_ids,remove_group_ids},
    })
    emit('toast','白名单群已保存')
    emit('close')
    emit('saved')
  } catch(e) { error.value=e.message }
  finally { busy.value=false }
}
</script>
<template>
  <PanelDialog title="管理白名单群" :width="800" :busy="busy" :error="error" @close="emit('close')">
    <div class="whitelist-head">
      <b>白名单群 <span>{{ draft.length }} / 20 个</span></b>
      <form @submit.prevent="add(input)">
        <input v-model.trim="input" inputmode="numeric" maxlength="10" aria-label="群号" placeholder="输入群号" :disabled="busy || draft.length>=20" />
        <button class="btn primary" :disabled="busy || !input || draft.length>=20">添加</button>
      </form>
    </div>
    <div v-if="!draft.length" class="no-groups">尚未添加白名单群</div>
    <div v-else class="groups">
      <div v-for="(g,i) in draft" :key="g.id" class="group">
        <div><b>{{ g.name }}</b><p>群号：{{ g.id }}</p></div>
        <button :disabled="busy" :aria-label="'移除 '+g.name" @click="draft.splice(i,1);error=''"><AppIcon name="close" /></button>
      </div>
    </div>
    <p>白名单群聊使用独立的管理能力配置，可用于新功能测试</p>
    <h4>我和机器人都在的群</h4>
    <div v-if="!suggestions.length" class="no-groups">{{ loading?'正在加载群聊…':'暂无推荐群聊' }}</div>
    <div v-else class="groups">
      <div v-for="g in suggestions" :key="g.id" class="group">
        <div><b>{{ g.name }}</b><p>群号：{{ g.id }}</p></div>
        <button :disabled="busy || selected(g.id) || draft.length>=20" @click="add(g.id,g.name)">{{ selected(g.id)?'已添加':'添加' }}</button>
      </div>
    </div>
    <template #footer><button class="btn" :disabled="busy" @click="emit('close')">取消</button><button class="btn primary" :disabled="busy" @click="save">{{ busy?'保存中…':'保存' }}</button></template>
  </PanelDialog>
</template>
<style scoped>
.whitelist-head,.group { display:flex; align-items:center; gap:10px; justify-content:space-between; }
.whitelist-head { flex-wrap:wrap; margin-bottom:34px; }
.whitelist-head span,p,.no-groups { font-weight:400; color:var(--ink-3); font-size:12px; }
form { display:flex; width:min(100%,230px); }
form input { flex:1; min-width:0; border:1px solid var(--line); padding:0 12px; border-radius:8px 0 0 8px; background:var(--bg-elev); color:var(--ink); }
form .btn { border-radius:0 8px 8px 0; height:30px; padding:0 12px; box-shadow:none; }
h4 { border-top:1px solid var(--line); padding-top:18px; margin:18px 0 10px; }
p { margin:8px 0 0; }
.no-groups { border:1px dashed var(--line); border-radius:10px; padding:28px 0; text-align:center; }
.groups { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr)); gap:8px; max-height:200px; overflow:auto; }
.group { padding:10px; border-radius:10px; border:1px solid var(--line); overflow-wrap:anywhere; }
.group button { color:var(--accent); flex:none; }
.group button:disabled { color:var(--ink-4); }
.group p { margin-top:2px; }
</style>
