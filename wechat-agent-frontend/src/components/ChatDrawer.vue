<script setup>
// 右侧抽屉:在任意页面都能唤起,边看文章边问。
// 内容与「对话」页是同一个 ChatPanel,状态共享,不是两套对话。
import ChatPanel from './ChatPanel.vue'
import { drawerOpen, toggleDrawer } from '../chat.js'
</script>

<template>
  <div>
    <div v-if="drawerOpen" class="mask" @click="toggleDrawer(false)"></div>

    <aside class="drawer" :class="{ open: drawerOpen }" aria-label="对话助手">
      <div class="d-head">
        <span class="d-title">助手</span>
        <button class="d-close" title="收起" @click="toggleDrawer(false)">×</button>
      </div>
      <div class="d-body">
        <ChatPanel v-if="drawerOpen" compact />
      </div>
    </aside>
  </div>
</template>

<style scoped>
.mask {
  position: fixed; inset: 0; background: rgba(20, 24, 35, 0.28);
  z-index: 60;
}
.drawer {
  position: fixed; top: 0; right: 0; bottom: 0; width: 560px; max-width: 94vw;
  /* ⚠️ 变量名是 --bg,不是 --background。写成不存在的名字不会报错,
     只会让背景变透明 —— 底下的看板透出来,看起来像"按钮浮在抽屉上",极难排查。 */
  background: var(--bg); border-left: 1px solid var(--border);
  z-index: 61; display: flex; flex-direction: column;
  transform: translateX(102%); transition: transform 0.22s ease;
  box-shadow: -12px 0 28px rgba(20, 24, 35, 0.08);
}
.drawer.open { transform: translateX(0); }
.d-head {
  display: flex; align-items: center; justify-content: space-between;
  padding: 12px 16px; border-bottom: 1px solid var(--border);
}
.d-title { font-size: 13.5px; font-weight: 600; }
.d-close {
  border: none; background: none; font-size: 20px; line-height: 1;
  color: var(--text-sub); cursor: pointer; padding: 0 4px;
}
.d-close:hover { color: var(--text); }
.d-body { flex: 1; min-height: 0; padding: 12px 16px 14px; display: flex; flex-direction: column; }
.d-body > * { flex: 1; min-height: 0; width: 100%; }
</style>
