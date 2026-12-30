<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useAppStore } from '../stores/app'
import { useAuthStore } from '../stores/auth'
import { useThemeStore } from '../stores/theme'
import { connect, disconnect, on, off } from '../utils/ws'
import axios from '../utils/axios'
import { responsePayload } from '../utils/api'
import SvgIcon from '../components/SvgIcon.vue'

const router = useRouter()
const route = useRoute()
const app = useAppStore()
const auth = useAuthStore()
const themeStore = useThemeStore()

const logoSrc = '/web/favicon.png'
const wsConnected = ref(false)
const mobileMenuOpen = ref(false)
const isMobile = ref(false)
const restarting = ref(false)
const showDefaultPwdWarning = ref(false)


const NAV_ITEMS = [
  { label: '仪表盘', key: 'Dashboard', icon: 'home' },
  { label: '全局日志', key: 'Logs', icon: 'document-text' },
  { label: '插件模块', key: 'Plugins', icon: 'extension-puzzle' },
  { label: '数据库', key: 'Database', icon: 'server' },
  { label: '开放平台', key: 'OpenAPI', icon: 'key' },
  { label: '消息记录', key: 'Messages', icon: 'chatbubbles' },
  { label: '可视统计', key: 'Statistics', icon: 'stats-chart' },
  { label: '插件市场', key: 'Market', icon: 'storefront' },
  { label: '框架配置', key: 'Config', icon: 'settings' },
  { label: '框架更新', key: 'Update', icon: 'cloud-download' },
]

const currentRouteName = computed(() => route.name)
// Bot detail modal
const showBotDetail = ref(false)
const detailBot = ref(null)
const detailLoading = ref(false)
const detailData = ref({})
const detailSuccess = computed(() => detailData.value.success === true)
const baseURL = axios.defaults.baseURL || ''
const togglingBot = ref('')

async function handleToggleBot(bot, enabled) {
  togglingBot.value = bot.appid
  const ok = await app.toggleBot(bot.appid, enabled)
  togglingBot.value = ''
  if (ok) {
    window.$message?.success(enabled ? '机器人已启用' : '机器人已关闭')
  } else {
    window.$message?.error('操作失败')
  }
}

function navigate(name) {
  router.push({ name })
  mobileMenuOpen.value = false
}

function navigateCustom(key) {
  router.push({ name: 'CustomPage', params: { key } })
  mobileMenuOpen.value = false
}

// 重启弹窗: confirm → restarting(轮询) → done(自动刷新) / failed
const showRestart = ref(false)
const restartPhase = ref('confirm')
let restartTimer = null

function openRestart() {
  restartPhase.value = 'confirm'
  showRestart.value = true
}

function closeRestart() {
  if (restartPhase.value === 'restarting') return
  clearTimeout(restartTimer)
  showRestart.value = false
}

async function handleRestart() {
  restartPhase.value = 'restarting'
  restarting.value = true
  try {
    await axios.post('/api/bot/restart')
  } catch {}
  const start = Date.now()
  let wentDown = false
  const poll = async () => {
    try {
      await axios.get('/api/auth/check', { timeout: 3000 })
      // 见过服务中断后恢复, 或重启过快没捕捉到中断(>8s仍正常)则视为完成
      if (wentDown || Date.now() - start > 8000) {
        restartPhase.value = 'done'
        restarting.value = false
        restartTimer = setTimeout(() => location.reload(), 1200)
        return
      }
    } catch {
      wentDown = true
    }
    if (Date.now() - start > 120000) {
      restartPhase.value = 'failed'
      restarting.value = false
      return
    }
    restartTimer = setTimeout(poll, 1500)
  }
  restartTimer = setTimeout(poll, 1500)
}

function stepClass(n) {
  const p = restartPhase.value
  if (p === 'restarting') return n === 1 ? 'done' : n === 2 ? 'active' : ''
  if (p === 'done') return 'done'
  if (p === 'failed') return n === 1 ? 'done' : n === 2 ? 'fail' : ''
  return ''
}

function reloadNow() { location.reload() }

function handleResize() { isMobile.value = window.innerWidth < 768 }
function onWsOpen() { wsConnected.value = true }
function onWsClose() { wsConnected.value = false }

async function fetchBotDetail(bot) {
  detailBot.value = bot
  detailData.value = {}
  showBotDetail.value = true
  detailLoading.value = true
  try {
    detailData.value = responsePayload(await axios.get('/api/robot/info', { params: { appid: bot.appid } }))
  } catch (e) {
    detailData.value = responsePayload(e.response)
  } finally {
    detailLoading.value = false
  }
}

