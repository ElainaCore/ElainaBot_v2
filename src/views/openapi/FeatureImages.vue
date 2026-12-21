<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import axios from '../../utils/axios'
import AppIcon from './AppIcon.vue'
import PanelDialog from './PanelDialog.vue'
import ProfileCrop from './ProfileCrop.vue'

const props = defineProps({ appid: String, bot: Object, cover: Object, features: Object, request: Function })
const emit = defineEmits(['saved', 'toast'])
const editing = ref(''), draft = ref([]), original = ref([]), error = ref(''), busy = ref(false)
const preview = ref(''), source = ref(''), chooser = ref(null), card = ref(null)
const showCard = ref(false), location = ref({})
function escape(event) {
  if (event.key !== 'Escape' || (!preview.value && !showCard.value)) return
  event.stopPropagation()
  preview.value = ''
  showCard.value = false
}
onMounted(() => window.addEventListener('keydown', escape, true))
onBeforeUnmount(()=>window.removeEventListener('keydown',escape,true))
const isCover = computed(() => editing.value === 'cover')
const picture = pic => pic?.day_pic || pic?.night_pic
const images = items => (items || []).map(item => item.url).filter(Boolean)
const rows = computed(() => [
  { key: 'cover', title: '资料卡封面', sub: '展示在机器人资料卡顶部', info: props.cover,
    current: [picture(props.cover.pic)].filter(Boolean), pending: [picture(props.cover.auditing_pic)].filter(Boolean) },
  { key: 'features', title: '功能介绍图', sub: '通过图片介绍机器人的功能和用法', info: props.features,
    current: images(props.features.medias), pending: images(props.features.auditing_medias) },
])
const active = computed(() => rows.value.find(r => r.key === editing.value))
const changed = computed(() => draft.value.length !== original.value.length || draft.value.some((v,i) => v.url !== original.value[i]))
function toggleCard() {
  showCard.value = !showCard.value
  if (!showCard.value) return
  const rect = card.value.getBoundingClientRect()
  const width = Math.min(330, window.innerWidth - 24)
  const left = rect.left > width + 24 ? rect.left - width - 12 : (window.innerWidth - width) / 2
  location.value = { left: left + 'px', width: width + 'px' }
}
function edit(row) {
  if (row.info.status === 1) return emit('toast','审核中，请等待审核结果')
  if (row.info.remaining_modify_count === 0) return emit('toast','本月修改次数已用完')
  error.value = ''
  original.value = row.current
  draft.value = row.current.map(url => ({ url }))
  editing.value = row.key
}
function release(item) { if (item.file) URL.revokeObjectURL(item.url) }
function clearSource() {
  if (source.value) URL.revokeObjectURL(source.value)
  source.value = ''
}
function close() {
  clearSource()
  draft.value.forEach(release)
  draft.value = []
  editing.value = ''
}
onBeforeUnmount(close)
function select(file) {
  if (!file || busy.value) return
  error.value = ''
  if (!['image/png','image/jpeg'].includes(file.type)) { error.value = '请选择 JPG 或 PNG 图片'; return }
  if (file.size > 2 * 1024 * 1024) { error.value = '图片不能超过 2 MB'; return }
  source.value = URL.createObjectURL(file)
}
function append(file) {
  draft.value.push({ url: URL.createObjectURL(file), file })
  clearSource()
}
function remove(index) { release(draft.value.splice(index, 1)[0]) }
async function upload(item) {
  if (!item.file) return { url: item.url }
  if (!item.id) {
    const form = new FormData()
    form.append('user_id','web_user')
    form.append('bot_appid',props.appid)
    form.append('type',isCover.value ? '4' : '3')
    form.append('file',item.file)
    const { data } = await axios.post('/api/openapi/v2/upload-avatar',form)
    if (!data.success || !data.upload_id) throw new Error(data.message || '上传失败')
    item.id = data.upload_id
  }
  return { upload_id: item.id }
}
async function submit() {
  if (!changed.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const payload = { bot_appid: Number(props.appid), filter: {} }
    if (isCover.value) {
      const id = draft.value.length ? (await upload(draft.value[0])).upload_id : ''
      payload.filter.card_background = 1
      payload.card_background = { day_upload_id: id, night_upload_id: id, day_url: '', night_url: '' }
    } else {
      payload.filter.feature_preview = 1
      payload.preview_items = []
      for (const item of draft.value) payload.preview_items.push(await upload(item))
    }
    await props.request('/cgi-bin/v2/info/modify',payload)
    emit('toast', draft.value.length ? '已提交审核' : '已提交清除请求')
    close()
    emit('saved')
  } catch (e) { error.value = e.message || '提交失败' }
  finally { busy.value = false }
}
</script>

