<script setup>
// 侧边栏「对话」页:整页给对话用,适合长会话。
// 与右侧抽屉共用 ChatPanel 与 chat.js 的单例状态。
import ChatPanel from '../components/ChatPanel.vue'
</script>

<template>
  <div class="page">
    <div class="chat-page">
      <ChatPanel />
    </div>
  </div>
</template>

<style scoped>
/* 对话页要占满可视高度:消息区自己滚,输入框固定在页脚附近 */
.chat-page {
  height: calc(100vh - 96px);
  min-height: 460px;
  display: flex;
  flex-direction: column;
}
</style>
