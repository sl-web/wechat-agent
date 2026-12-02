<script setup>
// 对话面板:侧边栏「对话」页与右侧抽屉**共用这一个组件**。
// 状态全在 chat.js 的单例里,所以两处永远看到同一段对话。
import { computed, nextTick, ref, watch, onMounted } from 'vue'
import {
  bubbles, messages, pending, sessionId, busy, busySince, error,
  send, applyPending, discardPending, resetChat, openSession,
  loadSessions, sessions, FIELD_LABEL,
} from '../chat.js'
import { toast } from '../toast.js'

const draft = ref('')
const listEl = ref(null)
const showBefore = ref({})   // pending_id → 是否展开原文对照
const elapsed = ref(0)

// 抽屉只有 520px 宽,标题 + 副标题 + 下拉 + 按钮挤一行会把「对话」压成竖排(实测)。
// 窄容器下把副标题收起来,让操作行独占一行。
const props = defineProps({ compact: { type: Boolean, default: false } })

// 等待计时:同步接口拿不到中间进度,至少让用户看到"它还在动"
let tick = null
watch(busy, (v) => {
  if (tick) { clearInterval(tick); tick = null }
  if (v) {
    elapsed.value = 0
    tick = setInterval(() => {
      elapsed.value = Math.floor((Date.now() - busySince.value) / 1000)
    }, 1000)
  }
})

// 把连续的 tool 消息并成一组,挂在下一条 assistant 消息之前呈现
const items = computed(() => {
  const out = []
  let trail = []
  for (const m of messages.value) {
    if (m.role === 'tool') { trail.push(m); continue }
    if (trail.length) { out.push({ kind: 'tools', key: 't-' + trail[0].id, list: trail }); trail = [] }
    out.push({ kind: m.role === 'user' ? 'user' : 'ai', key: 'm-' + m.id, msg: m })
  }
  if (trail.length) out.push({ kind: 'tools', key: 't-' + trail[0].id, list: trail })
  return out
})

const openPending = computed(() => (pending.value || []).filter((p) => p.status === 'pending'))

const QUICK = [
  '抓一下今天的 AI 热点',
  '分析一下现在能写什么',
  '把最近一篇改短一点',
  '现在用的是什么写作风格?',
]

// 工具名 → 中文。后端消息里存的是英文函数名,直接展示对用户没有意义。
const TOOL_CN = {
  fetch_hotspots: '抓取热点',
  analyze_hotspots: '分析热点',
  get_report: '读分析报告',
  plan_theses: '出候选论点',
  generate_article: '生成文章',
  list_articles: '查文章库',
  get_article: '读文章',
  propose_rewrite: '生成改写提案',
  set_writer_style: '改写作风格',
  set_article_type: '改论证姿态',
  list_templates: '看模板',
  set_template: '换格式模板',
  get_config: '读配置',
}
function toolCn(name) { return TOOL_CN[name] || name }

// 下拉里的会话标题:第一句话可能很长,截短一点,不然把整个下拉撑变形
function shortTitle(t) {
  const s = String(t || '').replace(/\s+/g, ' ').trim()
  return s.length > 14 ? s.slice(0, 14) + '…' : (s || '未命名')
}

async function doSend(text) {
  const t = (text ?? draft.value).trim()
  if (!t || busy.value) return
  draft.value = ''
  await send(t)
  await scrollBottom()
}

function onKey(e) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    doSend()
  }
}

async function scrollBottom() {
  await nextTick()
  if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight
}

async function onApply(p) {
  const ok = await applyPending(p.id)
  if (ok) toast(`已应用到文章 #${p.article_id}`)
  await scrollBottom()
}

async function onDiscard(p) {
  const ok = await discardPending(p.id)
  if (ok) toast('已丢弃这条提案')
}

async function newChat() {
  resetChat()
  await scrollBottom()
}

function toolArgs(m) {
  try { return JSON.stringify(JSON.parse(m.tool_args || '{}'), null, 0) } catch (_) { return m.tool_args || '' }
}

