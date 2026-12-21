<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'

const props = defineProps({ issues:Array })
const emit = defineEmits(['change'])
const today = new Date()
const date = (year,month,day) => new Date(year,month,day)
const now = today.getFullYear()*12+today.getMonth()
const month = ref(now-1)
const startOf = (m,d=1) => date(Math.floor(m/12),m%12,d)
const stamp = d => [d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-')
const first = startOf(now-1,Math.min(today.getDate(), startOf(now,0).getDate()))
const start = ref(stamp(first)), end = ref(stamp(today)), anchor = ref('')
const filters = ref(null), menu = ref(''), types = ref([]), states = ref([])
const labels = ['未处理','已处理','暂不处理']
const groups = computed(() => [{name:'问题',items:props.issues.length ? props.issues : ['机器人不回复','回复内容异常','按钮指令失效','界面展示异常','其他问题']},{name:'建议',items:['功能建议']}])
const range = computed(() => [start.value,end.value].map(v=>v.slice(5).replace('-','/')).join('–'))
function days(m) {
  return Array.from({ length:startOf(m+1,0).getDate() },(_,i)=>stamp(startOf(m,i+1)))
}
function close() { menu.value=''; anchor.value='' }
function toggle(key) { const current=menu.value; close(); if(current!==key) menu.value=key }
function submit() {
  const issues=types.value.filter(t=>t!=='功能建议')
  const kinds=[]
  if (issues.length) kinds.push(1)
  if (types.value.includes('功能建议')) kinds.push(2)
  emit('change',{
    start_time:new Date(start.value+'T00:00:00').getTime()/1000,
    end_time:new Date(end.value+'T23:59:59').getTime()/1000,
    feedback_types:kinds.length ? kinds : undefined,
    issue_types:issues.length ? issues : undefined,
    statuses:states.value.length && (!kinds.length || kinds.includes(1)) ? states.value : undefined,
  })
}
function pick(day) {
  if (!anchor.value) { anchor.value=day; return }
  const sorted=[anchor.value,day].sort()
  start.value=sorted[0]
  end.value=sorted[1]
  close()
  submit()
}
function choose(items,values) {
  const all=values.every(v=>items.includes(v))
  const next=items.filter(v=>!values.includes(v))
  items.splice(0,items.length,...next,...(all ? [] : values))
  submit()
}
function outside(e) { if (!filters.value?.contains(e.target)) close() }
onMounted(()=>document.addEventListener('pointerdown',outside))
onBeforeUnmount(()=>document.removeEventListener('pointerdown',outside))
</script>

<template>
  <div ref="filters" class="fbp-filters feedback-filters" @keydown.esc="close">
    <div class="fbp-filter"><span class="fbp-filter-label">时间</span>
      <button class="entry" :aria-expanded="menu==='date'" :aria-label="'反馈时间：'+range" @click="toggle('date')">{{ range }} <span>▣</span></button>
      <div v-if="menu==='date'" class="drop calendar" role="dialog" aria-label="选择日期范围">
        <header>
          <button aria-label="上一年" @click="month-=12">«</button><button aria-label="上一个月" @click="month--">‹</button>
          <span>{{ anchor ? '请选择结束日期' : '选择日期范围' }}</span>
          <button aria-label="下一个月" :disabled="month>=now-1" @click="month++">›</button><button aria-label="下一年" :disabled="month>=now-1" @click="month=Math.min(now-1,month+12)">»</button>
        </header>
        <div class="months">
          <div v-for="m in [month,month+1]" :key="m" class="month">
            <b>{{ startOf(m).getFullYear() }}年{{ startOf(m).getMonth()+1 }}月</b>
            <span v-for="label in '日一二三四五六'" :key="label">{{ label }}</span>
            <button v-for="(day,i) in days(m)" :key="day" :aria-label="day" :style="i===0 ? { gridColumnStart:startOf(m).getDay()+1 } : {}"
              :class="{inside:!anchor && day>=start && day<=end,edge:anchor?day===anchor:day===start||day===end}"
              :disabled="day>stamp(today)" @click="pick(day)">{{ i+1 }}</button>
          </div>
        </div>
      </div>
    </div>
    <div class="fbp-filter"><span class="fbp-filter-label">类型</span>
      <button class="entry" aria-label="类型" :aria-expanded="menu==='type'" @click="toggle('type')">{{ types.length>1?'已选 '+types.length+' 项':types[0] || '全部' }} <span>⌄</span></button>
      <div v-if="menu==='type'" role="listbox" aria-label="类型" aria-multiselectable="true" class="drop pick">
        <button role="option" :aria-selected="!types.length" @click="types=[];submit()">全部</button>
        <template v-for="g in groups" :key="g.name">
          <button class="category" :aria-label="'切换'+g.name+'分组'" @click="choose(types,g.items)">{{ g.name }} <span>{{ g.items.filter(i=>types.includes(i)).length }}/{{ g.items.length }}</span></button>
          <button v-for="i in g.items" :key="i" role="option" :aria-selected="types.includes(i)" @click="choose(types,[i])">{{ i }}</button>
        </template>
      </div>
    </div>
    <div class="fbp-filter"><span class="fbp-filter-label">状态</span>
      <button class="entry" aria-label="处理状态" :aria-expanded="menu==='state'" @click="toggle('state')">{{ states.length>1?'已选 '+states.length+' 项':labels[states[0]] || '全部' }} <span>⌄</span></button>
      <div v-if="menu==='state'" role="listbox" aria-label="处理状态" aria-multiselectable="true" class="drop pick">
        <button role="option" :aria-selected="!states.length" @click="states=[];submit()">全部</button>
        <button v-for="(l,i) in labels" :key="i" role="option" :aria-selected="states.includes(i)" @click="choose(states,[i])">{{ l }}</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.feedback-filters { position:relative; font-size:13px; container-type:inline-size; }
.entry,.drop { border:1px solid var(--line); background:var(--bg-elev); color:var(--ink); border-radius:9px; }
.entry { display:flex; justify-content:space-between; min-width:110px; padding:7px 12px; gap:12px; }
.entry span,.category,.month span { color:var(--ink-4); }
.drop { position:absolute; top:calc(100% + 5px); padding:6px; z-index:50; box-shadow:0 6px 26px #0002; max-height:54dvh; overflow:auto; }
.pick { display:grid; width:178px; }
.drop button { font-size:13px; color:var(--ink); padding:7px 12px; border-radius:6px; text-align:left; }
.drop button:disabled { opacity:.35; }
.drop button:hover,.drop [aria-selected=true],.inside { background:var(--accent-soft); color:var(--accent); }
.pick [aria-selected=true]::after { content:'✓'; float:right; }
.pick .category { display:flex; justify-content:space-between; color:var(--ink-3); font-size:12px; border-top:1px solid var(--line); }
.calendar { left:0; width:min(100%,570px); padding:10px; }
.calendar header { display:flex; align-items:center; justify-content:space-between; }
.months { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
.month { display:grid; grid-template-columns:repeat(7,minmax(0,1fr)); text-align:center; gap:3px 0; }
.month b { grid-column:1/-1; margin-bottom:6px; }
.month button { padding:6px 0; text-align:center; }
.month .edge { color:white; background:var(--accent); }
@container (max-width:570px) { .months { grid-template-columns:1fr; } .pick { right:0; } }
</style>
