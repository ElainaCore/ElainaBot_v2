<script setup>
import { ref } from 'vue'
import AppIcon from './AppIcon.vue'
import PanelDialog from './PanelDialog.vue'

const props = defineProps({ bot:Object, request:Function })
const emit = defineEmits(['closed','toast'])
const quick = ref(false), visible = ref(false), value = ref(''), busy = ref(false), error = ref('')
const appid = props.bot.appid
async function check() {
  if (busy.value) return
  busy.value = true
  try {
    // 只查询当前账号适用的注销方式。用户核对 AppID 后才可提交。
    const result = await props.request('/cgi-bin/v2/info/delete', { bot_appid:Number(appid), op:3 })
    if (appid !== props.bot.appid) return
    quick.value = result.is_quick_delete === true
    error.value = value.value = ''
    visible.value = true
  } catch (e) { emit('toast',e.message || '无法查询注销状态') }
  finally { busy.value = false }
}
async function confirm() {
  if (!visible.value || busy.value || !appid || value.value!==appid || props.bot.appid!==appid) return
  busy.value = true
  try {
    const payload = { bot_appid:Number(appid), op:1 }
    if (quick.value) payload.is_quick_delete = true
    await props.request('/cgi-bin/v2/info/delete', payload)
    visible.value = false
    emit('closed',quick.value)
  } catch (e) { error.value = e.message || '操作失败，请稍后重试' }
  finally { busy.value = false }
}
</script>
<template>
  <section class="closure">
    <div>
      <h3>注销机器人</h3>
      <p>注销删除后将无法恢复，请谨慎操作！</p>
    </div>
    <button class="start" :disabled="busy" @click="check"><AppIcon name="trash"/>去注销</button>
  </section>
  <PanelDialog v-if="visible" compact title="注销机器人" :busy="busy" :error="error" @close="visible=false">
    <div class="identity">
      <img v-if="bot.avatar" :src="bot.avatar" alt=""/>
      <div><b>{{ bot.name }}</b><p>AppID {{ appid }}</p></div>
    </div>
    <p class="qq-copy">{{ quick ? '当前机器人仅你在使用，确认删除后，将立即永久删除该账号，无法找回，请谨慎操作。' : '确认注销后，进入 7 天静默期，7 天后将永久删除该账号，无法找回。' }}</p>
    <input v-model.trim="value" class="qq-field" inputmode="numeric" autocomplete="off" :disabled="busy" :placeholder="'输入上方 AppID 以确认'+(quick?'删除':'注销')" :aria-label="'输入机器人 AppID 以确认'+(quick?'删除':'注销')" @input="error=''" @blur="error=value && value!==appid ? 'AppID 不一致，请重新输入' : ''"/>
    <template #footer>
      <button class="btn" :disabled="busy" @click="visible=false">取消</button>
      <button class="btn danger" :disabled="busy || !appid || value!==appid" @click="confirm">{{ quick?'确认删除':'确认注销' }}</button>
    </template>
  </PanelDialog>
</template>
<style scoped>
.closure { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:18px; padding:20px 22px; border:1px solid var(--op-border); border-radius:24px; background:var(--bg-elev); }
.closure h3 { font-size:15px; font-weight:700; line-height:1.45; margin:0; }
.closure p,.identity p { margin:5px 0 0; font-size:12px; line-height:1.55; color:var(--ink-4); }
.closure button.start { display:inline-flex; align-items:center; justify-content:center; gap:6px; border:1px solid transparent; padding:4px 12px; line-height:20px; font-size:13px; font-weight:500; background:#ff3b3014; color:#ff3b30; border-radius:8px; }
.closure button.start:hover { background:#ff3b3024; }
.identity { display:flex; align-items:center; gap:12px; margin-bottom:16px; }
.identity img { width:40px; height:40px; border-radius:50%; }
.identity b { font-size:14px; }
input.qq-field { margin-top:16px; }
</style>
