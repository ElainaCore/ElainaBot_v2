<script setup>
import { computed } from 'vue'
import { userAvatarUrl } from '../../utils/avatars'
import SvgIcon from '../SvgIcon.vue'
import MessageAvatar from './MessageAvatar.vue'

const props = defineProps({ message: { type: Object, required: true }, time: String })
defineEmits(['open-user'])
const name = computed(() => props.message.nudgeSender || props.message.nickname || props.message.user_id || '未知用户')
const joined = computed(() => props.message.event_type === 'member_add')
const groupChange = computed(() => props.message.event_type?.startsWith('group_'))
// 优先在完整的「权限」或「接收范围」之后换行，顿号跟随上一项。
const changeParts = computed(() => props.message.content?.match(/[^」]*」、?|[^」]+$/g))
</script>

<template>
  <div class="event-notice" :class="{ 'group-change': groupChange }" :title="groupChange ? message.timestamp : undefined">
    <button
      v-if="!groupChange || message.user_id"
      type="button"
      class="event-user"
      :disabled="!message.user_id"
      :aria-label="groupChange ? `查看${name}所在群聊` : undefined"
      :title="groupChange ? name : message.user_id ? '查看该用户所在群聊' : undefined"
      @click="$emit('open-user', message)"
    >
      <span class="event-face" aria-hidden="true">
        <MessageAvatar :src="userAvatarUrl(message.appid, message.raw_user_id || message.user_id)" :name="name" :size="groupChange ? 20 : 24" />
        <span v-if="!groupChange" class="event-badge" :class="{ joined, left: message.event_type === 'member_remove' }">
          <svg v-if="message.nudge" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <path d="M10 2v2M3 9h2m.2-4.8 1.4 1.4m7 0L15 4.2M8.5 14V8a1.6 1.6 0 0 1 3.2 0v4l5.7 1.3a3 3 0 0 1 2.2 3.5L18.5 22h-9L5 16.5a1.7 1.7 0 0 1 2.3-2.4L8.5 15Z"/>
          </svg>
          <SvgIcon v-else :name="joined ? 'person-add' : 'person-remove'" :size="12" />
        </span>
      </span>
      <bdi v-if="!groupChange" :title="name">{{ name }}</bdi>
    </button>
    <span v-if="groupChange" class="change-text">
      <span v-for="(part, index) in changeParts" :key="index">{{ part }}</span>
    </span>
    <template v-else-if="message.nudge">
      <span class="event-verb" :title="message.nudge.action">{{ message.nudgeVerb }}</span>
      <strong :title="message.nudgeTarget">{{ message.nudgeTarget }}<template v-if="message.nudge.is_you && message.nudge.to_name">（我）</template></strong>
    </template>
    <span v-else>{{ joined ? '加入了群聊' : '退出了群聊' }}</span>
    <time v-if="!groupChange" :title="message.timestamp">{{ time }}</time>
  </div>
</template>

<style scoped>
.event-notice {
  display: flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 5px 11px 5px 6px;
  border-radius: 12px;
  background: color-mix(in srgb, var(--bg3) 60%, transparent);
  color: var(--message-muted);
  font-size: 12px;
  line-height: 1.6;
}
.event-user {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  min-width: 33px;
  padding: 0;
  border: 0;
  border-radius: 12px 4px 4px 12px;
  background: none;
  font-size: inherit;
}
.event-user,
.event-notice strong {
  color: var(--text2);
  font-weight: 550;
}
.event-user:hover:not(:disabled) {
  color: var(--accent);
}
.event-face {
  position: relative;
  display: flex;
  flex: none;
}
.event-face .message-avatar {
  font-size: 12px;
}
.event-badge {
  position: absolute;
  right: -5px;
  bottom: -2px;
  display: grid;
  place-items: center;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: var(--bg2);
  color: var(--accent);
}
.event-badge.joined {
  color: var(--success);
}
.event-badge.left {
  color: var(--warning);
}
.event-user bdi,
.event-notice strong,
.event-verb {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  unicode-bidi: isolate;
}
.event-notice > span {
  flex: none;
  white-space: nowrap;
}
.group-change {
  gap: 6px;
  padding: 4px 11px;
  border-radius: 14px;
  background: color-mix(in srgb, var(--text2) 7%, transparent);
  font-size: 13px;
  line-height: 20px;
}
.group-change .event-user {
  flex: none;
  min-width: 0;
  border-radius: 50%;
}
.group-change .change-text {
  flex: 0 1 auto;
  min-width: 0;
  white-space: normal;
  overflow-wrap: anywhere;
}
.change-text > span {
  display: inline-block;
  max-width: 100%;
}
.event-verb {
  max-width: 45%;
}
time {
  flex: none;
  margin-left: 3px;
  font-size: 10px;
  font-variant-numeric: tabular-nums;
}
</style>