function goConfig() { router.push({ name: 'Config' }) }
function copyText(t) {
  try {
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(t); return }
    const span = document.createElement('span')
    span.textContent = t
    span.style.cssText = 'position:fixed;left:-9999px;top:0;white-space:pre;user-select:all'
    document.body.appendChild(span)
    const sel = window.getSelection()
    const range = document.createRange()
    range.selectNodeContents(span)
    sel.removeAllRanges()
    sel.addRange(range)
    document.execCommand('copy')
    sel.removeAllRanges()
    span.remove()
  } catch {}
}

const webhookDisplayUrl = computed(() => {
  if (!detailData.value.webhook_url) return ''
  const proto = location.protocol
  const host = location.hostname
  const port = location.port || (proto === 'https:' ? '443' : '80')
  const skipPort = (proto === 'https:' && port === '443') || (proto === 'http:' && port === '80')
  return `${proto}//${host}${skipPort ? '' : ':' + port}/?appid=${detailData.value.appid || detailBot.value?.appid || ''}`
})
const webhookPortOk = computed(() => ['80','443','8080','8443'].includes(String(location.port || (location.protocol === 'https:' ? '443' : '80'))))

async function checkDefaultPassword() {
  try {
    const data = responsePayload(await axios.get('/api/auth/password-status'))
    const isDefault = !!data?.is_default
    auth.setWeakPassword(isDefault)
    if (isDefault) showDefaultPwdWarning.value = true
  } catch {
    if (auth.isWeakPassword) showDefaultPwdWarning.value = true
  }
}

function handleLogout() {
  auth.logout()
  router.push('/login')
}

onMounted(async () => {
  handleResize()
  window.addEventListener('resize', handleResize)
  await app.ensureBots()
  app.fetchSystemInfo()
  await app.fetchWebPages()
  connect()
  on('open', onWsOpen)
  on('close', onWsClose)
  checkDefaultPassword()
})

onUnmounted(() => {
  clearTimeout(restartTimer)
  window.removeEventListener('resize', handleResize)
  off('open', onWsOpen)
  off('close', onWsClose)
  disconnect()
})
</script>

