<script setup>
defineProps({ modelValue: Array, disabled: Boolean })
const emit = defineEmits(['update:modelValue'])
const roles = [
  { id:5002, label:'开发', help:'接入、调试与开发配置' },
  { id:5001, label:'运营', help:'数据查看与内容运营' },
]
</script>
<template>
  <div class="permissions" role="group">
    <label v-for="role in roles" :key="role.id">
      <input class="qq-check" type="checkbox" :checked="modelValue.includes(role.id)" :disabled="disabled" :aria-label="role.label"
        @change="emit('update:modelValue', $event.target.checked ? [...modelValue,role.id] : modelValue.filter(id=>id!==role.id))" />
      <span><b>{{ role.label }}</b><small>{{ role.help }}</small></span>
    </label>
  </div>
</template>
<style scoped>
.permissions { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
label { display:flex; gap:12px; align-items:flex-start; border:1px solid var(--op-border); padding:14px 16px; border-radius:12px; cursor:pointer; }
label:hover { background:var(--op-hover); }
input.qq-check { margin-top:2px; }
b,small { display:block; }
b { font-size:14px; line-height:20px; font-weight:600; }
small { margin-top:4px; font-size:12px; line-height:18px; color:var(--ink-3); }
@media(max-width:520px) { .permissions { grid-template-columns:1fr; } }
</style>
