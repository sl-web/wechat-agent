<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import ToastHost from './components/ToastHost.vue'
import DashboardView from './views/DashboardView.vue'
import AnalyzeView from './views/AnalyzeView.vue'
import ArticlesView from './views/ArticlesView.vue'
import ReviewView from './views/ReviewView.vue'
import MonitorView from './views/MonitorView.vue'
import PanelView from './views/PanelView.vue'
import BackfillView from './views/BackfillView.vue'
import ArticlePage from './views/ArticlePage.vue'
import ChatView from './views/ChatView.vue'
import ChatDrawer from './components/ChatDrawer.vue'
import { toggleDrawer } from './chat.js'
import { STEP_LABEL, attachPipeline, onPipelineDone } from './pipeline.js'
import { toast } from './toast.js'

const views = [
  { key: 'dashboard', label: '运营看板', comp: DashboardView },
  // 对话放在第二位:默认首页仍是看板(每天先看现状),
  // 但"要干活"的入口就在它下面,不用记 7 个页面各管什么。
  { key: 'chat', label: '对话', comp: ChatView },
  { key: 'analyze', label: '分析报告', comp: AnalyzeView },
  { key: 'articles', label: '文章库', comp: ArticlesView },
  { key: 'backfill', label: '数据回流', comp: BackfillView },
  { key: 'review', label: '人工审核', comp: ReviewView },
  { key: 'monitor', label: '运行监控', comp: MonitorView },
  { key: 'panel', label: '控制面板', comp: PanelView },
]

// hash 路由解析:支持 #/article/{id} 独立窗口
function parseHash() {
  const raw = location.hash.replace('#/', '')
  const m = /^article\/(\d+)$/.exec(raw)
  if (m) return { kind: 'article', articleId: Number(m[1]) }
  return { kind: 'tab', key: raw }
}

const route = ref(parseHash())
// 直接从路由派生:写成独立 ref 的话,「刷新 / 直接打开 #/article/24」时它会停在初始值 0
// (只有 hashchange 才会更新),页面显示「文章处理 #0」且加载不出内容。
const articleId = computed(() => (route.value.kind === 'article' ? route.value.articleId : 0))

const current = computed(() => {
  if (route.value.kind === 'article') {
    return { key: 'article-' + articleId.value, comp: ArticlePage, articleId: articleId.value }
  }
  return views.find((v) => v.key === route.value.key) || views[0]
})

const activeKey = computed(() => {
  // 文章独立窗口时不高亮任何 tab(顶栏显示为「文章处理窗口」)
  return route.value.kind === 'article' ? '' : current.value.key
})

function go(key) {
  location.hash = `#/${key}`
}

// 打开文章独立窗口,记录来源 tab 供返回
function openArticle(id, fromKey) {
  sessionStorage.setItem('articleBackTo', '#/' + (fromKey || route.value.key || 'review'))
  location.hash = '#/article/' + id
}

// ---- 任务状态:全局接管 ----
// 抓取/分析/生成可能长达几分钟,而切标签会卸载视图组件。这里在应用级
// 挂一次全局轮询与完成通知,所以:①切到任何标签都能收到完成提示;
// ②刷新页面后如果后端还在跑,也能自动接着显示进度。
let offDone = null

onMounted(async () => {
  window.addEventListener('hashchange', () => {
    route.value = parseHash()
    window.scrollTo(0, 0)
  })
  // Alt+C 随时唤起助手(输入框里打字时也生效,用的是 Alt 不是裸字母,不会误触)
  window.addEventListener('keydown', (e) => {
    if (e.altKey && (e.key === 'c' || e.key === 'C')) {
      e.preventDefault()
      toggleDrawer()
    }
  })
  await attachPipeline()
  offDone = onPipelineDone((p) => {
    const label = (p && STEP_LABEL[p.stage]) || (p && p.stage) || '任务'
    const res = (p && p.result) || {}
    if (p && p.ok) {
      toast(res.article_id ? `${label}完成:文章 #${res.article_id}` : `${label}完成`)
    } else {
      toast(`${label}失败:${(p && p.error) || '未知原因'}`, 'err')
    }
  })
})
onUnmounted(() => { if (offDone) offDone() })

