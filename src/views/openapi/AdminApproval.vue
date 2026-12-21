<script setup>
import { ref, onBeforeUnmount } from 'vue'
import PanelDialog from './PanelDialog.vue'
import QrCodeImage from './QrCodeImage.vue'

const props = defineProps({ account: Object, bot: Object, admin: String, request: Function })
const url = ref(''), message = ref(''), error = ref(''), visible = ref(false)
let timer, pending, generation = 0
function stop() { clearTimeout(timer); generation++; url.value = '' }
function finish(value) {
  stop()
  visible.value = false
  const operation = pending
  pending = null
  if (value) operation?.resolve(value)
  else operation?.reject(new Error('已取消管理员授权'))
}
onBeforeUnmount(() => finish())
async function refresh() {
  stop()
  const current = generation
  const { account, bot } = props
  const { scene } = pending
  error.value = ''
  message.value = '正在生成二维码…'
  try {
    const response = await props.request('/bopen/v2/gen_qr_auth', {
      key: { scene_id: scene, action_id: 0, created_at: Math.floor(Date.now() / 1000) },
      session: {
        developer_id: account.developerId, developer_name: account.subjectName,
        developer_type: String(account.subjectType), mail: account.subjectEmail,
        admin_uin: props.admin, admin_name: account.userName, nick_name: account.userName,
        bot_appid: bot.appid, bot_name: bot.name, bot_avatar: bot.avatar, bot_uin: bot.uin,
        ...(scene === 12 ? { title: '修改 QQ 机器人绑定的互联应用', message: '修改后，将影响现网关联用户ID数据，请谨慎操作。' } : {}),
      },
    })
    if (generation !== current) return
    const code = response.qr_code || response.qrCode
    if (!code) throw new Error('生成二维码失败')
    url.value = 'https://q.qq.com/h5/confirm.html?code=' + encodeURIComponent(code) + '&_wv=16777216'
    message.value = '等待管理员扫码授权'
    for (let i = 0; i < 30; i++) {
      await new Promise(resolve => { timer = setTimeout(resolve, 2000) })
      if (generation !== current) return
      const result = await props.request('/bopen/v2/get_qr_status_auth', { qr_code: code })
      if (generation !== current) return
      const status = Number(result.qr_status ?? result.qrStatus)
      if (status === 3) {
        finish({ bot_appid: Number(bot.appid), qrcode: new URLSearchParams({ qr_code: code, ticket: result.ticket || '' }).toString() })
        return
      }
      if (status === 2) message.value = '管理员已扫码，请在手机 QQ 上确认'
      if (status >= 4) throw new Error(status === 4 ? '管理员已拒绝授权' : '二维码已失效')
    }
    throw new Error('二维码已过期')
  } catch (e) {
    if (generation === current) { error.value = e.message; url.value = ''; message.value = '' }
  }
}
function verify(scene) {
  if (pending) return Promise.reject(new Error('请先完成当前授权'))
  visible.value = true
  return new Promise((resolve,reject) => { pending = { scene, resolve, reject }; refresh() })
}
defineExpose({ verify })
</script>
<template>
  <PanelDialog v-if="visible" title="管理员扫码授权" :error="error" :width="380" @close="finish()">
    <div class="admin-qr"><QrCodeImage v-if="url" :target="url" :size="188" /><span>{{ message }}</span></div>
    <template #footer>
      <button class="btn" @click="finish()">取消</button>
      <button class="btn primary" @click="refresh">刷新二维码</button>
    </template>
  </PanelDialog>
</template>
<style scoped>
.admin-qr { display:grid; justify-items:center; gap:12px; }
</style>
