<script setup>
import AppIcon from './AppIcon.vue'
import MemberAvatar from './MemberAvatar.vue'

defineProps({ title: String, group: Boolean, items: Array, busy: Boolean })
defineEmits(['add','remove'])
</script>

<template>
  <section class="roster-block" :aria-label="title">
    <header>
      <strong>{{ title }}<span>{{ items.length }} / 20</span></strong>
      <button v-if="items.length" class="qq-small" :disabled="busy || items.length >= 20" @click="$emit('add')">
        <AppIcon name="plus" />添加{{ group ? '群聊' : '用户' }}
      </button>
    </header>
    <button v-if="!items.length" class="qq-empty" :disabled="busy" @click="$emit('add')">
      <AppIcon name="plus" />添加{{ group ? '群聊' : '用户' }}
    </button>
    <div v-else class="roster-cards">
      <div v-for="item in items" :key="item.id" class="roster-card">
        <MemberAvatar :id="item.id" :group="group" :src="item.avatar" :name="item.name" />
        <div class="roster-info">
          <b :title="item.name">{{ item.name || (group ? '群聊' : 'QQ 用户') }}</b>
          <span :title="item.id">{{ group ? '群号' : 'QQ号' }}：{{ item.id }}</span>
        </div>
        <button class="qq-remove" aria-label="移除" :title="'移除' + item.name" :disabled="busy" @click="$emit('remove',item)"><AppIcon name="trash"/></button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.roster-block { margin-top:16px; }
.roster-block + .roster-block { margin-top:20px; }
header { display:flex; align-items:center; justify-content:space-between; min-height:26px; gap:12px; margin-bottom:8px; }
strong { display:flex; align-items:center; gap:8px; font:700 13px/1.45 var(--font-sans); }
strong span { flex:none; margin-left:4px; font-size:12px; font-weight:500; color:var(--ink-4); }
.roster-cards { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; }
.roster-card { display:flex; align-items:center; gap:12px; min-width:0; padding:8px 12px; border:1px solid var(--op-border); border-radius:8px; }
.roster-info { display:flex; flex:1; flex-direction:column; gap:2px; min-width:0; }
.roster-info b { font-size:13.5px; font-weight:600; line-height:1.45; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.roster-info span { color:var(--ink-4); font-size:11.5px; line-height:1.45; white-space:nowrap; width:max-content; max-width:calc(100% + 12px); overflow:hidden; text-overflow:ellipsis; }
@container roster (max-width:599px) { .roster-cards { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@container roster (max-width:395px) { .roster-cards { grid-template-columns:1fr; } }
</style>
