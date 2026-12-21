<script setup>
import { h, ref, computed, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { useDialog, useMessage, NButton, NPopover, NDataTable, NPagination, NTree } from 'naive-ui'
import axios from '../utils/axios'
import { responseMessage, responsePayload, responseOk } from '../utils/api'
import { useAppStore } from '../stores/app'
import SvgIcon from '../components/SvgIcon.vue'

const msg = useMessage()
const dialog = useDialog()
const app = useAppStore()
const PAGE = 50
const FILE_SIZE_UNITS = ['B', 'KB', 'MB', 'GB', 'TB']
const loading = ref(false)
const querying = ref(false)
const databases = ref([])
const tables = ref([])
const dbPath = ref('')
const tableName = ref('')
const tableInfo = ref(null)
const rows = ref([])
const cols = ref([])
const dataColKeys = ref([])
const total = ref(0)
const sqlTruncated = ref(false)
const page = ref(1)
const sql = ref('')
const mode = ref('table')
const searchKw = ref('')
const searchTable = ref('')
const searchColumn = ref('')
const searching = ref(false)
const searchResults = ref([])
const mountModal = ref(false)
const browseDir = ref('')
const browseItems = ref([])
const browsing = ref(false)
const mounting = ref(false)
const importModal = ref(false)
const importAppid = ref('')
const importOverwrite = ref(false)
const importFiles = ref([])
const importing = ref(false)
const importError = ref('')
const treeSelected = ref([])
const checkedRows = ref([])
const deleting = ref(false)
const tableMaxHeight = ref(480)
const leftColRef = ref(null)
const tableWrapRef = ref(null)
let resizeObserver = null
let selectionVersion = 0

const scrollX = computed(() => {
  const totalWidth = cols.value.reduce((sum, col) => sum + (col.type === 'selection' ? 48 : Number(col.width || col.minWidth || 180)), 0)
  return totalWidth > 900 ? totalWidth : undefined
})

const searchColumnOptions = computed(() => {
  const selectedTable = tables.value.find(table => table.name === searchTable.value)
  return selectedTable?.columns || []
})

const currentDatabase = computed(() => databases.value.find(db => db.path === dbPath.value))
const importModalStyle = {
  width: 'min(560px, calc(100vw - 32px))',
  maxHeight: 'calc(100dvh - 32px)',
}

const popoverStyle = {
  maxWidth: 'min(560px, 78vw)',
  maxHeight: '42vh',
  overflow: 'auto',
  whiteSpace: 'pre-wrap',
  overflowWrap: 'anywhere',
  wordBreak: 'break-word',
}

const cellPreview = (text) => {
  const normalized = String(text).replace(/\s+/g, ' ').trim()
  return normalized.length > 160 ? `${normalized.slice(0, 160)}...` : normalized
}

function formatFileSize(bytes) {
  let value = Number(bytes)
  if (!Number.isFinite(value) || value < 0) value = 0

  let unitIndex = 0
  while (value >= 1024 && unitIndex < FILE_SIZE_UNITS.length - 1) {
    value /= 1024
    unitIndex += 1
  }

  return `${Number(value.toFixed(2))} ${FILE_SIZE_UNITS[unitIndex]}`
}

function recomputeHeight() {
  const left = leftColRef.value
  const wrap = tableWrapRef.value
  if (!left || !wrap) return
  const leftBottom = left.getBoundingClientRect().bottom
  const wrapTop = wrap.getBoundingClientRect().top
  const hasPager = mode.value === 'table' && total.value > PAGE
  const reserve = hasPager ? 52 : 8
  tableMaxHeight.value = Math.max(Math.floor(leftBottom - wrapTop - reserve), 280)
}

const treeData = computed(() => {
  const map = {}
  for (const db of databases.value) {
    const k = db.appid
    if (!map[k]) map[k] = { label: db.bot_name, appid: db.appid, children: [] }
    const name = db.date ? `${db.date}/${db.name}` : db.name
    const suffix = db.mounted
      ? () => h(NButton, { size: 'tiny', quaternary: true, type: 'error', onClick: e => { e.stopPropagation(); unmountDb(db.path) } }, { default: () => '卸载' })
      : () => h('span', { class: 'db-tree-size' }, formatFileSize(db.size))
    map[k].children.push({ key: db.path, label: name, suffix })
  }
  const result = []
  for (const [k, v] of Object.entries(map)) result.push({ key: `bot_${k}`, label: v.label, children: v.children, isLeaf: false })
  return result
})

function renderDbValue(value) {
  const isNull = value == null
  const text = isNull ? 'NULL' : String(value)
  const cell = h('div', { class: 'db-cell-trigger' }, [
    h('span', { class: ['db-cell-text', { 'db-cell-null': isNull }] }, cellPreview(text)),
  ])
  return h(NPopover, { trigger: 'hover', placement: 'top', style: popoverStyle }, {
    trigger: () => cell,
    default: () => h('div', { class: 'db-popover-content' }, [
      h('div', { class: 'db-popover-actions' }, [
        h('span', { class: 'db-popover-title' }, '完整数据'),
        h(NButton, { size: 'tiny', type: 'primary', secondary: true, onClick: e => { e?.stopPropagation?.(); copyCell(text) } }, { default: () => '复制' }),
      ]),
      h('pre', { class: 'db-popover-text' }, text),
    ]),
  })
}

function buildCols(rawCols, withSelect = false) {
  dataColKeys.value = rawCols.map(c => c.name)
  const mapped = rawCols.map(c => ({
    title: c.name, key: c.name, minWidth: 140, width: 220, render: row => renderDbValue(row[c.name])
  }))
  const actions = {
    title: '操作',
    key: '__actions',
    width: 80,
    render: row => h(NButton, { size: 'tiny', quaternary: true, onClick: () => copyRow(row) }, { default: () => '复制' }),
  }
  cols.value = withSelect ? [{ type: 'selection' }, ...mapped, actions] : [...mapped, actions]
}

async function fetchDatabases() {
  loading.value = true
  try { databases.value = responsePayload(await axios.get('/api/database/list')).databases || [] }
  catch { msg.error('获取数据库列表失败') }
  finally { loading.value = false }
}

function onTreeSelect(keys) {
  const path = keys[0]
  if (!path || path.startsWith('bot_') || path === dbPath.value) return
  selectDatabase(path)
}

function selectDatabase(path) {
  const version = ++selectionVersion
  treeSelected.value = path ? [path] : []
  dbPath.value = path
  tables.value = []
  tableName.value = ''
  tableInfo.value = null
  searchTable.value = ''
  searchColumn.value = ''
  searchResults.value = []
  searching.value = false
  querying.value = false
  rows.value = []
  cols.value = []
  dataColKeys.value = []
  checkedRows.value = []
  total.value = 0
  sql.value = ''
  mode.value = 'table'
  if (path) fetchTables(path, version)
}

async function fetchTables(path, version) {
  try {
    const result = responsePayload(await axios.post('/api/database/tables', { path }))
    if (version === selectionVersion) tables.value = result.tables || []
  } catch {
    if (version === selectionVersion) msg.error('获取表列表失败')
  }
}

async function selectTable(t) {
  tableName.value = t.name; tableInfo.value = t; page.value = 1; mode.value = 'table'
  sql.value = `SELECT * FROM "${t.name}" LIMIT 50`
  await fetchData()
}

async function fetchData() {
  const version = selectionVersion
  const table = tableName.value
  querying.value = true; checkedRows.value = []
  try {
    const res = responsePayload(await axios.post('/api/database/query', { path: dbPath.value, table, page: page.value, page_size: PAGE }))
    if (version !== selectionVersion || table !== tableName.value) return
    rows.value = res.rows || []; total.value = res.total || 0; buildCols(res.columns || [], true)
  } catch {
    if (version === selectionVersion && table === tableName.value) msg.error('查询失败')
  } finally {
    if (version === selectionVersion && table === tableName.value) querying.value = false
  }
}

async function execSql() {
  if (!sql.value.trim() || !dbPath.value) return
  querying.value = true; mode.value = 'sql'; sqlTruncated.value = false
  try {
    const res = await axios.post('/api/database/sql', { path: dbPath.value, sql: sql.value.trim() })
    const data = responsePayload(res)
    if (responseOk(res)) {
      rows.value = data.rows || []; total.value = data.total || 0; buildCols(data.columns || [], false)
      sqlTruncated.value = data.truncated === true
      if (sqlTruncated.value) msg.warning('查询结果超过 1000 行，仅显示和导出前 1000 行，请缩小查询范围或使用 LIMIT / OFFSET 分批查询')
    }
    else msg.error(responseMessage(res, '查询失败'))
  } catch (e) { msg.error(e.normalizedMessage || responseMessage(e.response, '查询失败')) }
  finally { querying.value = false }
}

async function deleteSelected() {
  if (!checkedRows.value.length) return
  deleting.value = true
  try {
    const res = await axios.post('/api/database/delete', { path: dbPath.value, table: tableName.value, rowids: checkedRows.value })
    const data = responsePayload(res)
    if (responseOk(res)) { msg.success(`已删除 ${data.deleted} 条数据`); checkedRows.value = []; await fetchData() }
    else msg.error(responseMessage(res, '删除失败'))
  } catch (e) { msg.error(e.normalizedMessage || responseMessage(e.response, '删除失败')) }
  finally { deleting.value = false }
}

function onPageChange(p) { page.value = p; fetchData() }

function searchCols(columns) {
  return columns.map(c => ({ title: c.name, key: c.name, minWidth: 140, width: 220, render: row => renderDbValue(row[c.name]) }))
}

async function runSearch() {
  const kw = searchKw.value.trim()
  if (!kw || !dbPath.value || searching.value) return
  const version = selectionVersion
  searching.value = true
  mode.value = 'search'
  searchResults.value = []
  checkedRows.value = []
  rows.value = []
  total.value = 0
  try {
    const res = await axios.post('/api/database/search', {
      path: dbPath.value,
      keyword: kw,
      table: searchTable.value,
      column: searchColumn.value,
    })
    if (version !== selectionVersion) return
    const data = responsePayload(res)
    if (responseOk(res)) {
      searchResults.value = data.results || []
      if (!searchResults.value.length) msg.info('未找到匹配数据')
    } else msg.error(responseMessage(res, '搜索失败'))
  } catch (e) {
    if (version === selectionVersion) msg.error(e.normalizedMessage || responseMessage(e.response, '搜索失败'))
  } finally {
    if (version === selectionVersion) searching.value = false
  }
}

async function loadBrowse(dir) {
  browsing.value = true
  try {
    const res = await axios.post('/api/database/browse', { dir })
    const data = responsePayload(res)
    if (responseOk(res)) { browseDir.value = data.dir || ''; browseItems.value = data.items || [] }
    else msg.error(responseMessage(res, '浏览目录失败'))
  } catch (e) { msg.error(e.normalizedMessage || responseMessage(e.response, '浏览目录失败')) }
  finally { browsing.value = false }
}

function openMount() { mountModal.value = true; loadBrowse(browseDir.value) }

async function openImport() {
  const preferred = currentDatabase.value?.appid || app.currentBotId
  importAppid.value = ''
  importOverwrite.value = false
  importFiles.value = []
  importError.value = ''
  importModal.value = true
  await app.ensureBots()
  if (!importModal.value || importAppid.value) return
  const preferredBot = app.bots.find(bot => bot.appid === preferred)
  importAppid.value = preferredBot?.appid || (app.bots.length === 1 ? app.bots[0].appid : '')
}

function selectImportFiles(event) {
  const input = event.target
  const files = Array.from(input.files)
  importError.value = ''
  if (files.some(file => !/\.(csv|zip)$/i.test(file.name))) {
    importFiles.value = []
    input.value = ''
    importError.value = '请选择扩展名为 .csv 或 .zip 的文件。'
    return
  }
  importFiles.value = files
}

function requestImport() {
  if (!importAppid.value || !importFiles.value.length || importing.value) return
  if (!importOverwrite.value) {
    uploadImportFiles()
    return
  }
  dialog.warning({
    title: '确认覆盖导入',
    content: '覆盖后会删除该类列表中未出现在本次导入文件里的记录。请确认已选齐对应的所有分卷。',
    positiveText: '覆盖导入',
    negativeText: '返回',
    onPositiveClick: uploadImportFiles,
  })
}

async function uploadImportFiles() {
  if (importing.value) return
  const appid = importAppid.value
  if (!appid) return
  const form = new FormData()
  form.append('appid', appid)
  form.append('overwrite', String(importOverwrite.value))
  for (const file of importFiles.value) form.append('file', file)

  importing.value = true
  importError.value = ''
  try {
    const result = responsePayload(await axios.post('/api/database/import-csv', form, { timeout: 0 }))
    const details = Object.entries(result).map(([target, counts]) => {
      const label = target === 'group' ? '群' : '好友'
      return `${label}新增 ${counts.added} 条，保留 ${counts.kept} 条，删除 ${counts.deleted} 条`
    })
    msg.success('导入完成 · ' + details.join(' · '))
    importModal.value = false
    const database = currentDatabase.value
    if (database?.appid === appid && database.name === 'data.db' && !database.date) {
      await fetchTables(database.path, selectionVersion)
      const changed = (result.group && tableName.value === 'groups_users') || (result.user && tableName.value === 'members')
      if (dbPath.value === database.path && changed && mode.value === 'table') {
        page.value = 1
        await fetchData()
      }
    }
    await fetchDatabases()
  } catch (error) {
    importError.value = error.normalizedMessage || responseMessage(error.response, '导入失败')
  } finally {
    importing.value = false
  }
}

function enterDir(name) { loadBrowse(browseDir.value ? `${browseDir.value}/${name}` : name) }
function goUp() {
  if (!browseDir.value) return
  const parts = browseDir.value.split('/'); parts.pop()
  loadBrowse(parts.join('/'))
}

async function mountDb(path) {
  mounting.value = true
  try {
    const res = await axios.post('/api/database/mount', { path })
    if (responseOk(res)) { msg.success('挂载成功'); mountModal.value = false; await fetchDatabases() }
    else msg.error(responseMessage(res, '挂载失败'))
  } catch (e) { msg.error(e.normalizedMessage || responseMessage(e.response, '挂载失败')) }
  finally { mounting.value = false }
}

async function unmountDb(path) {
  try {
    const res = await axios.post('/api/database/unmount', { path })
    if (responseOk(res)) {
      msg.success('已卸载')
      if (dbPath.value === path) selectDatabase('')
      await fetchDatabases()
    } else msg.error(responseMessage(res, '卸载失败'))
  } catch (e) { msg.error(e.normalizedMessage || responseMessage(e.response, '卸载失败')) }
}

function getRowKeys(row) { return dataColKeys.value.length ? dataColKeys.value : Object.keys(row || {}).filter(k => !k.startsWith('_')) }
function formatRow(row) {
  const data = {}
  for (const k of getRowKeys(row)) data[k] = row[k] ?? null
  return JSON.stringify(data, null, 2)
}

function fallbackCopyText(text) {
  const el = document.createElement('textarea')
  el.value = text; el.readOnly = true; el.style.cssText = 'position:fixed;top:-1000px;left:-1000px;opacity:0'
  document.body.appendChild(el); el.select()
  const ok = document.execCommand('copy')
  document.body.removeChild(el)
  if (!ok) throw new Error('copy failed')
}

async function copyText(text) {
  if (navigator.clipboard?.writeText && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); return } catch {}
  }
  fallbackCopyText(text)
}

