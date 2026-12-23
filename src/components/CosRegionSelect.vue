<script setup>
import { computed } from 'vue'

const props = defineProps({
  value: { default: '' },
  uploadHost: Boolean,
  region: String,
})
const emit = defineEmits(['change'])

// 腾讯云 COS 默认域名表（含存量桶地域） https://cloud.tencent.com/document/product/436/6224
const regions = [
  ['中国大陆', [
    ['北京', 'ap-beijing'], ['北京一区（已售罄）', 'ap-beijing-1'], ['南京', 'ap-nanjing'],
    ['上海', 'ap-shanghai'], ['广州', 'ap-guangzhou'], ['成都', 'ap-chengdu'], ['重庆', 'ap-chongqing'],
  ]],
  ['金融云', [['深圳金融', 'ap-shenzhen-fsi'], ['上海金融', 'ap-shanghai-fsi'], ['北京金融', 'ap-beijing-fsi']]],
  ['亚太', [
    ['中国香港', 'ap-hongkong'], ['新加坡', 'ap-singapore'], ['雅加达', 'ap-jakarta'],
    ['首尔', 'ap-seoul'], ['曼谷', 'ap-bangkok'], ['东京', 'ap-tokyo'], ['大阪', 'ap-osaka'],
  ]],
  ['中东', [['利雅得', 'me-saudi-arabia']]],
  ['北美', [['硅谷（美西）', 'na-siliconvalley'], ['弗吉尼亚（美东）', 'na-ashburn']]],
  ['南美', [['圣保罗', 'sa-saopaulo']]],
  ['欧洲', [['法兰克福', 'eu-frankfurt']]],
]

const label = computed(() => props.uploadHost ? '分片上传 Host' : 'COS 存储桶地域')
const options = computed(() => regions.map(([group, entries]) => ({
  group,
  entries: entries.map(([name, region]) => ({
    name, region, value: props.uploadHost ? `cos.${region}.myqcloud.com` : region,
  })),
})))
const selected = computed(() => {
  const raw = String(props.value ?? '').trim()
  if (!props.uploadHost) return raw
  if (!raw || raw.toLowerCase() === 'default') return '默认'
  if (['cos', 'cos同地区'].includes(raw.toLowerCase())) return 'COS同地区'
  // 旧配置可能只填了地域简称，展示对应域名，用户修改前保留原值。
  for (const { entries } of options.value) {
    const match = entries.find(o => o.region === raw)
    if (match) return match.value
  }
  return raw
})
const custom = computed(() =>
  !(props.uploadHost && ['默认', 'COS同地区', 'cos.accelerate.myqcloud.com'].includes(selected.value))
  && !options.value.some(g => g.entries.some(o => o.value === selected.value))
)
</script>

<template>
  <label class="cfg-row cos-row">
    <span class="cfg-key" :title="uploadHost ? 'qq_file.upload_host' : 'cos.region'">{{ label }}</span>
    <span class="cos-control">
      <select class="cfg-input" :aria-label="label" :title="selected" :value="selected" @change="emit('change', $event.target.value)">
        <option v-if="custom" :value="selected">{{ selected ? '当前值 · ' + selected : '未设置' }}</option>
        <template v-if="uploadHost">
          <option value="默认">默认 · QQ 原地址</option>
          <option value="COS同地区">COS同地区 · 跟随 {{ region || 'cos.region' }}</option>
          <option value="cos.accelerate.myqcloud.com">全球加速 · cos.accelerate.myqcloud.com</option>
        </template>
        <optgroup v-for="group in options" :key="group.group" :label="group.group">
          <option v-for="o in group.entries" :key="o.region" :value="o.value">{{ o.name }} · {{ o.value }}</option>
        </optgroup>
      </select>
      <small v-if="uploadHost && selected.endsWith('.myqcloud.com')" class="cos-host">{{ selected }}</small>
      <small>{{ uploadHost ? '保留 QQ 原桶名，首选地址上传失败时自动回退。' : '请选择存储桶所在地域。「COS同地区」会跟随此项。' }}</small>
    </span>
  </label>
</template>

<style scoped>
.cos-row { align-items: flex-start; }
.cos-row .cfg-key { line-height: 32px; }
.cos-control { display: grid; gap: 4px; min-width: 0; flex: 1; }
.cos-control select { width: 100%; min-width: 0; min-height: 32px; cursor: pointer; text-overflow: ellipsis; }
.cos-control small { color: var(--text2); font-size: 11px; line-height: 1.5; }
.cos-host { display: none; }
@media (max-width: 767px) {
  .cos-row .cfg-key { line-height: 1.5; }
  .cos-control { flex-basis: 100%; }
  .cos-host { display: block; font-family: monospace; overflow-wrap: anywhere; }
}
</style>