<template>
  <div class="sec-group profile-settings">
    <div class="sec-group-title">资料卡展示设置
      <button ref="card" class="card-trigger" :aria-expanded="showCard" @click="toggleCard" @keydown.esc="showCard = false">
        <svg width="14" height="14" viewBox="0 0 14 14"><path d="M3 2 12 7 3 12Z" stroke="currentColor" fill="none" stroke-linejoin="round"/></svg>预览效果
      </button>
    </div>
    <div v-for="row in rows" :key="row.key" class="row static profile-row">
      <div class="row-main"><div class="row-label">{{ row.title }}</div><div class="row-sub">{{ row.sub }}</div></div>
      <div class="profile-actions">
        <template v-for="version in ['current','pending']" :key="version">
          <template v-if="row[version].length && (version === 'current' || row.info.status === 1)">
            <span class="review-tag" :class="version">{{ version === 'current' ? '生效中' : '审核中' }}</span>
            <button v-for="(url,i) in row[version]" :key="i" :aria-label="row.key === 'cover' ? '预览资料卡封面' : '预览图片 ' + (i+1)" class="thumb" :class="row.key" @click="preview=url">
              <img :src="url" :alt="row.title" />
            </button>
          </template>
        </template>
        <span v-if="row.info.status===3" class="review-tag rejected" :title="row.info.reject_reason">未通过</span>
        <span v-else-if="row.info.status===1 && !row.pending.length" class="review-tag pending">审核中</span>
        <button class="profile-edit" :aria-label="'更新'+row.title" :title="'更新'+row.title" :disabled="row.info.status===1" @click="edit(row)">
          <AppIcon v-if="row.current.length" name="edit" :size="16" /><template v-else>上传</template>
        </button>
      </div>
    </div>
    <div v-if="showCard" class="profile-dismiss" @click="showCard=false" @keydown.esc="showCard=false">
      <div class="profile-phone" :style="location" role="dialog" aria-label="资料卡预览" @click.stop>
        <div class="phone-banner"><img v-if="rows[0].current.length" :src="rows[0].current[0]" alt="资料卡封面" /></div>
        <div class="phone-name"><img v-if="bot.avatar" :src="bot.avatar" alt="" /><div><b>{{ bot.name }}</b> <i>AI</i><small>QQ号: {{ bot.uin }}</small></div></div>
        <div class="phone-intro">{{ bot.desc }}</div>
        <div v-if="rows[1].current.length" class="phone-images">功能预览<div><img v-for="(url,i) in rows[1].current" :key="i" :src="url" alt="" /></div></div>
        <div class="phone-foot"><span>添加到群聊</span><span>发消息</span></div>
      </div>
    </div>

    <PanelDialog v-if="active && !source" :title="active.title" :width="isCover ? 480 : 760" :busy="busy" :error="error" @close="close">
      <div v-if="active.info.status===3" class="reject-msg">审核未通过　{{ active.info.reject_reason }}</div>
      <div v-if="!isCover" class="guide">
        <p>功能介绍将展示在机器人资料卡，请如实说明已上线的具体功能、典型使用场景与触发方式，避免无关推广。
          <a href="https://qq-ai.cdn-go.cn/web/neon/-/a9adc6e2/q.qq.com_qqbot_dashboard/assets/feature-images-example.jpg" target="_blank" rel="noopener noreferrer">参考案例</a></p>
        <p><strong>对于提供公开服务的机器人，请务必补充功能介绍。</strong>完善的机器人功能介绍将获得平台更多的推荐。</p>
      </div>
      <div class="upload-grid" :class="{ landscape: isCover }" @dragover.prevent @drop.prevent="draft.length < (isCover ? 1 : 5) && select($event.dataTransfer.files[0])">
        <div v-for="(item,i) in draft" :key="i" class="upload-item">
          <button class="zoom-picture" :aria-label="'预览图片 '+(i+1)" @click="preview=item.url"><img :src="item.url" alt="" /></button>
          <button class="remove-picture" :disabled="busy" :aria-label="'删除图片 '+(i+1)" @click="remove(i)"><AppIcon name="close" :size="14"/></button>
        </div>
        <button v-if="draft.length < (isCover ? 1 : 5)" class="upload-empty" :disabled="busy" @click="chooser.click()">
          <AppIcon name="plus" :size="20"/>上传图片
          <span>JPG/PNG · 宽高比 {{ isCover ? '9:16' : '1:1' }}<br/>宽度&gt;750 px · ≤2 MB</span>
        </button>
        <input ref="chooser" hidden type="file" accept="image/jpeg,image/png" @change="select($event.target.files[0]); $event.target.value=''" />
      </div>
      <template #footer>
        <small v-if="isCover">本月剩余{{ active.info.remaining_modify_count ?? '—' }}次修改，修改在审核通过后生效。</small>
        <small v-else>{{ draft.length }} / 5 张</small>
        <button class="btn" :disabled="busy" @click="close">取消</button>
        <button class="btn primary" :disabled="!changed || busy" @click="submit">{{ busy ? '提交中…' : draft.length ? '提交审核' : isCover ? '恢复默认' : '清空图片' }}</button>
      </template>
    </PanelDialog>
    <ProfileCrop v-if="source" :src="source" :cover="isCover" @done="append" @close="clearSource" />
    <button v-if="preview" class="profile-big" aria-label="关闭图片预览" @click="preview=''" @keydown.esc="preview=''"><img :src="preview" alt="图片预览" /></button>
  </div>