async function copyRow(row) {
  try { await copyText(formatRow(row)); msg.success('已复制该行数据') }
  catch { msg.error('复制失败，请检查浏览器剪贴板权限') }
}

async function copyCell(text) {
  try { await copyText(text); msg.success('已复制该数据') }
  catch { msg.error('复制失败，请检查浏览器剪贴板权限') }
}

function exportCsv() {
  if (!rows.value.length) return
  const keys = getRowKeys(rows.value[0]), header = keys.join(',')
  const body = rows.value.map(r => keys.map(k => { const v = r[k]; if (v == null) return ''; const s = String(v).replace(/"/g, '""'); return s.includes(',') || s.includes('\n') || s.includes('"') ? `"${s}"` : s }).join(',')).join('\n')
  const blob = new Blob(['\uFEFF' + header + '\n' + body], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob), a = document.createElement('a')
  a.href = url; a.download = `${tableName.value || 'query'}_${new Date().toISOString().slice(0, 10)}.csv`; a.click(); URL.revokeObjectURL(url)
}

onMounted(() => {
  fetchDatabases()
  resizeObserver = new ResizeObserver(() => recomputeHeight())
  nextTick(() => {
    if (leftColRef.value) resizeObserver.observe(leftColRef.value)
    recomputeHeight()
  })
  window.addEventListener('resize', recomputeHeight)
})

onUnmounted(() => {
  if (resizeObserver) resizeObserver.disconnect()
  window.removeEventListener('resize', recomputeHeight)
})

watch([rows, tables, () => tableInfo.value, () => total.value], () => nextTick(recomputeHeight))
</script>

<template>
  <div class="database-page">
    <n-spin :show="loading">
      <div class="database-layout">
        <div ref="leftColRef" class="database-sidebar">
          <n-card size="small" title="数据库文件" class="db-panel db-files-panel">
            <template #header-extra>
              <div class="db-file-actions">
                <n-button size="small" secondary aria-label="挂载数据库" @click="openMount">
                  <template #icon><SvgIcon name="server" :size="14" /></template>
                  挂载
                </n-button>
                <n-button size="small" secondary type="primary" aria-label="导入数据" @click="openImport">
                  <template #icon><SvgIcon name="upload" :size="14" /></template>
                  导入
                </n-button>
              </div>
            </template>
            <n-tree class="db-sidebar-list" :data="treeData" :selected-keys="treeSelected" @update:selected-keys="onTreeSelect" block-line selectable />
            <n-empty v-if="!treeData.length && !loading" description="暂无数据库" size="small" class="mt-2" />
          </n-card>
          <n-card v-if="tables.length" size="small" title="数据表" class="db-panel">
            <div class="db-sidebar-list">
              <button v-for="table in tables" :key="table.name" type="button" class="db-table-item"
                :aria-pressed="tableName === table.name" :title="table.name" @click="selectTable(table)">
                <SvgIcon name="list" :size="15" />
                <span class="truncate">{{ table.name }}</span>
                <span class="db-row-count">{{ table.count }}</span>
              </button>
            </div>
          </n-card>
          <n-card v-if="tableInfo" size="small" title="表结构" class="db-panel">
            <div class="db-sidebar-list">
              <div v-for="column in tableInfo.columns" :key="column.name" class="db-schema-row">
                <code>{{ column.name }}</code>
                <span>{{ column.type }}{{ column.pk ? ' PK' : '' }}{{ column.notnull ? ' NOT NULL' : '' }}</span>
              </div>
            </div>
          </n-card>
        </div>
        <div class="database-main">
          <n-card size="small" class="db-panel db-query-panel">
            <template #header>
              <div class="db-query-heading">
                <SvgIcon name="search" :size="17" />
                <span>查询</span>
              </div>
            </template>
            <template #header-extra>
              <span v-if="currentDatabase" class="db-current-file truncate" :title="currentDatabase.name">{{ currentDatabase.name }}</span>
            </template>
            <div class="db-search-row">
              <select v-model="searchTable" aria-label="选择搜索数据表" class="db-filter-select" :disabled="!dbPath" @change="searchColumn = ''">
                <option value="">全部数据表</option>
                <option v-for="table in tables" :key="table.name" :value="table.name">{{ table.name }}</option>
              </select>
              <select v-model="searchColumn" aria-label="选择搜索列" class="db-filter-select" :disabled="!searchTable">
                <option value="">{{ searchTable ? '全部列' : '先选择数据表' }}</option>
                <option v-for="column in searchColumnOptions" :key="column.name" :value="column.name">{{ column.name }}</option>
              </select>
              <n-input v-model:value="searchKw" placeholder="输入关键词" :input-props="{ 'aria-label': '搜索关键词' }" class="db-search-input" :disabled="!dbPath" clearable @keydown.enter="runSearch">
                <template #prefix><SvgIcon name="search" :size="14" style="color:var(--text3)" /></template>
              </n-input>
              <n-button type="primary" class="db-query-btn" @click="runSearch" :loading="searching" :disabled="!dbPath || !searchKw.trim()">{{ searchTable ? '搜索当前表' : '全库搜索' }}</n-button>
            </div>
            <div class="db-sql">
              <div class="db-query-row">
                <n-input v-model:value="sql" type="textarea" placeholder="输入 SQL 语句" :disabled="!dbPath" :autosize="{ minRows: 1, maxRows: 4 }" class="flex-1 font-mono text-sm" @keydown.ctrl.enter="execSql" />
                <n-button secondary class="db-query-btn" @click="execSql" :loading="querying" :disabled="!dbPath || !sql.trim()">执行 SQL</n-button>
              </div>
              <div class="db-query-hint">Ctrl + Enter 执行 SQL · 查询结果最多显示 1,000 行</div>
            </div>
          </n-card>
          <template v-if="mode === 'search'">
            <n-spin :show="searching">
              <div class="space-y-3">
                <n-card v-for="g in searchResults" :key="g.table" size="small" class="db-panel">
                  <template #header>
                    <span class="text-sm">{{ g.table }} <span style="color:var(--text3)">(匹配 {{ g.total }} 行{{ g.total > g.data.length ? `, 显示前 ${g.data.length} 行` : '' }})</span></span>
                  </template>
                  <div class="overflow-x-auto">
                    <n-data-table class="db-data-table" :columns="searchCols(g.columns)" :data="g.data" :bordered="false" :single-line="false" size="small" :max-height="360" :row-key="r => r._rowid" striped />
                  </div>
                </n-card>
                <n-empty v-if="!searchResults.length && !searching" description="没有找到匹配的数据" class="ui-card db-empty" />
              </div>
            </n-spin>
          </template>
          <n-card v-if="mode !== 'search' && (rows.length || querying)" size="small" class="db-panel">
            <template #header>
              <div class="flex items-center justify-between">
                <span class="text-sm">{{ mode === 'sql' ? 'SQL 查询结果' : tableName || '数据' }} <span v-if="total > 0" style="color:var(--text3)"> ({{ total }} 行)</span></span>
                <div class="flex gap-2">
                  <n-button v-if="checkedRows.length" size="tiny" type="error" @click="deleteSelected" :loading="deleting"> 删除选中 ({{ checkedRows.length }}) </n-button>
                  <n-button v-if="rows.length" size="tiny" quaternary @click="exportCsv">导出 CSV</n-button>
                </div>
              </div>
            </template>
            <n-spin :show="querying">
              <div v-if="mode === 'sql' && sqlTruncated" role="status" class="mb-3 text-sm" style="color:var(--text2)">结果已截断：仅显示和导出前 1000 行，实际结果更多。请缩小查询范围或使用 LIMIT / OFFSET 分批查询。</div>
              <div ref="tableWrapRef" class="overflow-x-auto">
                <n-data-table class="db-data-table" :columns="cols" :data="rows" :bordered="false" :single-line="false" size="small" :max-height="tableMaxHeight" :scroll-x="scrollX" :row-key="r => r._rowid" :checked-row-keys="checkedRows" @update:checked-row-keys="k => checkedRows = k" striped />
              </div>
              <div v-if="mode === 'table' && total > PAGE" class="flex justify-center mt-3">
                <n-pagination v-model:page="page" :page-count="Math.ceil(total / PAGE)" :page-size="PAGE" size="small" @update:page="onPageChange" />
              </div>
            </n-spin>
          </n-card>
          <n-empty v-if="mode !== 'search' && !rows.length && !querying && dbPath" :description="tableInfo ? '此表暂无数据' : '选择数据表查看记录，或使用上方的查询工具'" class="ui-card db-empty" />
          <n-empty v-if="!dbPath && !loading" description="选择数据库文件开始浏览" class="ui-card db-empty" />
        </div>
      </div>
    </n-spin>
    <n-modal v-model:show="mountModal" preset="card" title="挂载数据库" style="width: min(560px, 92vw)" :style="{ background: 'var(--bg2)' }">
      <div class="text-xs mb-2" style="color:var(--text3)">浏览框架目录, 选择要挂载的 SQLite 数据库文件 (.db / .sqlite / .sqlite3 等)</div>
      <div class="flex items-center gap-2 mb-2">
        <n-button size="tiny" quaternary :disabled="!browseDir" @click="goUp">上级目录</n-button>
        <span class="text-xs font-mono truncate" style="color:var(--text2)">/{{ browseDir }}</span>
      </div>
      <n-spin :show="browsing">
        <div class="space-y-1" style="max-height: 50vh; overflow-y: auto">
          <div v-for="item in browseItems" :key="item.name" class="flex items-center justify-between px-2 py-1.5 rounded text-sm transition-colors"
            :class="item.type === 'dir' ? 'cursor-pointer' : ''" style="color: var(--text1)"
            @click="item.type === 'dir' && enterDir(item.name)">
            <span class="truncate">{{ item.type === 'dir' ? '📁' : '🗄️' }} {{ item.name }}</span>
            <div v-if="item.type === 'db'" class="flex items-center gap-2">
              <n-tag size="tiny" round :bordered="false">{{ formatFileSize(item.size) }}</n-tag>
              <n-button size="tiny" type="primary" secondary :loading="mounting" @click.stop="mountDb(item.path)">挂载</n-button>
            </div>
          </div>
          <n-empty v-if="!browseItems.length && !browsing" description="此目录下没有文件夹或 SQLite 数据库文件" size="small" class="py-4" />
        </div>
      </n-spin>
    </n-modal>
    <n-modal v-model:show="importModal" preset="card" title="导入数据" class="db-import-modal" :style="importModalStyle"
      :content-style="{ minHeight: '0', overflow: 'auto' }"
      :closable="!importing" :mask-closable="!importing" :close-on-esc="!importing">
      <div class="db-import-shell">
        <div class="db-import-guidance" role="note">
          <SvgIcon name="information-circle" :size="20" />
          <p>在 QQ 开放平台「运营数据」导出用户或群数据后，可直接上传 ZIP，也可以上传 CSV。系统会根据 CSV 表头识别群或好友。</p>
        </div>
        <form class="db-import-form" @submit.prevent="requestImport">
          <label>
            导入机器人
            <select v-model="importAppid" class="db-filter-select" :disabled="importing" required>
              <option value="" disabled>选择写入 data.db 的机器人</option>
              <option v-for="bot in app.bots" :key="bot.appid" :value="bot.appid">
                {{ bot.name === bot.appid ? bot.name : `${bot.name}（${bot.appid}）` }}
              </option>
            </select>
          </label>
          <p v-if="!app.bots.length" class="db-import-note">请先在框架配置中添加机器人。</p>
          <label class="db-import-overwrite">
            <input v-model="importOverwrite" type="checkbox" :disabled="importing" />
            覆盖已有群或好友数据
          </label>
          <div v-if="importOverwrite" class="db-import-note">保留重合记录，删除目标表中未出现在本次导入文件里的记录。</div>
          <label>
            上传 CSV 或 ZIP
            <input class="db-import-file" type="file" multiple :disabled="importing" required @change="selectImportFiles" />
            <span class="db-import-note">可以一次上传群和好友数据，也可以选择多个分卷。</span>
          </label>
          <p v-if="importError" class="db-import-error" role="alert">{{ importError }}</p>
          <div class="db-import-actions">
            <n-button :disabled="importing" @click="importModal = false">取消</n-button>
            <n-button attr-type="submit" type="primary" :loading="importing" :disabled="!importAppid || !importFiles.length">
              {{ importing ? '导入中' : '导入' }}
            </n-button>
          </div>
        </form>
      </div>
    </n-modal>
  </div>
</template>

<style scoped>
.database-page { width: 100%; }
.database-layout {
  display: grid;
  grid-template-columns: 248px minmax(0, 1fr);
  align-items: start;
  gap: 16px;
}
.database-sidebar,
.database-main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}
:deep(.n-card) {
  border-radius: var(--radius) !important;
  box-shadow: var(--shadow-sm);
}
.db-panel { background: var(--bg2); border: 1px solid var(--border); }
.db-files-panel :deep(.n-card-header__main) { font-size: 14px; white-space: nowrap; }
.db-file-actions { display: flex; align-items: center; gap: 4px; }
.db-file-actions :deep(.n-button) { padding-inline: 5px; }
.db-import-shell { display: grid; gap: 18px; }
.db-import-guidance { display: flex; align-items: flex-start; gap: 12px; padding: 16px 18px; border: 1px solid color-mix(in srgb, var(--accent) 18%, var(--border)); border-radius: var(--radius); background: color-mix(in srgb, var(--accent) 6%, var(--bg2)); color: var(--text2); }
.db-import-guidance .svg-icon { flex: 0 0 auto; color: var(--accent); }
.db-import-guidance p { margin: 0; line-height: 1.7; }
.db-import-form { display: grid; gap: 14px; }
.db-import-form label { display: grid; gap: 6px; color: var(--text); font-size: 13px; }
.db-import-form .db-import-overwrite { display: flex; align-items: center; gap: 7px; }
.db-import-overwrite input { margin: 0; accent-color: var(--accent); }
.db-import-file {
  width: 100%;
  box-sizing: border-box;
  padding: 6px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg2);
  font: inherit;
}
.db-import-file::file-selector-button {
  margin-right: 8px;
  padding: 5px 10px;
  border: 0;
  border-radius: 6px;
  background: var(--accent-soft);
  color: var(--accent);
  font: inherit;
  cursor: pointer;
}
.db-import-note { margin: 0; color: var(--text2); font-size: 12px; }
.db-import-error { margin: 0; color: var(--danger); }
.db-import-actions { display: flex; justify-content: flex-end; gap: 8px; }
.db-sidebar-list {
  max-height: min(38vh, 360px);
  overflow: auto;
}
:deep(.db-sidebar-list .n-tree-node-switcher--hide) {
  width: 0 !important;
  min-width: 0 !important;
  overflow: hidden;
}
:deep(.db-tree-size) {
  color: var(--text3);
  font-size: 11px;
  white-space: nowrap;
}
.db-table-item {
  display: flex;
  width: 100%;
  align-items: center;
  gap: 8px;
  padding: 7px 8px;
  border: 0;
  border-radius: var(--radius-sm);
  color: var(--text2);
  background: transparent;
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.db-table-item:hover { background: var(--bg3); }
.db-table-item[aria-pressed="true"] { color: var(--accent); background: var(--accent-soft); }
.db-row-count {
  margin-left: auto;
  color: var(--text3);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.db-schema-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 2px 8px;
  padding: 5px 0;
  color: var(--text3);
  font-size: 11px;
}
.db-schema-row + .db-schema-row { border-top: 1px solid var(--border); }
.db-schema-row code { color: var(--text); font-size: 12px; overflow-wrap: anywhere; }
.db-query-heading { display: flex; align-items: center; gap: 7px; }
.db-query-heading .svg-icon { color: var(--accent); }
.db-current-file { max-width: min(38vw, 300px); color: var(--text3); font-size: 12px; }
.db-query-panel { container-type: inline-size; }
.db-search-row {
  display: grid;
  grid-template-columns: minmax(108px, 152px) minmax(108px, 152px) minmax(100px, 1fr) auto;
  align-items: center;
  gap: 8px;
}
.db-filter-select {
  width: 100%;
  min-width: 0;
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg2);
  color: var(--text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.db-filter-select:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.db-filter-select:disabled { background: var(--bg3); color: var(--text3); cursor: default; }
.db-search-input { min-width: 0; }
.db-sql {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
}
.db-query-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}
.db-query-btn {
  width: 104px;
  flex-shrink: 0;
}
.db-query-hint {
  margin-top: 8px;
  font-size: 12px;
  color: var(--text3);
}
.db-empty { padding: 32px 16px; }
.db-cell-text {
  display: block;
  width: 100%;
  max-width: 100%;
  overflow: hidden;
  line-height: 20px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.db-cell-trigger {
  display: flex;
  align-items: center;
  width: 100%;
  min-width: 0;
  height: 22px;
  cursor: default;
}

.db-cell-null {
  color: var(--text3);
  font-style: italic;
}

:deep(.db-data-table .n-data-table-td) {
  height: 34px;
  max-height: 34px;
  overflow: hidden;
  white-space: nowrap;
  vertical-align: middle;
}

:deep(.db-data-table .n-data-table-tr) {
  height: 34px;
}

:deep(.db-data-table .n-data-table-td__ellipsis) {
  max-width: 100%;
  line-height: 20px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

:global(.db-popover-content) {
  min-width: 220px;
}

:global(.db-popover-actions) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

:global(.db-popover-title) {
  color: var(--text2);
  font-size: 12px;
  font-weight: 600;
}

:global(.db-popover-text) {
  margin: 0;
  font-family: inherit;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

@media (min-width: 768px) and (max-width: 1120px) {
  .database-layout { grid-template-columns: 216px minmax(0, 1fr); }
  .db-files-panel :deep(.n-card-header) { padding-inline: 9px; }
}

@media (max-width: 767px) {
  .database-layout { grid-template-columns: minmax(0, 1fr); }
}

@container (max-width: 495px) {
  .db-search-row { grid-template-columns: minmax(0, 1fr) minmax(104px, 1fr); }
  .db-search-row .db-query-btn { justify-self: end; }
}
</style>