<template>
  <div class="layout-root">
    <!-- Mobile overlay -->
    <div v-if="mobileMenuOpen" class="mobile-overlay" @click="mobileMenuOpen = false" />

    <!-- Sidebar -->
    <aside :class="['sidebar', { open: mobileMenuOpen, collapsed: app.sidebarCollapsed && !isMobile }]">
      <div class="sidebar-logo">
        <img class="logo-icon" :src="logoSrc" alt="Elaina" />
        <span v-if="!app.sidebarCollapsed || isMobile">Elaina</span>
      </div>

      <nav class="sidebar-nav">
        <a v-for="item in NAV_ITEMS" :key="item.key"
          :class="['nav-item', { active: currentRouteName === item.key }]"
          @click="navigate(item.key)">
          <SvgIcon :name="item.icon" :size="18" />
          <span v-if="!app.sidebarCollapsed || isMobile">{{ item.label }}</span>
        </a>

        <template v-if="app.webPages.length">
          <div class="nav-divider" role="separator" />
          <a v-for="page in app.webPages" :key="page.key"
            :class="['nav-item', { active: route.params.key === page.key && route.name === 'CustomPage' }]"
            @click="navigateCustom(page.key)">
            <SvgIcon :name="page.source === 'module' ? 'cube' : 'link'" :size="18" />
            <span v-if="!app.sidebarCollapsed || isMobile">{{ page.label }}</span>
          </a>
        </template>
      </nav>

      <div v-if="!isMobile" class="sidebar-toggle" @click="app.sidebarCollapsed = !app.sidebarCollapsed">
        <SvgIcon :name="app.sidebarCollapsed ? 'chevron-forward' : 'chevron-back'" :size="16" />
      </div>
    </aside>

    <!-- Main area -->
    <div class="main-area">
      <header class="topbar">
        <div class="topbar-left">
          <button v-if="isMobile" class="hamburger" @click="mobileMenuOpen = !mobileMenuOpen">
            <SvgIcon name="menu" :size="22" />
          </button>

          <!-- Multi-bot selector -->
          <n-popover v-if="app.bots.length > 1" trigger="click" placement="bottom-start">
            <template #trigger>
              <div class="bot-selector">
                <template v-if="app.isAllBots">
                  <span class="ws-dot online" />
                  <span class="bot-name">全部机器人</span>
                  <span class="bot-appid">{{ app.bots.length }} 个</span>
                </template>
                <template v-else>
                  <img v-if="app.currentBot?.avatar" :src="app.currentBot.avatar" class="bot-avatar-tiny" />
                  <span v-else class="bot-avatar-letter">{{ (app.currentBot?.name || '?').charAt(0) }}</span>
                  <span :class="['ws-dot', app.currentBot?.connected ? 'online' : app.currentBot?.connection_type === 'Webhook' ? 'waiting' : 'offline']" />
                  <span class="bot-name">{{ app.currentBot?.name || '未知' }}</span>
                  <n-tag :bordered="false" size="tiny" :type="app.currentBot?.connection_type === 'Webhook' ? 'info' : 'success'" style="font-size:10px">
                    {{ app.currentBot?.connection_type === 'Webhook' ? 'WH' : 'WS' }}
                  </n-tag>
                </template>
                <SvgIcon name="chevron-forward" :size="14" style="transform:rotate(90deg);opacity:0.5" />
              </div>
            </template>
            <div class="bot-switch-list">
              <div :class="['bot-switch-item', { active: app.isAllBots }]" @click="app.switchBot('')">
                <span class="ws-dot online" />
                <span class="bot-name">全部机器人</span>
                <span class="bot-appid">{{ app.bots.length }} 个</span>
              </div>
              <div v-for="bot in app.bots" :key="bot.appid"
                :class="['bot-switch-item', { active: bot.appid === app.currentBotId, disabled: bot.enabled === false }]"
                @click="bot.enabled !== false && app.switchBot(bot.appid)">
                <img v-if="bot.avatar" :src="bot.avatar" class="bot-avatar-tiny" :style="bot.enabled === false ? 'opacity:0.4' : ''" />
                <span v-else class="bot-avatar-letter" :style="bot.enabled === false ? 'opacity:0.4' : ''">{{ (bot.name || bot.appid).charAt(0) }}</span>
                <span v-if="bot.enabled !== false" :class="['ws-dot', bot.connected ? 'online' : bot.connection_type === 'Webhook' ? 'waiting' : 'offline']" />
                <span v-else class="ws-dot offline" />
                <span class="bot-info-col">
                  <span class="bot-name" :style="bot.enabled === false ? 'opacity:0.5' : ''">{{ bot.name || bot.appid }}</span>
                  <span class="bot-appid">{{ bot.appid }}</span>
                </span>
                <n-tag v-if="bot.enabled !== false" :bordered="false" size="tiny" :type="bot.connection_type === 'Webhook' ? 'info' : 'success'" style="font-size:10px;flex-shrink:0">
                  {{ bot.connection_type === 'Webhook' ? 'WH' : 'WS' }}
                </n-tag>
                <n-tag v-else :bordered="false" size="tiny" type="warning" style="font-size:10px;flex-shrink:0">已关闭</n-tag>
                <n-switch size="small" :value="bot.enabled !== false" :loading="togglingBot === bot.appid"
                  @click.stop @update:value="v => handleToggleBot(bot, v)" />
                <n-button quaternary circle size="tiny" @click.stop="fetchBotDetail(bot)" title="详情" style="flex-shrink:0">
                  <template #icon><SvgIcon name="information-circle" :size="14" /></template>
                </n-button>
              </div>
            </div>
          </n-popover>

          <!-- Single bot display -->
          <div v-else-if="app.bots.length === 1" class="bot-selector">
            <template v-if="app.bots[0].enabled !== false">
              <img v-if="app.bots[0].avatar" :src="app.bots[0].avatar" class="bot-avatar-tiny" />
              <span v-else class="bot-avatar-letter">{{ (app.bots[0].name || '?').charAt(0) }}</span>
              <span :class="['ws-dot', app.bots[0].connected ? 'online' : app.bots[0].connection_type === 'Webhook' ? 'waiting' : 'offline']" />
              <span class="bot-name">{{ app.bots[0].name || '未知' }}</span>
              <n-tag :bordered="false" size="tiny" :type="app.bots[0].connection_type === 'Webhook' ? 'info' : 'success'" style="font-size:10px">
                {{ app.bots[0].connection_type === 'Webhook' ? 'WH' : 'WS' }}
              </n-tag>
            </template>
            <template v-else>
              <span class="bot-avatar-letter" style="opacity:0.4">{{ (app.bots[0].name || '?').charAt(0) }}</span>
              <span class="ws-dot offline" />
              <span class="bot-name" style="opacity:0.5">{{ app.bots[0].name || '未知' }}</span>
              <n-tag :bordered="false" size="tiny" type="warning" style="font-size:10px">已关闭</n-tag>
            </template>
            <n-switch size="small" :value="app.bots[0].enabled !== false" :loading="togglingBot === app.bots[0].appid"
              @update:value="v => handleToggleBot(app.bots[0], v)" style="margin-left:4px" />
            <n-button quaternary circle size="tiny" @click="fetchBotDetail(app.bots[0])" title="详情">
              <template #icon><SvgIcon name="information-circle" :size="14" /></template>
            </n-button>
          </div>

          <span :class="['ws-dot ws-main', wsConnected ? 'online' : 'offline']" title="WebSocket" />
        </div>

        <div class="topbar-right">
          <!-- Dark mode toggle -->
          <n-button quaternary circle size="small" :title="themeStore.darkMode ? '切换日间模式' : '切换夜间模式'"
            @click="themeStore.toggleDark($event)">
            <template #icon><SvgIcon :name="themeStore.darkMode ? 'sunny' : 'moon'" :size="18" /></template>
          </n-button>

          <!-- Theme picker -->
          <n-popover trigger="click" placement="bottom-end">
            <template #trigger>
              <n-button quaternary circle size="small" title="主题">
                <template #icon><SvgIcon name="color-palette" :size="18" /></template>
              </n-button>
            </template>
            <div class="theme-picker">
              <div v-for="(t, key) in themeStore.THEMES" :key="key"
                :class="['theme-opt', { active: themeStore.themeName === key }]"
                @click="themeStore.setTheme(key)">
                <span class="theme-dot" :style="{ background: t.accent }" />
                {{ t.name }}
              </div>
            </div>
          </n-popover>

          <!-- Restart -->
          <n-button quaternary circle size="small" :loading="restarting" title="重启框架" @click="openRestart">
            <template #icon><SvgIcon name="refresh" :size="18" /></template>
          </n-button>

          <!-- Logout -->
          <n-button quaternary circle size="small" @click="handleLogout">
            <template #icon><SvgIcon name="log-out" :size="18" /></template>
          </n-button>
        </div>
      </header>

      <main class="content">
        <router-view v-slot="{ Component }">
          <transition name="page" mode="out-in">
            <component :is="Component" />
          </transition>
        </router-view>
      </main>
    </div>

    <!-- Default password warning modal -->
    <n-modal v-model:show="showDefaultPwdWarning" preset="dialog" type="warning"
      title="安全提醒" positive-text="前往修改" @positive-click="goConfig" closable mask-closable>
      检测到当前 Web 面板使用的是默认密码，存在安全风险，请尽快修改。
    </n-modal>

    <!-- 重启框架 modal -->
    <n-modal v-model:show="showRestart" :mask-closable="restartPhase !== 'restarting'" :close-on-esc="restartPhase !== 'restarting'">
      <div class="restart-modal">
        <div class="restart-head">
          <div class="restart-icon" :class="restartPhase"><SvgIcon name="refresh" :size="22" /></div>
          <div>
            <div class="restart-title">{{ restartPhase === 'done' ? '重启成功' : restartPhase === 'failed' ? '重启超时' : '重启框架' }}</div>
            <div class="restart-sub">{{ restartPhase === 'confirm' ? '重启期间服务将暂时不可用' : restartPhase === 'restarting' ? '正在等待框架重新上线...' : restartPhase === 'done' ? '框架已恢复, 即将自动刷新页面' : '长时间未检测到框架恢复, 请检查后台日志' }}</div>
          </div>
        </div>
        <div class="restart-steps">
          <div class="restart-step" :class="stepClass(1)">
            <span class="restart-step-num"><i>1</i></span>
            <div><b>发送重启指令</b><span>通知框架优雅退出并重新拉起进程</span></div>
          </div>
          <div class="restart-step" :class="stepClass(2)">
            <span class="restart-step-num"><i>2</i></span>
            <div><b>等待框架重启</b><span>自动轮询接口状态, 直到服务重新响应</span></div>
          </div>
          <div class="restart-step" :class="stepClass(3)">
            <span class="restart-step-num"><i>3</i></span>
            <div><b>自动刷新页面</b><span>重启成功后自动刷新, 无需手动操作</span></div>
          </div>
        </div>
        <div class="restart-actions">
          <template v-if="restartPhase === 'confirm'">
            <button class="restart-btn ghost" @click="closeRestart">取消</button>
            <button class="restart-btn primary" @click="handleRestart">确认重启</button>
          </template>
          <template v-else-if="restartPhase === 'restarting'">
            <button class="restart-btn primary" disabled>重启中, 请勿关闭页面...</button>
          </template>
          <template v-else-if="restartPhase === 'done'">
            <button class="restart-btn primary" @click="reloadNow">立即刷新</button>
          </template>
          <template v-else>
            <button class="restart-btn ghost" @click="closeRestart">关闭</button>
            <button class="restart-btn primary" @click="handleRestart">重试</button>
          </template>
        </div>
      </div>
    </n-modal>

    <!-- Bot detail modal -->
    <n-modal v-model:show="showBotDetail" preset="card" title="机器人详情"
      :style="{ width: isMobile ? '95vw' : '600px', maxWidth: '600px', background: 'var(--bg2)' }">
      <n-spin :show="detailLoading">
        <div v-if="detailBot" class="bot-detail">
          <div class="bd-header">
            <n-avatar v-if="(detailSuccess ? detailData.avatar : detailBot.avatar)"
              :src="detailSuccess ? detailData.avatar : detailBot.avatar" :size="72" round />
            <div v-else class="bd-avatar-placeholder">{{ (detailBot.name || detailBot.appid).charAt(0) }}</div>
            <div class="bd-header-info">
              <div class="bd-name">{{ detailSuccess ? detailData.name : detailBot.name || '未知机器人' }}</div>
              <div class="bd-sub">AppID: {{ detailBot.appid }}</div>
              <div v-if="detailData.qq" class="bd-sub">QQ: {{ detailData.qq }}</div>
              <div v-if="detailBot.bot_id" class="bd-sub">Bot ID: {{ detailBot.bot_id }}</div>
              <div v-if="detailData.union_openid || detailBot.union_openid" class="bd-sub">Union OpenID: {{ detailData.union_openid || detailBot.union_openid }}</div>
            </div>
          </div>

          <div v-if="detailSuccess && detailData.description" class="bd-desc">{{ detailData.description }}</div>
          <div v-if="!detailLoading && !detailSuccess && detailData.error" class="bd-error">
            机器人信息加载失败: {{ detailData.error }}
          </div>

          <n-descriptions :column="2" label-placement="left" size="small" class="bd-info">
            <n-descriptions-item label="机器人开关">
              <n-switch size="small" :value="detailBot.enabled !== false" :loading="togglingBot === detailBot.appid"
                @update:value="v => handleToggleBot(detailBot, v)" />
            </n-descriptions-item>
            <n-descriptions-item label="状态">
              <n-tag v-if="detailBot.enabled === false" type="warning" size="small">已关闭</n-tag>
              <n-tag v-else :type="detailBot.connected ? 'success' : detailBot.connection_type === 'Webhook' ? 'info' : 'error'" size="small">
                {{ detailBot.connected ? '已连接' : detailBot.connection_type === 'Webhook' ? '等待接收中' : '未连接' }}
              </n-tag>
            </n-descriptions-item>
            <n-descriptions-item label="连接方式">{{ detailBot.enabled === false ? '-' : (detailBot.connection_type || 'WebSocket') }}</n-descriptions-item>
            <n-descriptions-item v-if="detailSuccess && detailData.status" label="API状态">
              <n-tag :type="detailData.status === '正常' ? 'success' : 'warning'" size="small">{{ detailData.status }}</n-tag>
            </n-descriptions-item>
            <n-descriptions-item v-if="detailData.webhook_url" label="Webhook 回调配置地址" :span="2">
              <div style="display:flex;align-items:center;gap:6px">
                <n-text code style="font-size:12px;word-break:break-all">{{ webhookDisplayUrl }}</n-text>
                <n-button text size="tiny" @click="copyText(webhookDisplayUrl)">
                  <template #icon><SvgIcon name="copy" :size="14" /></template>
                </n-button>
              </div>
              <div style="margin-top:4px;font-size:11px;color:#999;line-height:1.5">
                <div>Webhook 接收地址仅允许 80、443、8080、8443 端口<span v-if="!webhookPortOk" style="color:#e88080">（当前端口不在允许范围内，如果已反代请无视）</span></div>
              </div>
            </n-descriptions-item>
          </n-descriptions>

          <div class="bd-qr-section">
            <div class="bd-qr-title">二维码</div>
            <div class="bd-qr-row">
              <div v-if="detailData.qr_code_api" class="bd-qr-item">
                <div class="bd-qr-label">群聊添加</div>
                <img :src="baseURL + detailData.qr_code_api" class="bd-qr-img" alt="群聊二维码" />
                <a v-if="detailData.link" :href="detailData.link" target="_blank" class="bd-qr-link">打开链接</a>
              </div>
              <div v-if="detailData.channel_qr_code_api" class="bd-qr-item">
                <div class="bd-qr-label">频道添加</div>
                <img :src="baseURL + detailData.channel_qr_code_api" class="bd-qr-img" alt="频道二维码" />
                <a v-if="detailData.channel_link" :href="detailData.channel_link" target="_blank" class="bd-qr-link">打开链接</a>
              </div>
            </div>
          </div>
        </div>
      </n-spin>
    </n-modal>
  </div>
