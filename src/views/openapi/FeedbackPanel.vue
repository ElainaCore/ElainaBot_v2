<script>
import FeedbackFilters from './FeedbackFilters.vue'
import PanelDialog from './PanelDialog.vue'
import { Transition, computed, h, onMounted, onUnmounted, ref, watch } from 'vue'

const PAGE_SIZE = 20;
const TYPE_LABELS = { 1: '问题反馈', 2: '功能建议' };
const STATUS_LABELS = { 0: '未处理', 1: '已处理', 2: '暂不处理' };
const STATUS_CLASS = { 0: 'is-pending', 1: 'is-done', 2: 'is-deferred' };
const STATUS_ORDER = [0, 1, 2];
const CHECK_ICON = ['M20 6 9 17l-5-5'];
const CARET_ICON = ['M6 9l6 6 6-6'];
const STATUS_ICONS = {
  0: ['M12 7v5l3 2', 'M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9z'],
  1: ['M22 11.1V12a10 10 0 1 1-5.93-9.14', 'M22 4 12 14l-3-3'],
  2: ['M8 12h8', 'M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9z'],
};

/* ==================== 工具函数 ==================== */

const pad2 = (value) => (value < 10 ? `0${value}` : String(value));

function formatTime(seconds, withSeconds) {
  const value = Number(seconds) || 0;
  if (!value) return '时间未知';
  const date = new Date(value * 1000);
  const base = `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
  if (!withSeconds) return base;
  return `${base} ${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

function clockLabel() {
  const date = new Date();
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

function defaultDates() {
  const end = new Date();
  const start = new Date(end.getFullYear(),end.getMonth()-1,Math.min(end.getDate(), new Date(end.getFullYear(),end.getMonth(),0).getDate()));
  return { start_time:start.getTime()/1000, end_time:end.setHours(23,59,59,0)/1000 };
}

/** 收集反馈截图：images[] 与 chat_record_image 都可能是图片来源 */
function collectImages(raw) {
  const urls = [];
  const push = (candidate) => {
    if (typeof candidate === 'string') {
      if (candidate.trim()) urls.push(candidate.trim());
      return;
    }
    if (candidate && typeof candidate === 'object') {
      const url = candidate.url || candidate.image || candidate.src || candidate.uri;
      if (typeof url === 'string' && url.trim()) urls.push(url.trim());
    }
  };
  if (Array.isArray(raw && raw.images)) raw.images.forEach(push);
  push(raw && raw.chat_record_image);
  return [...new Set(urls)];
}

function normalizeItem(raw) {
  const item = raw && typeof raw === 'object' ? raw : {};
  const status = Number(item.status);
  return {
    id: String(item.id || ''),
    read: Number(item.is_read) === 1,
    type: Number(item.feedback_type) || 1,
    issueTypes: Array.isArray(item.issue_types) ? item.issue_types.filter(Boolean).map(String) : [],
    description: String(item.description || '').replaceAll('\\n', '\n').trim(),
    images: collectImages(item),
    status: Number.isFinite(status) ? status : 0,
    createTime: Number(item.create_time) || 0,
    openid: String(item.user_openid || ''),
  };
}

/** 反馈类型列：优先展示问题分类，无分类时回退到反馈类型 */
function typeText(item) {
  if (item.issueTypes.length) return item.issueTypes.join('、');
  return TYPE_LABELS[item.type] || '用户反馈';
}

function icon(paths, size, extra) {
  return h(
    'svg',
    Object.assign(
      {
        width: size || 14,
        height: size || 14,
        viewBox: '0 0 24 24',
        fill: 'none',
        stroke: 'currentColor',
        'stroke-width': 1.8,
        'stroke-linecap': 'round',
        'stroke-linejoin': 'round',
        'aria-hidden': 'true',
      },
      extra || {},
    ),
    paths.map((d) => h('path', { d })),
  );
}

/* ==================== 组件 ==================== */

export default {
  name: 'FeedbackPanel',
  props: {
    appid: { type: [String, Number], default: '' },
    request: { type: Function, required: true },
    unread: Number,
  },
  emits: ['toast','read'],
  setup(props, { emit }) {
    const loading = ref(false);
    const error = ref('');
    const items = ref([]);
    const total = ref(0);
    const page = ref(1);
    const filters = ref(defaultDates());
    const issues = ref([]);
    const deleting = ref(false);
    const marking = ref(false);
    const selected = ref([]);
    const pending = ref({});
    const busy = ref(false);
    const refreshedAt = ref('');
    const modalId = ref('');
    const statusMenuId = ref('');
    const previewUrl = ref('');
    const previewZoom = ref(1);

    let seq = 0;

    const pages = computed(() => Math.max(1, Math.ceil((Number(total.value) || 0) / PAGE_SIZE)));
    const selectedSet = computed(() => new Set(selected.value));
    const allSelected = computed(
      () => items.value.length > 0 && items.value.every((item) => selectedSet.value.has(item.id)),
    );
    const modalItem = computed(() => items.value.find((item) => item.id === modalId.value) || null);
    const toast = (message) => emit('toast', message);

    /* ---------- 图片预览 ---------- */

    // 100% 为最大缩放，此时图片宽度与展示区域宽度一致；只能继续缩小
    const PREVIEW_MIN_ZOOM = 0.2;
    const PREVIEW_MAX_ZOOM = 1;
    const ZOOM_ICON_PLUS = ['M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16z', 'M21 21l-4.3-4.3', 'M11 8v6', 'M8 11h6'];
    const ZOOM_ICON_MINUS = ['M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16z', 'M21 21l-4.3-4.3', 'M8 11h6'];

    const clampZoom = (value) => Math.min(PREVIEW_MAX_ZOOM, Math.max(PREVIEW_MIN_ZOOM, value));

    function openPreview(url) {
      previewUrl.value = url;
      previewZoom.value = 1;
    }

    function closePreview() {
      previewUrl.value = '';
      previewZoom.value = 1;
    }

    function applyZoom(next) {
      previewZoom.value = clampZoom(next);
    }

    const zoomIn = () => applyZoom(previewZoom.value * 1.25);
    const zoomOut = () => applyZoom(previewZoom.value / 1.25);
    const resetZoom = () => {
      previewZoom.value = 1;
    };
    const toggleZoom = () => (previewZoom.value < PREVIEW_MAX_ZOOM ? resetZoom() : applyZoom(0.5));

    function onPreviewWheel(event) {
      if (!previewUrl.value) return;
      event.preventDefault();
      applyZoom(previewZoom.value * (event.deltaY < 0 ? 1.1 : 1 / 1.1));
    }

    async function load(resetPage) {
      const mine = ++seq;
      if (resetPage) {
        page.value = 1;
      }
      selected.value = [];
      statusMenuId.value = '';
      const appid = Number(props.appid);
      if (!appid) {
        items.value = [];
        total.value = 0;
        loading.value = false;
        error.value = '缺少机器人 AppID';
        return;
      }
      loading.value = true;
      error.value = '';
      try {
        const payload = {
          bot_appid: appid,
          ...filters.value,
          page: page.value,
          page_size: PAGE_SIZE,
        };
        const res = await props.request('/cgi-bin/v2/feedback/list', payload);
        if (mine !== seq) return;
        items.value = (Array.isArray(res && res.list) ? res.list : []).map(normalizeItem);
        if (Array.isArray(res.issue_types) && res.issue_types.length) issues.value=res.issue_types;
        total.value = Number((res && res.total) || 0);
        if (page.value > pages.value) {
          page.value = pages.value;
          await load(false);
          return;
        }
        refreshedAt.value = clockLabel();
      } catch (e) {
        if (mine !== seq) return;
        items.value = [];
        total.value = 0;
        error.value = (e && e.message) || '加载用户反馈失败';
      } finally {
        if (mine === seq) loading.value = false;
      }
    }

    async function markRead(ids) {
      if (marking.value || (ids.length && !items.value.some(i=>ids.includes(i.id) && !i.read))) return;
      marking.value = true;
      const appid = Number(props.appid);
      try {
        await props.request('/cgi-bin/v2/feedback/read',{ bot_appid:appid, feedback_ids:ids });
        if (Number(props.appid)!==appid) return;
        let count = 0;
        for (const item of items.value) {
          if (!item.read && (!ids.length || ids.includes(item.id))) { item.read=true; count++; }
        }
        emit('read',ids.length ? count : props.unread);
      } catch (e) { toast(e.message || '标记已读失败，请重试'); }
      finally { marking.value = false; }
    }

    async function exportSelected() {
      if (!selected.value.length || busy.value) return;
      busy.value = true;
      try {
        const result = await props.request('/cgi-bin/v2/feedback/export',{bot_appid:Number(props.appid),ids:selected.value.slice()});
        const encoded = typeof result.data === 'string' ? result.data : result.data?.data;
        if (!encoded) throw new Error('未获取到导出文件');
        const bytes = Uint8Array.from(atob(encoded),ch=>ch.charCodeAt(0));
        const file = new Blob([bytes],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
        const a = document.createElement('a');
        a.href = URL.createObjectURL(file);
        a.download = '问题反馈-' + formatTime(Date.now()/1000,false) + '.xlsx';
        a.click();
        setTimeout(()=>URL.revokeObjectURL(a.href),1000);
      } catch (e) { toast(e.message || '导出失败'); }
      finally { busy.value=false; }
    }

    async function applyStatus(ids, status) {
      const targets = (Array.isArray(ids) ? ids : []).filter(Boolean);
      if (!targets.length || busy.value || loading.value) return;
      if (status !== 3 && targets.length > 1 && !window.confirm(`确认将选中的 ${targets.length} 条反馈标记为「${STATUS_LABELS[status]}」？`)) {
        return;
      }
      const appid = Number(props.appid);
      if (!appid) {
        toast('缺少机器人 AppID');
        return;
      }
      busy.value = true;
      pending.value = Object.fromEntries(targets.map((id) => [id, true]));
      try {
        const res = await props.request('/cgi-bin/v2/feedback/modify', {
          bot_appid: appid,
          ids: targets,
          target_status: status,
        });
        if (Number(props.appid) !== appid) return;
        const raw = res ? Number(res.success_count) : NaN;
        const count = Number.isFinite(raw) ? Math.max(0, Math.min(targets.length, raw)) : null;
        if (status === 3) {
          const removed = items.value.filter(i=>!i.read && targets.includes(i.id)).length;
          if (count===targets.length) emit('read',removed);
          deleting.value=false;
          await load(false);
          toast(count===null ? '已提交删除请求' : '已删除 ' + count + ' 条反馈');
          return;
        }
        if (count===targets.length) await markRead(targets);
        // The count cannot identify which feedback changed. Reload the actual statuses.
        await load(false);
        if (!modalItem.value) modalId.value = '';
        toast(
          count === null
            ? '处理状态请求已提交，请以刷新后的列表为准'
            : count === 0
              ? '处理状态未发生变化，请重试'
              : count < targets.length
                ? `已将 ${count} 条反馈标记为「${STATUS_LABELS[status]}」，其余反馈未更新`
                : `已将 ${count} 条反馈标记为「${STATUS_LABELS[status]}」`,
        );
      } catch (e) {
        toast((e && e.message) || '修改处理状态失败，请重试');
      } finally {
        busy.value = false;
        pending.value = {};
      }
    }

    function go(target) {
      const next = Math.min(Math.max(1, Number(target) || 1), pages.value);
      if (next === page.value) return;
      page.value = next;
      selected.value = [];
      load(false);
    }

    function toggleSelect(id, checked) {
      const set = new Set(selected.value);
      if (checked) set.add(id);
      else set.delete(id);
      selected.value = [...set];
    }

    const selectPage = () => {
      selected.value = items.value.map((item) => item.id);
    };
    const clearSelected = () => {
      selected.value = [];
    };
    const openDetail = (item) => {
      modalId.value = item.id;
      if (!item.read) markRead([item.id]);
    };
    const closeDetail = () => {
      modalId.value = '';
      closePreview();
    };

    /* ---------- 通用渲染片段 ---------- */

    const toggleStatusMenu = (id) => {
      statusMenuId.value = statusMenuId.value === id ? '' : id;
    };
    const closeStatusMenu = () => {
      statusMenuId.value = '';
    };

    function renderStatusMenu(item, placement) {
      return h(
        'div',
        {
          class: ['fbp-menu', placement === 'up' ? 'is-up' : 'is-down'],
          role: 'menu',
          'aria-label': '处理状态',
        },
        STATUS_ORDER.map((status) => {
          const current = item.status === status;
          return h(
            'button',
            {
              type: 'button',
              role: 'menuitemradio',
              'aria-checked': current ? 'true' : 'false',
              class: ['fbp-menu-item', { 'is-current': current }],
              disabled: busy.value || loading.value,
              title: `将处理状态修改为「${STATUS_LABELS[status]}」`,
              onClick: (e) => {
                e.stopPropagation();
                closeStatusMenu();
                if (current) return;
                applyStatus([item.id], status);
              },
            },
            [
              icon(STATUS_ICONS[status] || STATUS_ICONS[2], 14, { class: 'fbp-menu-icon' }),
              h('span', { class: 'fbp-menu-label' }, STATUS_LABELS[status]),
              current ? icon(CHECK_ICON, 14, { class: 'fbp-menu-check' }) : null,
            ],
          );
        }),
      );
    }

    function renderStatusCell(item, index) {
      const open = statusMenuId.value === item.id;
      // 靠底部的行向上展开，避免菜单被容器裁掉
      const placement = index >= items.value.length - 2 ? 'up' : 'down';
      return h(
        'div',
        { class: 'fbp-cell-status', role: 'cell', onClick: (e) => e.stopPropagation() },
        [
          h('div', { class: ['fbp-status-wrap', { 'is-open': open }] }, [
          h(
            'button',
            {
              type: 'button',
              class: ['fbp-pill', STATUS_CLASS[item.status] || 'is-deferred', { 'is-open': open }],
              'aria-haspopup': 'menu',
              'aria-expanded': open ? 'true' : 'false',
              title: '点击修改处理状态',
              onClick: (e) => {
                e.stopPropagation();
                toggleStatusMenu(item.id);
              },
              onKeydown: (e) => {
                if (e.key === 'Escape' && open) {
                  e.stopPropagation();
                  closeStatusMenu();
                }
              },
            },
            [
              icon(STATUS_ICONS[item.status] || STATUS_ICONS[2], 13),
              h('span', null, STATUS_LABELS[item.status] || `状态 ${item.status}`),
              icon(CARET_ICON, 11, { class: 'fbp-pill-caret' }),
            ],
          ),
          h(
            Transition,
            { name: 'fbp-pop' },
            { default: () => (open ? renderStatusMenu(item, placement) : null) },
          ),
          ]),
        ],
      );
    }

    /* ---------- 头部 / 筛选 ---------- */

    function renderFilters() {
      return h(FeedbackFilters, { issues:issues.value, onChange:value=>{
        filters.value=value;
        load(true);
      } });
    }

    function renderBatchBar() {
      const count = selected.value.length;
      if (!count) return null;
      return h('div', { class: 'fbp-batch', role:'toolbar', 'aria-label':'批量操作' }, [
        h('span', { class: 'fbp-batch-count' }, `已选择 ${count} 条`),
        h('button', { class:'fbp-act', disabled:busy.value, onClick:clearSelected },'全部取消'),
        h('div', { class: 'fbp-batch-actions', role: 'group', 'aria-label': '批量修改处理状态' }, [
          h('span', { class: 'fbp-batch-label' }, '标记为'),
          ...STATUS_ORDER.map((status) => {
            return h(
              'button',
              {
                type: 'button',
                class: 'fbp-act',
                disabled: loading.value || busy.value,
                title: `将选中的反馈标记为「${STATUS_LABELS[status]}」`,
                onClick: () => applyStatus(selected.value.slice(), status),
              },
              STATUS_LABELS[status],
            );
          }),
          h('button', { class:'fbp-act', disabled:busy.value, onClick:exportSelected },'导出数据'),
          h('button', { class:'fbp-act', disabled:busy.value, onClick:()=>{deleting.value=true} },'删除'),
        ]),
      ]);
    }

    /* ---------- 列表 ---------- */

    function renderThead() {
      return h('div', { class: 'fbp-thead', role: 'row' }, [
        h(
          'label',
          { class: 'fbp-cell-check' },
          h('input', {
            type: 'checkbox',
            class: 'fbp-check',
            'aria-label': '全选本页',
            checked: allSelected.value,
            disabled: !items.value.length || loading.value || busy.value,
            onChange: (e) => (e.target.checked ? selectPage() : clearSelected()),
          }),
        ),
        h('span', { class: 'fbp-cell-content', role: 'columnheader' }, '反馈内容'),
        h('span', { class: 'fbp-cell-type', role: 'columnheader' }, '反馈类型'),
        h('span', { class: 'fbp-cell-status', role: 'columnheader' }, '处理状态'),
        h('span', { class: 'fbp-cell-time', role: 'columnheader' }, '反馈时间'),
      ]);
    }

    function renderRow(item, index) {
      const hasShots = item.images.length > 0;
      return h(
        'div',
        {
          key: item.id,
          class: ['fbp-row', { 'is-active': modalId.value === item.id }],
          role: 'row',
          tabindex: '0',
          'aria-label': `查看反馈详情：${item.description || typeText(item)}`,
          onClick: () => openDetail(item),
          onKeydown: (e) => {
            if (e.target !== e.currentTarget) return;
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              openDetail(item);
            }
          },
        },
        [
          h(
            'label',
            { class: 'fbp-cell-check', onClick: (e) => e.stopPropagation() },
            h('input', {
              type: 'checkbox',
              class: 'fbp-check',
              'aria-label': '选择该反馈',
              checked: selectedSet.value.has(item.id),
              disabled: busy.value,
              onChange: (e) => toggleSelect(item.id, e.target.checked),
            }),
          ),
          h('div', { class: 'fbp-cell-content', role: 'cell' }, [
            !item.read ? h('i',{class:'fbp-dot','aria-label':'未读'}) : null,
            h('span', { class: 'fbp-row-text' }, item.description || typeText(item)),
            hasShots
              ? icon(['M21 11.5a8.4 8.4 0 0 1-9 8.4 8.9 8.9 0 0 1-3.8-.9L3 21l1.9-3.7A8.4 8.4 0 0 1 3 11.5a8.4 8.4 0 0 1 9-8.4 8.4 8.4 0 0 1 9 8.4z'], 13, { class: 'fbp-row-flag' })
              : null,
          ]),
          h('span', { class: 'fbp-cell-type', role: 'cell' }, typeText(item)),
          renderStatusCell(item, index),
          h('span', { class: 'fbp-cell-time', role: 'cell' }, formatTime(item.createTime)),
        ],
      );
    }

    function renderList() {
      if (error.value) {
        return h('div', { class: 'fbp-state is-error' }, [
          h('span', { class: 'fbp-state-title' }, error.value),
          h(
            'button',
            { type: 'button', class: 'btn ghost small', disabled: loading.value, onClick: () => load(false) },
            '重新加载',
          ),
        ]);
      }
      if (loading.value && !items.value.length) {
        return h('div', { class: 'fbp-state' }, [h('span', { class: 'fbp-state-title' }, '加载中…')]);
      }
      if (!items.value.length) {
        return h('div', { class: 'fbp-state is-empty' }, [
          h('span', { class: 'fbp-state-title' }, '暂无用户反馈'),
          h('span', { class: 'fbp-state-sub' }, '用户可在机器人资料页提交问题反馈与功能建议，收到后会展示在这里。'),
        ]);
      }
      return h('div', { class: ['fbp-table', { 'is-loading': loading.value }], role: 'table', 'aria-label': '用户反馈列表' }, [
        renderThead(),
        ...items.value.map((item, index) => renderRow(item, index)),
      ]);
    }

    /* ---------- 分页 ---------- */

    function renderPager() {
      const numbers = [];
      const last = pages.value;
      const start = Math.max(1, Math.min(page.value - 2, last - 4));
      for (let index = start; index <= Math.min(last, start + 4); index += 1) numbers.push(index);
      return h('div', { class: 'fbp-foot' }, [
        h('span', { class: 'fbp-foot-total' }, `共 ${total.value} 条反馈`),
        h('div', { class: 'fbp-pager', role: 'navigation', 'aria-label': '分页' }, [
          h(
            'button',
            {
              type: 'button',
              class: 'fbp-page-arrow',
              'aria-label': '上一页',
              disabled: page.value <= 1 || loading.value || busy.value,
              onClick: () => go(page.value - 1),
            },
            icon(['M15 18l-6-6 6-6'], 15),
          ),
          ...numbers.map((number) =>
            h(
              'button',
              {
                type: 'button',
                class: ['fbp-page-num', { 'is-active': number === page.value }],
                'aria-current': number === page.value ? 'page' : undefined,
                disabled: loading.value || busy.value,
                onClick: () => go(number),
              },
              String(number),
            ),
          ),
          h(
            'button',
            {
              type: 'button',
              class: 'fbp-page-arrow',
              'aria-label': '下一页',
              disabled: page.value >= pages.value || loading.value || busy.value,
              onClick: () => go(page.value + 1),
            },
            icon(['M9 18l6-6-6-6'], 15),
          ),
        ]),
      ]);
    }

    /* ---------- 详情弹窗 ---------- */

    function renderDetailField(label, value) {
      return h('div', { class: 'fbp-detail-field' }, [
        h('span', { class: 'fbp-detail-label' }, label),
        h('span', { class: 'fbp-detail-value' }, value || '—'),
      ]);
    }

    function renderDetail() {
      const item = modalItem.value;
      if (!item) return null;
      const shots = item.images.map((url, index) =>
        h(
          'button',
          {
            type: 'button',
            class: 'fbp-detail-shot',
            title: '查看大图',
            'aria-label': `查看第 ${index + 1} 张对话截图`,
            onClick: (e) => {
              e.stopPropagation();
              openPreview(url);
            },
          },
          h('img', { src: url, alt: `对话信息截图 ${index + 1}`, loading: 'lazy' }),
        ),
      );

      return h(
        'div',
        {
          class: 'fbp-modal-mask',
          onClick: (e) => {
            if (e.target === e.currentTarget) closeDetail();
          },
        },
        [
          h('section', { class: 'fbp-modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': '反馈详情' }, [
            h('header', { class: 'fbp-modal-head' }, [
              h('h3', { class: 'fbp-modal-title' }, '反馈详情'),
              h(
                'button',
                { type: 'button', class: 'fbp-modal-close', 'aria-label': '关闭', onClick: closeDetail },
                icon(['M18 6 6 18', 'M6 6l12 12'], 18),
              ),
            ]),
            h('div', { class: 'fbp-detail' }, [
              h('div', { class: 'fbp-detail-grid' }, [
                renderDetailField('用户 OpenID', item.openid),
                renderDetailField('反馈类型', typeText(item)),
                renderDetailField('反馈时间', formatTime(item.createTime, true)),
                renderDetailField('处理状态', STATUS_LABELS[item.status] || `状态 ${item.status}`),
              ]),
              h('div', { class: 'fbp-detail-block' }, [
                h('h4', { class: 'fbp-detail-title' }, '反馈内容'),
                h('p', { class: 'fbp-detail-text' }, item.description || '用户未填写文字描述'),
              ]),
              item.images.length
                ? h('div', { class: 'fbp-detail-block' }, [
                    h('h4', { class: 'fbp-detail-title' }, '对话信息'),
                    h('div', { class: 'fbp-detail-shots' }, shots),
                  ])
                : null,
            ]),
            h('footer', { class: 'fbp-modal-foot' }, [
              h('span', { class: 'fbp-modal-foot-label' }, '修改处理状态'),
              h(
                'div',
                { class: 'fbp-modal-actions', role: 'group', 'aria-label': '修改处理状态' },
                STATUS_ORDER.map((status) => {
                  const current = item.status === status;
                  return h(
                    'button',
                    {
                      type: 'button',
                      class: ['fbp-act', { 'is-current': current }],
                      disabled: current || loading.value || busy.value || Boolean(pending.value[item.id]),
                      title: current
                          ? '当前处理状态'
                          : `将处理状态修改为「${STATUS_LABELS[status]}」`,
                      onClick: () => applyStatus([item.id], status),
                    },
                    STATUS_LABELS[status],
                  );
                }),
              ),
            ]),
          ]),
        ],
      );
    }

    function renderPreview() {
      if (!previewUrl.value) return null;
      const percent = `${Math.round(previewZoom.value * 100)}%`;
      return h(
        'div',
        {
          class: 'fbp-preview',
          role: 'dialog',
          'aria-modal': 'true',
          'aria-label': '图片预览',
          onClick: (e) => {
            if (e.target === e.currentTarget) closePreview();
          },
          onWheel: onPreviewWheel,
        },
        [
          h('section', { class: 'fbp-preview-panel', onClick: (e) => e.stopPropagation() }, [
            h('header', { class: 'fbp-preview-head' }, [
              h('h3', { class: 'fbp-preview-title' }, '图片预览'),
              h('div', { class: 'fbp-preview-zoom', role: 'group', 'aria-label': '缩放' }, [
                h(
                  'button',
                  {
                    type: 'button',
                    class: 'fbp-preview-zoom-btn',
                    'aria-label': '缩小',
                    disabled: previewZoom.value <= PREVIEW_MIN_ZOOM,
                    onClick: zoomOut,
                  },
                  icon(ZOOM_ICON_MINUS, 16),
                ),
                h(
                  'button',
                  { type: 'button', class: 'fbp-preview-percent', title: '恢复 100%', onClick: resetZoom },
                  percent,
                ),
                h(
                  'button',
                  {
                    type: 'button',
                    class: 'fbp-preview-zoom-btn',
                    'aria-label': '放大',
                    disabled: previewZoom.value >= PREVIEW_MAX_ZOOM,
                    onClick: zoomIn,
                  },
                  icon(ZOOM_ICON_PLUS, 16),
                ),
              ]),
              h(
                'button',
                { type: 'button', class: 'fbp-preview-close', 'aria-label': '关闭预览', onClick: closePreview },
                icon(['M18 6 6 18', 'M6 6l12 12'], 18),
              ),
            ]),
            h('div', { class: 'fbp-preview-body' }, [
              h('img', {
                class: 'fbp-preview-img',
                src: previewUrl.value,
                alt: '反馈截图预览',
                draggable: 'false',
                style: { width: `${Math.round(previewZoom.value * 100)}%` },
                onDblclick: toggleZoom,
              }),
            ]),
          ]),
        ],
      );
    }

    const onDocumentPointerDown = (event) => {
      if (!statusMenuId.value) return;
      const target = event.target;
      if (target instanceof Element && target.closest('.fbp-status-wrap')) return;
      closeStatusMenu();
    };
    const onDocumentKeydown = (event) => {
      if (event.key !== 'Escape') return;
      if (previewUrl.value) {
        closePreview();
        return;
      }
      if (statusMenuId.value) closeStatusMenu();
    };

    onMounted(() => {
      document.addEventListener('pointerdown', onDocumentPointerDown, true);
      document.addEventListener('keydown', onDocumentKeydown);
    });

    onUnmounted(() => {
      seq += 1;
      document.removeEventListener('pointerdown', onDocumentPointerDown, true);
      document.removeEventListener('keydown', onDocumentKeydown);
    });

    watch(
      () => props.appid,
      () => {
        selected.value = [];
        modalId.value = '';
        load(true);
      },
      { immediate: true },
    );

    return () =>
      h('section', { class: 'fbp', 'aria-label': '用户反馈' }, [

        h('div', { class: 'fbp-card' }, [
          h('div',{class:'fbp-heading'},[
            h('h2', { class: 'fbp-card-title' }, '用户反馈列表'),
            props.unread ? h('button',{class:'fbp-act',disabled:marking.value,onClick:()=>markRead([])},'全部已读') : null,
            h('button',{class:'fbp-act',title:refreshedAt.value,disabled:busy.value || loading.value,onClick:()=>load(false)},'刷新')
          ]),
          renderFilters(),
          renderBatchBar(),
          renderList(),
          error.value || (!items.value.length && !loading.value) ? null : renderPager(),
        ]),
        deleting.value ? h(PanelDialog,{title:'删除反馈',busy:busy.value,onClose:()=>{deleting.value=false}},{
          default:()=> '确认删除所选的 '+selected.value.length+' 条反馈？删除后将无法恢复。',
          footer:()=> [
            h('button',{class:'btn',disabled:busy.value,onClick:()=>{deleting.value=false}},'取消'),
            h('button',{class:'btn danger',disabled:busy.value,onClick:()=>applyStatus(selected.value.slice(),3)},'确认删除')
          ]
        }) : null,
        renderDetail(),
        renderPreview(),
      ]);
  },
};
</script>

<style src="./feedback-panel.css"></style>

<style>
.fbp-heading { display:flex; align-items:center; gap:8px; margin-bottom:16px; }
.fbp-heading .fbp-card-title { margin:0 auto 0 0; font-size:18px; }
.fbp-dot { width:7px; height:7px; background:var(--danger); border-radius:50%; flex:none; }
</style>