// 提供全局打开文章的辅助(子组件可通过 inject 或 hash 直接跳)
window.__openArticle = openArticle
</script>

<template>
  <!-- 单入口 + 侧边导航:
       原先把 7 个功能平铺在顶栏,视线落点全在导航上,而且每页标题在顶栏和页内
       各出现一次。现在顶部只留品牌,功能收进左侧竖导航,当前页名由页内标题负责。 -->
  <div class="app-shell">
    <aside class="sidebar">
      <div class="side-brand">
        <span class="brand-mark">文</span>
        <span class="brand-text">公众号 Agent</span>
      </div>

      <nav class="side-nav">
        <a
          v-for="v in views"
          :key="v.key"
          class="side-item"
          :class="{ active: activeKey === v.key }"
          href="#"
          @click.prevent="go(v.key)"
        >{{ v.label }}</a>
      </nav>

      <div class="side-foot">
        <span class="dot"></span>机器采编排 · 人工审发
      </div>
    </aside>
    <div class="app-main">
      <main>
        <!-- ⚠️ 必须套 <KeepAlive>:切视图只是**隐藏**,不能销毁。
             否则用户在某个视图里做的事——勾好的素材、生成结果、没保存的参数表单、
             编辑到一半的模板 JSON、审核台的选择——都会随组件卸载一起消失
             (实测反馈:"切换标签,用户执行动作的渲染就没了")。
             代价与约定:①视图的 onUnmounted **不再**因切换触发,清理要用 onDeactivated;
             ②"回到视图要刷新数据"改用 onActivated,并且**只刷服务端列表、别覆盖用户输入**。 -->
        <KeepAlive>
          <component :is="current.comp" :key="current.key" v-bind="route.kind === 'article' ? { articleId: articleId } : {}" />
        </KeepAlive>
      </main>
    </div>
  </div>

  <!-- 全局唤起的对话助手:任意页面都能用,与「对话」页共享同一段会话。
       做成右下角常驻小按钮而不是顶栏入口 —— 顶栏已被"单入口"收敛掉了,
       再塞一个图标会把刚减下来的视觉噪声加回去。
       ⚠️ 对话页里要隐藏:那一页右下角正是"发送"按钮,浮标压上去点不到。 -->
  <button v-if="activeKey !== 'chat'" class="assist-fab" title="打开对话助手(Alt+C)"
          @click="toggleDrawer()">助手</button>

  <ChatDrawer />
  <ToastHost />
</template>

<style scoped>
/* 导航样式全部收归 src/style.css 的 .sidebar / .side-nav。
   这里不要覆盖:scoped 的优先级高于全局,写一半就会让侧栏样式分裂,且极难排查
   (改全局样式却毫无反应 —— App.vue 的 .tab 就栽过一次)。 */
.assist-fab {
  position: fixed; right: 22px; bottom: 22px; z-index: 50;
  height: 36px; padding: 0 15px;
  border: 1px solid var(--border-strong); border-radius: 20px;
  background: var(--card); color: var(--text-sub);
  font-size: 12.5px; font-family: inherit; cursor: pointer;
  box-shadow: 0 4px 14px rgba(20, 24, 35, 0.10);
  transition: color 0.12s ease, border-color 0.12s ease, transform 0.12s ease;
}
.assist-fab::before {
  content: ""; display: inline-block; width: 6px; height: 6px;
  border-radius: 50%; background: var(--primary); margin-right: 7px;
  vertical-align: 1px;
}
.assist-fab:hover {
  color: var(--primary); border-color: var(--primary); transform: translateY(-1px);
}
</style>