</template>
<style scoped>
.profile-settings .sec-group-title,.profile-actions,.card-trigger,.profile-edit { display:flex; align-items:center; }
.profile-settings .sec-group-title { justify-content:space-between; }
.card-trigger,.profile-edit { color:var(--ink-3); gap:4px; font-size:12px; font-weight:500; padding:4px 6px; border-radius:7px; }
.card-trigger:hover,.profile-edit:hover { background:var(--bg-sunken); color:var(--ink); }
.profile-settings .profile-row { min-height:72px; flex-wrap:wrap; }
.profile-row .row-main { min-width:min(180px,100%); }
.profile-actions { gap:4px; margin-left:auto; flex-wrap:wrap; }
.review-tag { font-weight:500; font-size:11px; line-height:1.45; padding:3px 9px; border:1px solid transparent; border-radius:999px; margin-right:4px; background:color-mix(in srgb,currentColor 8%,transparent); }
.current { color:#28733d; background:#edf7ee; border-color:#dcf1de; }
[data-theme=dark] .current { color:#7bdd9f; background:#1b4432; border-color:#28583d; }
.pending { color:var(--warn); }
.rejected,.reject-msg { color:var(--danger); }
.thumb,.zoom-picture,.remove-picture,.upload-empty { padding:0; }
.thumb { overflow:hidden; border-radius:7px; width:40px; height:40px; }
.thumb.cover { width:56px; height:42px; }
.thumb img,.upload-item img { width:100%; height:100%; object-fit:cover; display:block; }
.thumb:hover { opacity:.72; }
.qqdash .profile-edit { margin-left:8px; height:26px; min-width:26px; justify-content:center; padding:0; border:0; background:none; color:var(--ink-3); }
.qqdash .card-trigger { border:1px solid transparent; height:20px; padding:1px 4px; line-height:16px; gap:6px; color:var(--ink-3); }
.profile-edit:hover,.card-trigger:hover { background:var(--op-hover); }
.profile-edit:disabled { opacity:.45; }
.profile-actions .thumb.cover img { object-position:50% 14.286%; }
.profile-dismiss,.profile-big { position:fixed; inset:0; z-index:1900; }
.profile-phone { background:var(--bg-elev); color:var(--ink); position:fixed; top:50%; transform:translateY(-50%); height:min(688px,calc(100dvh - 24px)); padding:12px; border-radius:15px; border:1px solid var(--line); box-shadow:0 6px 30px #0002; display:flex; flex-direction:column; font-size:10px; overflow:auto; }
.phone-banner { flex:none; aspect-ratio:1.875; border-radius:9px 9px 0 0; overflow:hidden; background:linear-gradient(130deg,#cdeeff,#a9c4ec); position:relative; }
.phone-banner img { position:absolute; width:100%; height:100%; object-fit:cover; object-position:50% 14.286%; }
.phone-name { display:flex; align-items:center; gap:10px; padding:12px 10px 6px; font-size:12px; }
.phone-name img { width:58px; height:58px; border-radius:50%; object-fit:cover; }
.phone-name i { color:var(--accent); font-size:10px; }
.phone-name small { display:block; margin-top:3px; font-size:9px; color:var(--ink-4); }
.phone-intro { margin:0 10px 10px; line-height:14px; min-height:14px; display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; white-space:pre-line; }
.phone-images { border-top:9px solid var(--bg-sunken); padding:10px; }
.phone-images div { display:flex; gap:4px; overflow:auto; margin-top:8px; }
.phone-images img { width:103px; height:103px; object-fit:cover; }
.phone-foot { margin-top:auto; display:flex; gap:4px; padding:14px 10px 29px; position:relative; }
.phone-foot::after { content:''; width:105px; height:3px; position:absolute; bottom:6px; left:50%; transform:translateX(-50%); background:var(--ink); border-radius:4px; }
.phone-foot span { flex:1; font-size:12px; text-align:center; border:1px solid var(--line); border-radius:10px; padding:8px; }
.phone-foot span+span { color:white; background:#09f; }
.guide { font-size:12px; color:var(--ink-3); }
.guide p { margin:2px 0 12px; }
.guide strong { color:var(--ink); }
.guide a { color:var(--accent); }
.upload-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(125px,1fr)); gap:12px; }
.upload-grid.landscape { grid-template-columns:1fr; }
.upload-item,.upload-empty { border-radius:10px; aspect-ratio:1; position:relative; overflow:hidden; border:1px solid var(--line); }
.landscape > *:not(input) { aspect-ratio:4/3; }
.zoom-picture { position:absolute; inset:0; width:100%; height:100%; cursor:zoom-in; }
.landscape img { object-fit:contain; background:#000; }
.remove-picture { position:absolute; top:6px; right:6px; display:grid; place-items:center; background:#0009; color:white; border-radius:50%; width:22px; height:22px; opacity:0; }
.upload-item:hover .remove-picture,.remove-picture:focus { opacity:1; }
@media(hover:none){ .remove-picture { opacity:1; } }
.upload-empty { display:flex; flex-direction:column; gap:8px; align-items:center; justify-content:center; border-style:dashed; color:var(--ink-3); }
.upload-empty span { font-size:11px; }
.upload-empty:hover { color:var(--accent); border-color:currentColor; }
.profile-big { z-index:2200; display:grid; place-items:center; background:#000b; width:100%; cursor:zoom-out; }
.profile-big img { max-width:94vw; max-height:94dvh; }
</style>