</template>

<style scoped>
.layout-root {
  display:flex;
  height:100vh;
  overflow:hidden;
  background:var(--bg)
}
.sidebar {
  width:220px;
  flex-shrink:0;
  background:var(--bg2);
  display:flex;
  flex-direction:column;
  border-right:1px solid var(--border);
  box-shadow:1px 0 0 var(--border);
  transition:width .2s,transform .25s;
  z-index:100
}
.sidebar.collapsed {
  width:64px
}
.sidebar.collapsed .logo-text,.sidebar.collapsed .nav-item span {
  display:none
}
.sidebar.collapsed .nav-item {
  justify-content:center;
  padding:12px 0
}
.sidebar-logo {
  display:flex;
  align-items:center;
  gap:10px;
  padding:16px;
  border-bottom:1px solid var(--border)
}
.logo-icon {
  width:32px;
  height:32px;
  border-radius:8px;
  flex-shrink:0;
  -o-object-fit:contain;
  object-fit:contain
}
.logo-text {
  color:var(--text);
  font-weight:600;
  font-size:16px;
  white-space:nowrap
}
.sidebar-nav {
  flex:1;
  overflow-y:auto;
  padding:8px 0
}
.nav-item {
  display:flex;
  align-items:center;
  gap:11px;
  padding:10px 14px;
  margin:3px 10px;
  border-radius:10px;
  color:var(--text2);
  cursor:pointer;
  transition:all .15s;
  text-decoration:none;
  font-size:14px;
  font-weight:500;
  position:relative
}
.nav-item:hover {
  background:var(--bg3);
  color:var(--text)
}
.nav-item.active {
  background:var(--accent-soft);
  color:var(--accent);
  font-weight:600
}
.nav-item.active::before {
  content:"";
  position:absolute;
  left:-10px;
  top:50%;
  transform:translateY(-50%);
  width:3px;
  height:18px;
  border-radius:0 3px 3px 0;
  background:var(--accent)
}
.nav-divider {
  height:1px;
  margin:12px 16px;
  background:var(--border)
}
.sidebar-toggle {
  padding:12px;
  text-align:center;
  border-top:1px solid var(--border);
  cursor:pointer;
  color:var(--text3)
}
.sidebar-toggle:hover {
  color:var(--text)
}
.main-area {
  flex:1;
  display:flex;
  flex-direction:column;
  overflow:hidden;
  min-width:0
}
.topbar {
  height:52px;
  flex-shrink:0;
  padding:0 16px;
  display:flex;
  align-items:center;
  justify-content:space-between;
  background:var(--bg2);
  border-bottom:1px solid var(--border)
}
.topbar-left {
  display:flex;
  align-items:center;
  gap:8px
}
.bot-selector {
  display:flex;
  align-items:center;
  gap:6px;
  padding:4px 10px;
  border-radius:6px;
  cursor:pointer;
  transition:background .15s
}
.bot-selector:hover {
  background:var(--border)
}
.bot-avatar-tiny {
  width:22px;
  height:22px;
  border-radius:50%;
  -o-object-fit:cover;
  object-fit:cover;
  flex-shrink:0
}
.bot-avatar-letter {
  width:22px;
  height:22px;
  border-radius:50%;
  flex-shrink:0;
  display:flex;
  align-items:center;
  justify-content:center;
  font-size:11px;
  font-weight:700;
  color:#fff;
  background:linear-gradient(135deg,#5865f2,#7289da)
}
.bot-name {
  color:var(--text);
  font-size:14px;
  font-weight:600
}
.bot-appid {
  color:var(--text3);
  font-size:12px;
  font-family:monospace
}
.bot-info-col {
  display:flex;
  flex-direction:column;
  flex:1;
  min-width:0
}
.bot-info-col .bot-name {
  font-size:13px;
  line-height:1.2;
  white-space:nowrap;
  overflow:hidden;
  text-overflow:ellipsis
}
.bot-info-col .bot-appid {
  font-size:11px;
  line-height:1.2
}
.bot-switch-list {
  display:flex;
  flex-direction:column;
  gap:2px;
  min-width:260px
}
.bot-switch-item {
  display:flex;
  align-items:center;
  gap:6px;
  padding:6px 10px;
  border-radius:6px;
  cursor:pointer;
  font-size:13px
}
.bot-switch-item:hover {
  background:var(--border)
}
.bot-switch-item.active {
  background:var(--accent)
}
.bot-switch-item.active .bot-name {
  color:#fff
}
.bot-switch-item.active .bot-appid {
  color:#fff9
}
.ws-main {
  margin-left:2px
}
.topbar-right {
  display:flex;
  align-items:center;
  gap:4px
}
.restart-modal {
  width:min(460px, calc(100vw - 32px));
  padding:0;
  border-radius:18px;
  background:var(--bg2);
  border:1px solid var(--border);
  box-shadow:0 18px 60px rgba(0,0,0,.28);
  overflow:hidden
}
.restart-head {
  display:flex;
  align-items:center;
  gap:14px;
  padding:22px 26px 18px;
  background:var(--accent-soft)
}
.restart-icon {
  display:flex;
  align-items:center;
  justify-content:center;
  width:46px;
  height:46px;
  border-radius:14px;
  background:linear-gradient(135deg, var(--accent), var(--accent-hover));
  color:#fff;
  box-shadow:0 6px 16px rgba(0,0,0,.18);
  flex-shrink:0
}
.restart-icon.restarting svg {
  animation:restart-spin 1.2s linear infinite
}
.restart-icon.done { background:linear-gradient(135deg, #18a058, #36ad6a); box-shadow:0 6px 16px rgba(24,160,88,.35) }
.restart-icon.failed { background:linear-gradient(135deg, #d03a52, #e06c75); box-shadow:0 6px 16px rgba(208,58,82,.35) }
@keyframes restart-spin { to { transform:rotate(360deg) } }
.restart-title { font-size:16px; font-weight:700; color:var(--text); letter-spacing:.3px }
.restart-sub { font-size:12px; color:var(--text2); margin-top:3px }
.restart-steps { display:flex; flex-direction:column; padding:18px 26px 4px; position:relative }
.restart-step {
  position:relative;
  display:flex;
  align-items:flex-start;
  gap:14px;
  padding:0 0 22px 0;
  opacity:.45;
  transition:opacity .25s
}
.restart-step:last-child { padding-bottom:14px }
.restart-step:not(:last-child)::before {
  content:'';
  position:absolute;
  left:12px;
  top:28px;
  bottom:2px;
  width:2px;
  border-radius:1px;
  background:var(--border)
}
.restart-step.done:not(:last-child)::before { background:#18a058 }
.restart-step.active, .restart-step.done, .restart-step.fail { opacity:1 }
.restart-step-num {
  position:relative;
  width:26px;
  height:26px;
  box-sizing:border-box;
  border-radius:50%;
  background:var(--bg3);
  border:2px solid var(--border);
  flex-shrink:0;
  transition:background .25s, border-color .25s
}
.restart-step-num i {
  position:absolute;
  top:50%;
  left:50%;
  transform:translate(-50%,-50%);
  font-style:normal;
  font-size:12px;
  font-weight:600;
  line-height:1;
  color:var(--text2)
}
.restart-step.active .restart-step-num {
  border-color:var(--accent);
  background:var(--accent-soft)
}
.restart-step.active .restart-step-num::after {
  content:'';
  position:absolute;
  inset:-6px;
  border-radius:50%;
  border:2px solid transparent;
  border-top-color:var(--accent);
  animation:restart-spin 1s linear infinite
}
.restart-step.active .restart-step-num i { color:var(--accent) }
.restart-step.done .restart-step-num { background:#18a058; border-color:#18a058 }
.restart-step.done .restart-step-num i { display:none }
.restart-step.done .restart-step-num::before {
  content:'\2713';
  position:absolute;
  top:50%;
  left:50%;
  transform:translate(-50%,-50%);
  color:#fff;
  font-size:13px;
  font-weight:700;
  line-height:1
}
.restart-step.fail .restart-step-num { background:#d03a52; border-color:#d03a52 }
.restart-step.fail .restart-step-num i { display:none }
.restart-step.fail .restart-step-num::before {
  content:'\2715';
  position:absolute;
  top:50%;
  left:50%;
  transform:translate(-50%,-50%);
  color:#fff;
  font-size:11px;
  font-weight:700;
  line-height:1
}
.restart-step b { display:block; font-size:13.5px; color:var(--text); font-weight:600; line-height:1.4 }
.restart-step span { display:block; font-size:11.5px; color:var(--text3); margin-top:2px; line-height:1.5 }
.restart-actions { display:flex; justify-content:flex-end; gap:10px; padding:0 26px 22px }
.restart-btn {
  border:none;
  border-radius:9px;
  padding:9px 22px;
  font-size:13px;
  font-weight:500;
  cursor:pointer;
  transition:opacity .15s, transform .1s
}
.restart-btn:hover:not(:disabled) { opacity:.88 }
.restart-btn:active:not(:disabled) { transform:scale(.97) }
.restart-btn:disabled { cursor:not-allowed; opacity:.75 }
.restart-btn.primary {
  background:linear-gradient(135deg, var(--accent), var(--accent-hover));
  color:#fff;
  box-shadow:0 4px 12px rgba(0,0,0,.15)
}
.restart-btn.ghost { background:var(--bg3); color:var(--text2); border:1px solid var(--border) }
.github-link {
  display:inline-flex;
  align-items:center;
  justify-content:center;
  width:28px;
  height:28px;
  border-radius:50%;
  color:var(--text2);
  transition:color .15s;
  text-decoration:none
}
.github-link:hover {
  color:var(--text)
}
.hamburger {
  background:none;
  border:none;
  color:var(--text2);
  cursor:pointer;
  padding:4px;
  display:flex;
  align-items:center
}
.ws-dot {
  width:8px;
  height:8px;
  border-radius:50%
}
.ws-dot.online {
  background:var(--success);
  box-shadow:0 0 6px var(--success)
}
.ws-dot.waiting {
  background:var(--info);
  box-shadow:0 0 6px var(--info)
}
.ws-dot.offline {
  background:var(--text3)
}
.content {
  flex:1;
  overflow-y:auto;
  padding:20px;
  padding-bottom:calc(20px + env(safe-area-inset-bottom, 0px))
}
.page-enter-active,.page-leave-active {
  transition:opacity .15s
}
.page-enter-from,.page-leave-to {
  opacity:0
}
.mobile-overlay {
  position:fixed;
  top:0;
  right:0;
  bottom:0;
  left:0;
  background:#00000080;
  z-index:99
}
.theme-picker {
  display:grid;
  grid-template-columns:1fr 1fr;
  gap:4px;
  min-width:220px;
  max-height:320px;
  overflow-y:auto
}
.theme-opt {
  display:flex;
  align-items:center;
  gap:8px;
  padding:6px 10px;
  border-radius:6px;
  cursor:pointer;
  color:var(--text2);
  font-size:13px
}
.theme-opt:hover {
  background:var(--border);
  color:var(--text)
}
.theme-opt.active {
  color:var(--accent);
  font-weight:600
}
.theme-dot {
  width:12px;
  height:12px;
  border-radius:50%;
  flex-shrink:0
}
.bot-detail {
  display:flex;
  flex-direction:column;
  gap:16px
}
.bd-header {
  display:flex;
  align-items:center;
  gap:16px
}
.bd-avatar-placeholder {
  width:72px;
  height:72px;
  border-radius:50%;
  flex-shrink:0;
  display:flex;
  align-items:center;
  justify-content:center;
  font-size:28px;
  font-weight:700;
  color:#fff;
  background:linear-gradient(135deg,#5865f2,#7289da)
}
.bd-header-info {
  flex:1;
  min-width:0
}
.bd-name {
  font-size:18px;
  font-weight:700;
  color:var(--text)
}
.bd-sub {
  font-size:12px;
  color:var(--text2);
  margin-top:2px
}
.bd-desc {
  padding:10px 14px;
  border-radius:8px;
  font-size:13px;
  color:var(--text2);
  background:var(--bg3);
  line-height:1.6
}
.bd-error {
  padding:8px 12px;
  border-radius:6px;
  font-size:12px;
  color:var(--danger);
  background:#ff4d4f14;
  border:1px solid rgba(255,77,79,.2)
}
.bd-info {
  margin-top:4px
}
.bd-qr-section {
  margin-top:8px
}
.bd-qr-title {
  font-size:14px;
  font-weight:600;
  color:var(--text);
  margin-bottom:8px
}
.bd-qr-row {
  display:flex;
  gap:24px;
  justify-content:center
}
.bd-qr-item {
  text-align:center
}
.bd-qr-label {
  font-size:12px;
  color:var(--text2);
  margin-bottom:6px
}
.bd-qr-img {
  width:160px;
  height:160px;
  border-radius:8px;
  border:1px solid var(--border);
  background:#fff;
  padding:4px
}
.bd-qr-link {
  display:block;
  margin-top:6px;
  font-size:11px;
  color:var(--accent);
  text-decoration:none
}
.bd-qr-link:hover {
  text-decoration:underline
}
@media(max-width:767px) {
  .sidebar {
  position:fixed;
  left:0;
  top:0;
  bottom:0;
  width:260px;
  transform:translate(-100%)
}
.sidebar.open {
  transform:translate(0)
}
.content {
  padding:12px
}
.topbar {
  padding:0 10px
}
.topbar-left {
  flex:1;
  min-width:0;
  overflow:hidden
}
.bot-selector {
  flex:1;
  min-width:0;
  overflow:hidden
}
.bot-selector .bot-name {
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap;
  max-width:100px
}
.topbar-right {
  flex-shrink:0
}
.bd-header {
  flex-direction:column;
  text-align:center
}
.bd-qr-row {
  flex-direction:column;
  align-items:center
}
}
</style>
