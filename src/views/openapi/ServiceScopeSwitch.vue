<script setup>
import { computed, ref } from 'vue'
import PanelDialog from './PanelDialog.vue'

const props = defineProps({ kind:String, enabled:Boolean, certified:Boolean, needsPrivacy:Boolean, change:Function, addHelper:Function })
const emit = defineEmits(['privacy','toast'])
const messages = {
  friend: {
    label:'允许被其他 QQ 用户添加使用', title:'允许被其他 QQ 用户添加为好友',
    on:'开启后，所有 QQ 用户都可将该机器人添加为好友，并通过私聊与其交互。请确认机器人具备相应的内容审核与回复能力。',
    off:'关闭后，仅机器人管理员可添加使用，其他 QQ 用户将无法添加该机器人为好友，已添加的好友不会被移除。是否继续？',
  },
  group: {
    label:'允许机器人被添加到任意群聊使用', title:'允许被邀请到群聊',
    on:'开启后，所有 QQ 群的群主或管理员均可邀请机器人入群。请确认机器人已做好群聊场景下的合规与稳定性准备。',
    off:'关闭后，仅机器人管理员可邀请加入自己管理（群主）的群，其他群将无法邀请该机器人入群，已加入的群不会被自动移除。是否继续？',
  },
  channel: {
    label:'允许机器人被添加到任意频道使用', title:'允许被添加到频道',
    on:'开启后，频道管理员可将机器人添加到任意频道。请确认机器人已具备频道场景下的指令、消息处理能力。',
    off:'关闭后，仅机器人管理员可将其加入自己管理的频道。其他频道将无法添加该机器人，已加入的频道不会被自动移除。是否继续？',
  },
}
const copy = computed(()=>messages[props.kind])
const visible = ref(false), agree = ref(false), helper = ref(false), busy = ref(false), error = ref('')
function open() {
  if (!props.enabled && props.needsPrivacy) return emit('privacy')
  helper.value = agree.value = false
  error.value = ''
  visible.value = true
}
async function confirm() {
  if (busy.value || !props.enabled && !agree.value) return
  const requestHelper = !props.enabled && props.kind==='group' && helper.value
  busy.value = true
  try {
    await props.change(props.kind)
    visible.value = false
    if (requestHelper) {
      try { await props.addHelper() }
      catch (e) { emit('toast',e.message || '小助手添加失败') }
    }
  } catch (e) { error.value = e.message || '操作失败' }
  finally { busy.value = false }
}
</script>
<template>
  <button class="switch" :class="{on:enabled,'is-disabled':!certified}" role="switch" :aria-checked="enabled"
    :aria-label="copy.label" :disabled="!certified || busy" @click="open"/>
  <PanelDialog v-if="visible" compact :busy="busy" :error="error" :title="enabled ? '关闭'+copy.label : copy.title" @close="visible=false">
    <p class="qq-copy">{{ enabled ? copy.off : copy.on }}</p>
    <template v-if="!enabled">
      <label><input v-model="agree" class="qq-check" type="checkbox" :disabled="busy"/>我已阅读并同意 <a href="https://rule.tencent.com/rule/202603270003?_wwv=65536" target="_blank" rel="noopener noreferrer" @click.stop>《机器人安全使用须知》</a></label>
      <label v-if="kind==='group'"><input v-model="helper" class="qq-check" type="checkbox" :disabled="busy"/>添加 QQ机器人开放平台小助手 <span>（可选）</span></label>
    </template>
    <template #footer>
      <button class="btn" :disabled="busy" @click="visible=false">取消</button>
      <button class="btn" :class="enabled ? 'danger':'primary'" :disabled="busy || !enabled && !agree" @click="confirm">{{ enabled ? '确认关闭' : '确认开启' }}</button>
    </template>
  </PanelDialog>
</template>
<style scoped>
label { display:flex; flex-wrap:wrap; align-items:center; margin-top:12px; line-height:20px; cursor:pointer; }
label input.qq-check { margin-right:8px; }
label span { color:var(--ink-4); }
a { color:var(--accent); text-decoration:none; }
</style>
