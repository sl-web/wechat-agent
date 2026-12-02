// 聊天状态:**模块级全局单例**。
//
// 为什么要单例:侧边栏「对话」页和右侧抽屉是同一段对话的两个入口。
// 如果各自 useState,用户在抽屉里问了半句、切到页面又开一个新会话,
// 上下文就断了 —— 而且写操作(改写提案)的 pending 会对不上。
//
// ⚠️ 与 pipeline.js 同一条经验:长的东西放模块级,组件卸载不能停轮询/丢状态。
import { ref, computed } from 'vue'
import { api } from './api.js'

export const messages = ref([])        // [{id, role, content, tool_name, tool_args, tool_ok, created_at}]
export const pending = ref([])         // 待确认提案
export const sessionId = ref('')
export const busy = ref(false)
export const busySince = ref(0)
export const error = ref('')
export const sessions = ref([])

// 工具轨迹不落进 messages 渲染成聊天气泡,而是挂在对应 assistant 消息上方。
// 但后端把 tool 消息也存进 chat_messages 了(为了回放),所以前端要分开:
export const toolTrail = computed(() => messages.value.filter((m) => m.role === 'tool'))
export const bubbles = computed(() => messages.value.filter(
  (m) => m.role === 'user' || m.role === 'assistant'
))

export function resetChat() {
  messages.value = []
  pending.value = []
  sessionId.value = ''
  error.value = ''
}

export async function loadSessions() {
  try {
    const r = await api.get('/chat/sessions')
    sessions.value = r.sessions || []
  } catch (_) { /* 列表拿不到不影响对话 */ }
}

export async function openSession(sid) {
  sessionId.value = sid
  const r = await api.get(`/chat/messages?session_id=${encodeURIComponent(sid)}&limit=200`)
  messages.value = r.messages || []
  pending.value = r.pending || []
}

export async function send(text) {
  const msg = (text || '').trim()
  if (!msg || busy.value) return
  busy.value = true
  busySince.value = Date.now()
  error.value = ''
  // 先乐观插入用户气泡,避免点发送后几秒钟界面毫无反应
  messages.value = [...messages.value, {
    id: 'local-' + Date.now(), role: 'user', content: msg, created_at: '',
  }]
  try {
    const r = await api.post('/chat/send', {
      session_id: sessionId.value || undefined,
      message: msg,
    })
    sessionId.value = r.session_id
    await openSession(r.session_id)
    await loadSessions()
  } catch (e) {
    error.value = e.message || String(e)
  } finally {
    busy.value = false
    busySince.value = 0
  }
}

export async function applyPending(pid) {
  try {
    await api.post('/chat/apply', { pending_id: pid })
    await openSession(sessionId.value)
    return true
  } catch (e) {
    error.value = e.message || String(e)
    return false
  }
}

export async function discardPending(pid) {
  try {
    await api.post('/chat/discard', { pending_id: pid })
    await openSession(sessionId.value)
    return true
  } catch (e) {
    error.value = e.message || String(e)
    return false
  }
}

// 抽屉开合状态放这里,「对话」页和顶栏按钮都能控制它
export const drawerOpen = ref(false)
export function toggleDrawer(v) {
  drawerOpen.value = v === undefined ? !drawerOpen.value : !!v
}

export const FIELD_LABEL = {
  body: '正文', title: '标题', lead: '导语', quote: '引语', cta: '结尾引导',
}
