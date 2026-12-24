<script setup>
import { computed } from 'vue'

const props = defineProps({
  field: { type: String, required: true },
  value: { required: true },
  rule: { type: Object, required: true },
  config: { type: Object, required: true },
  comment: String,
})
const emit = defineEmits(['change'])
const label = computed(() => props.rule.label || props.field.split('.').at(-1))

function optionLabel(item) {
  const text = item.label || String(item.value)
  if (!item.suffix_from) return text
  const suffix = item.suffix_from.split('.').reduce((obj, key) =>
    obj != null && Object.hasOwn(obj, key) ? obj[key] : undefined, props.config)
  return text + ' ' + (suffix == null || suffix === '' ? item.suffix_from : suffix)
}

function normalize(value) {
  return typeof value === 'string' ? value.trim().toLowerCase() : value
}

const selected = computed(() => {
  const value = props.value
  const options = props.rule.options
  return options.find(o => o.value === value)
    || options.find(o => o.aliases?.some(alias => normalize(alias) === normalize(value)))
    || { value, label: value == null || value === '' ? '未设置' : '当前值 · ' + value }
})

// 分组后的顺序与 DOM 一致。按索引取回原值，区分数字 1 和字符串 '1'。
const groups = computed(() => {
  const groups = new Map([['', []]])
  if (!props.rule.options.includes(selected.value)) groups.get('').push(selected.value)
  for (const option of props.rule.options) {
    const group = option.group || ''
    if (!groups.has(group)) groups.set(group, [])
    groups.get(group).push(option)
  }
  return groups
})

function change(event) {
  const item = Array.from(groups.value.values()).flat()[event.target.selectedIndex]
  if (item) emit('change', item.value)
}
</script>

<template>
  <label class="cfg-row select-row">
    <span class="cfg-key" :title="field">{{ label }}</span>
    <span class="select-control">
      <select class="cfg-input" :aria-label="label" :title="String(selected.value ?? '')" @change="change">
        <template v-for="[group, entries] in groups" :key="group">
          <optgroup v-if="group" :label="group">
            <option v-for="(o, i) in entries" :key="i" :value="o.value" :selected="o === selected">{{ optionLabel(o) }}</option>
          </optgroup>
          <template v-else>
            <option v-for="(o, i) in entries" :key="i" :value="o.value" :selected="o === selected">{{ optionLabel(o) }}</option>
          </template>
        </template>
      </select>
      <small v-if="String(selected.value ?? '').length > 18" class="select-value">{{ selected.value }}</small>
      <small v-if="rule.help || comment">{{ rule.help || comment }}</small>
    </span>
  </label>
</template>

<style scoped>
.select-row { align-items: flex-start; }
.select-row .cfg-key { line-height: 32px; }
.select-control { display: grid; gap: 4px; min-width: 0; flex: 1; }
.select-control select { width: 100%; min-width: 0; min-height: 32px; cursor: pointer; text-overflow: ellipsis; }
.select-control small { color: var(--text2); font-size: 11px; line-height: 1.5; overflow-wrap: anywhere; }
.select-value { display: none; }
@media (max-width: 767px) {
  .select-row .cfg-key { line-height: 1.5; }
  .select-control { flex-basis: 100%; }
  .select-value { display: block; font-family: monospace; }
}
</style>