// 极简渲染:只认 **粗体**、`行内代码`、换行与「- 」列表。
// 不引 markdown 库 —— 模型输出我们可控,引一个库只为这点格式不值当。
function render(text) {
  const esc = String(text || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  return esc
    .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .split(/\n{2,}/)
    .map((blk) => {
      const lines = blk.split('\n')
      if (lines.every((l) => /^\s*([-*]|\d+\.)\s+/.test(l))) {
        return '<ul>' + lines.map((l) => '<li>' + l.replace(/^\s*([-*]|\d+\.)\s+/, '') + '</li>').join('') + '</ul>'
      }
      return '<p>' + lines.join('<br>') + '</p>'
    })
    .join('')
}

onMounted(async () => {
  if (!messages.value.length) await loadSessions()
  await scrollBottom()
})

watch(() => messages.value.length, scrollBottom)
</script>

<template>
  <div class="chat-wrap" :class="{ compact: props.compact }">
    <div class="chat-head">
      <div class="ch-title">
        对话
        <span v-if="!compact" class="ch-sub">抓取 · 分析 · 论点 · 生成 · 改写,说一句就行</span>
      </div>
      <div class="ch-actions">
        <select v-if="sessions.length" class="ch-sel" :value="sessionId"
                @change="(e) => openSession(e.target.value)">
          <option value="">历史对话…</option>
          <option v-for="s in sessions" :key="s.id" :value="s.id">
            {{ shortTitle(s.title) }} · {{ (s.updated_at || '').slice(5, 16) }}
          </option>
        </select>
        <button class="btn sm" @click="newChat">新对话</button>
      </div>
    </div>

    <div ref="listEl" class="chat-list">
      <div v-if="!items.length" class="ch-hero">
        <p class="ch-hero-t">想让机器干什么,直接说。</p>
        <p class="ch-hero-s">
          这套系统只做草稿与排版,<b>发布永远由你手动点</b>。
          改写会先给你看差异,确认后才落库。
        </p>
      </div>

      <template v-for="it in items" :key="it.key">
        <!-- 工具轨迹:折叠成一行小卡,失败标红 -->
        <div v-if="it.kind === 'tools'" class="trail">
          <details v-for="m in it.list" :key="m.id" class="trail-item" :class="{ bad: !m.tool_ok }">
            <summary>
              <span class="dot" :class="m.tool_ok ? 'ok' : 'bad'"></span>
              <span class="tr-name">{{ toolCn(m.tool_name) }}</span>
              <span class="tr-sum">{{ (m.content || '').slice(0, 90) }}</span>
            </summary>
            <pre class="tr-args">{{ toolArgs(m) }}</pre>
            <pre class="tr-out">{{ m.content }}</pre>
          </details>
        </div>

        <div v-else class="row" :class="it.kind">
          <div v-if="it.kind === 'ai'" class="bubble" v-html="render(it.msg.content)"></div>
          <div v-else class="bubble">{{ it.msg.content }}</div>
        </div>
      </template>

      <!-- 待确认提案:唯一会真正改文章的入口 -->
      <div v-for="p in openPending" :key="'p' + p.id" class="pending">
        <div class="pd-head">
          <b>改写待确认</b>
          <span class="pd-meta">
            文章 #{{ p.article_id }} · {{ FIELD_LABEL[p.field] || p.field }}
            · {{ p.before_text.length }} → {{ p.after_text.length }} 字
          </span>
        </div>
        <div class="pd-ins">你的要求:{{ p.instruction || '(无)' }}</div>
        <div class="pd-body">
          <div class="pd-col">
            <div class="pd-lab">改后(前 600 字)</div>
            <pre class="pd-text">{{ p.after_text.slice(0, 600) }}</pre>
          </div>
          <div class="pd-col" v-if="showBefore[p.id]">
            <div class="pd-lab">原文(前 600 字)</div>
            <pre class="pd-text">{{ p.before_text.slice(0, 600) }}</pre>
          </div>
        </div>
        <div class="pd-acts">
          <button class="btn sm primary" @click="onApply(p)">应用(写入文章)</button>
          <button class="btn sm" @click="showBefore = { ...showBefore, [p.id]: !showBefore[p.id] }">
            {{ showBefore[p.id] ? '收起原文' : '对照原文' }}
          </button>
          <button class="btn sm danger" @click="onDiscard(p)">丢弃</button>
          <span class="pd-hint">应用后文章状态回到「待审核」,还需要你去审一遍</span>
        </div>
      </div>

      <div v-if="busy" class="thinking">
        <span class="spin"></span>
        正在处理…<span class="el">{{ elapsed }}s</span>
        <span class="think-hint">抓取约 15 秒、生成 20~150 秒,先别走开</span>
      </div>

      <div v-if="error" class="ch-err">{{ error }}</div>
    </div>

    <div class="chat-input">
      <div class="quick">
        <button v-for="q in QUICK" :key="q" class="chip" :disabled="busy" @click="doSend(q)">{{ q }}</button>
      </div>
      <textarea
        v-model="draft" rows="2" class="ta" :disabled="busy"
        placeholder="说你想干什么,例如:抓一下今天的热点,挑一条写篇深度拆解,写完把开头改得更抓人(Enter 发送,Shift+Enter 换行)"
        @keydown="onKey"
      ></textarea>
      <div class="send-row">
        <span class="tip">只做草稿 · 绝不自动发布</span>
        <button class="btn primary" :disabled="busy || !draft.trim()" @click="doSend()">
          {{ busy ? '处理中…' : '发送' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.chat-wrap { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.chat-head {
  display: flex; align-items: center; justify-content: space-between;
  gap: 10px; padding: 0 0 10px; flex: 0 0 auto;
}
.ch-title {
  font-size: 15px; font-weight: 600; white-space: nowrap;
  display: flex; align-items: baseline; gap: 10px; min-width: 0;
}
.ch-sub {
  font-size: 12px; font-weight: 400; color: var(--text-mute);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.ch-actions { display: flex; align-items: center; gap: 8px; flex: 0 0 auto; }
/* 抽屉里横向空间紧:标题只留两个字,下拉再收窄 */
.chat-wrap.compact .ch-title { font-size: 13.5px; }
.chat-wrap.compact .ch-sel { width: 132px; }
.ch-sel {
  height: 26px; border: 1px solid var(--border); border-radius: 7px;
  background: var(--card); color: var(--text); font-size: 12px; font-family: inherit;
  padding: 0 6px; width: 190px; flex: 0 0 auto;
  overflow: hidden; text-overflow: ellipsis;
}

.chat-list {
  flex: 1; overflow-y: auto; min-height: 0;
  border: 1px solid var(--border); border-radius: 12px;
  background: var(--card); padding: 14px;
}
.ch-hero { padding: 34px 12px; }
.ch-hero-t { font-size: 15px; font-weight: 600; margin: 0 0 6px; }
.ch-hero-s { font-size: 12.5px; color: var(--text-sub); line-height: 1.7; margin: 0; }

.row { display: flex; margin: 8px 0; }
.row.user { justify-content: flex-end; }
.bubble {
  max-width: 78%; padding: 8px 12px; border-radius: 10px;
  font-size: 13px; line-height: 1.72; white-space: pre-wrap; word-break: break-word;
}
.row.user .bubble { background: var(--primary); color: #fff; border-bottom-right-radius: 3px; }
.row.ai .bubble { background: var(--surface-2); border: 1px solid var(--border); border-bottom-left-radius: 3px; }
.row.ai .bubble :deep(p) { margin: 0 0 7px; }
.row.ai .bubble :deep(p:last-child) { margin-bottom: 0; }
.row.ai .bubble :deep(ul) { margin: 4px 0 7px; padding-left: 18px; }
.row.ai .bubble :deep(li) { margin: 2px 0; }
.row.ai .bubble :deep(code) {
  background: var(--surface-3); padding: 1px 5px; border-radius: 4px;
  font-size: 12px; font-family: ui-monospace, Consolas, monospace;
}

.trail { margin: 6px 0 2px; display: flex; flex-direction: column; gap: 4px; }
.trail-item {
  border: 1px solid var(--border); border-radius: 8px; background: var(--surface-2);
  padding: 5px 9px; font-size: 12px;
}
.trail-item summary { cursor: pointer; display: flex; align-items: center; gap: 7px; }
.trail-item summary::-webkit-details-marker { display: none; }
.dot { width: 6px; height: 6px; border-radius: 50%; flex: 0 0 auto; }
.dot.ok { background: var(--success); }
.dot.bad { background: var(--danger); }
.tr-name { font-weight: 500; color: var(--text); }
.tr-sum {
  color: var(--text-mute); overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; flex: 1; font-family: ui-monospace, Consolas, monospace; font-size: 11.5px;
}
.tr-args, .tr-out {
  margin: 6px 0 0; padding: 7px 9px; background: var(--surface-3); border-radius: 6px;
  font-size: 11.5px; color: var(--text-sub); white-space: pre-wrap; word-break: break-all;
  max-height: 220px; overflow: auto; font-family: ui-monospace, Consolas, monospace;
}

.pending {
  margin: 12px 0; border: 1px solid var(--primary); border-left-width: 3px;
  border-radius: 10px; background: var(--primary-light); padding: 11px 13px;
}
.pd-head { display: flex; align-items: baseline; gap: 10px; font-size: 13px; }
.pd-meta { font-size: 11.5px; color: var(--text-sub); font-variant-numeric: tabular-nums; }
.pd-ins { font-size: 12px; color: var(--text-sub); margin: 6px 0 8px; }
.pd-body { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.pd-col { min-width: 0; }
.pd-lab { font-size: 11.5px; color: var(--text-mute); margin-bottom: 3px; }
.pd-text {
  margin: 0; max-height: 190px; overflow: auto; white-space: pre-wrap; word-break: break-word;
  font-size: 12px; line-height: 1.65; background: var(--card); border: 1px solid var(--border);
  border-radius: 7px; padding: 8px 9px; color: var(--text);
}
.pd-acts { display: flex; align-items: center; gap: 8px; margin-top: 9px; flex-wrap: wrap; }
.pd-hint { font-size: 11.5px; color: var(--text-mute); }

.thinking {
  display: flex; align-items: center; gap: 8px; font-size: 12.5px;
  color: var(--text-sub); padding: 10px 2px;
}
.spin {
  width: 12px; height: 12px; border-radius: 50%;
  border: 2px solid var(--border); border-top-color: var(--primary);
  animation: sp 0.8s linear infinite;
}
@keyframes sp { to { transform: rotate(360deg); } }
.el { font-variant-numeric: tabular-nums; color: var(--text-mute); }
.think-hint { font-size: 11.5px; color: var(--text-mute); }
.ch-err {
  margin: 10px 0; padding: 8px 11px; border-radius: 8px; font-size: 12.5px;
  background: var(--danger-light); color: var(--danger); border: 1px solid var(--danger);
}

.chat-input { padding-top: 10px; }
.quick { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.ta {
  width: 100%; box-sizing: border-box; resize: vertical; min-height: 58px;
  border: 1px solid var(--border-strong); border-radius: 10px; padding: 9px 11px;
  font-size: 13px; line-height: 1.6; font-family: inherit; color: var(--text);
  background: var(--card);
}
.ta:focus { outline: none; border-color: var(--primary); box-shadow: var(--ring); }
.send-row { display: flex; align-items: center; justify-content: space-between; margin-top: 8px; }
.tip { font-size: 11.5px; color: var(--text-mute); }
</style>
