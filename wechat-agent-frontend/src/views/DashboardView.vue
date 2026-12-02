<script setup>
import { ref, onMounted, onActivated, computed, onUnmounted } from 'vue'
import { api } from '../api.js'
import { toast } from '../toast.js'
import {
  attachPipeline,
  isBusy,
  onPipelineDone,
  pipelineState,
  refreshStatus,
  runStage,
} from '../pipeline.js'

const data = ref(null)
const loading = ref(false)
const error = ref('')

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await api.get('/dashboard')
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

// ---- 流水线执行与进度 ----
// 状态全部交给全局单例(../pipeline.js):抓取/分析/生成动辄几分钟,
// 而切换标签会卸载本组件 —— 状态放这里就会"切走再回来什么都没在跑"。
// 本组件只负责把全局状态渲染出来,不再自己持有定时器。
const running = computed(() => pipelineState.running)
const progress = computed(() => pipelineState.progress)
const lastResult = computed(() => pipelineState.result)
const busy = computed(() => isBusy())
const showPanel = computed({
  get: () => pipelineState.panelOpen,
  set: (v) => { pipelineState.panelOpen = v },
})

// 兼容按钮签名:触发阶段走全局入口(内含"已有任务在执行"的拦截)
function triggerStage(stage, label) {
  return runStage(stage)
}

// 任务真正结束后刷新看板数据(订阅在 onUnmounted 时取消)
let offDone = null

// ---- 执行结果的人话总结 ----
const summary = computed(() => {
  const p = progress.value
  const r = lastResult.value
  if (!p || (!p.running && p.ok === null && !r)) return null
  if (p.running) return null
  const res = r || p.result || {}
  if (res.ok === false || p.ok === false) {
    return {
      ok: false,
      title: '执行未成功',
      error: res.error || p.error || '未知原因',
      hint: res.hint || p.hint || '',
    }
  }
  const parts = []
  if (res.crawled !== undefined) {
    parts.push(`抓到 ${res.crawled} 条 → 新入库 ${res.fetched} 条,${res.duplicated} 条已在库(重复)`)
    if (res.fetched === 0) {
      parts.push('RSS 源暂无新文章;同一批内容重复抓取不会增加「今日抓取」计数,这是 URL 去重的正常行为')
    }
  }
  if (res.scored !== undefined) parts.push(`评分落库 ${res.scored} 条`)
  if (res.clusters !== undefined) parts.push(`聚类 ${res.clusters} 个主题`)
  if (res.article_id) parts.push(`生成文章 #${res.article_id}`)
  if (res.backfilled !== undefined) parts.push(`回流 ${res.backfilled} 条`)
  if (res.cleaned !== undefined) parts.push(`清理 ${Object.values(res.cleaned || {}).reduce((a, b) => a + b, 0)} 条`)
  return { ok: true, title: '执行成功', error: '', hint: parts.join(';') }
})

const failedSources = computed(() => (lastResult.value && lastResult.value.source_failed) || [])

// ---- 竖排指标菜单 ----
const metricMap = [
  { key: 'fetch_today', label: '今日抓取', num: 'fetch_count', type: 'topic' },
  { key: 'analyzed_today', label: '今日分析', num: 'analyzed_today', type: 'topic' },
  { key: 'generated_today', label: '今日生成', num: 'generated_today', type: 'article' },
  { key: 'pending_review', label: '待处理稿件', num: 'pending_review', type: 'article' },
  { key: 'generation_failed', label: '生成失败/熔断', num: 'blacklist_or_fail', type: 'article' },
  { key: 'published', label: '累计已发布', num: 'published_total', type: 'article' },
  { key: 'backfilled', label: '回流数据条数', num: 'backfilled_total', type: 'article' },
]
const curKey = ref('fetch_today')
const curMetric = computed(() => metricMap.find((m) => m.key === curKey.value) || metricMap[0])
function pick(key) { curKey.value = key; loadMetric() }

// 流水线操作的三个分步按钮(原在左侧卡片里,现移到标题行)
const STAGE_BTNS = [
  { stage: 'fetch', label: '仅抓取' },
  { stage: 'analyze', label: '仅分析' },
  { stage: 'generate', label: '仅生成' },
]

// 任务链节点 → 指标明细。点节点即看该环节的条目,数字不再在左侧重复一遍。
const CHAIN_METRIC = {
  fetch: 'fetch_today',
  analyze: 'analyzed_today',
  generate: 'generated_today',
  review: 'pending_review',
  push: 'pending_review',      // 「待推送」没有独立明细,归到待处理稿件
  publish: 'published',
}
function pickChain(key) {
  const m = CHAIN_METRIC[key]
  if (m) pick(m)
}

// 明细
const detail = ref(null)
const detailLoading = ref(false)
async function loadMetric() {
  detailLoading.value = true
  detail.value = null
  try {
    detail.value = await api.get('/dashboard/metric/' + curKey.value)
  } catch (e) {
    toast('加载明细失败: ' + e.message, 'err')
  } finally {
    detailLoading.value = false
  }
}

const statusLabel = { generated: '已生成', pushed: '已推送', pending_review: '待审核', edited: '已编辑', approved: '已通过', rejected: '已驳回', published: '已发布', backfilled: '已回流', generation_failed: '生成失败' }
const sourceLabel = { wechat: '微信', douyin: '抖音', rss: 'RSS' }
function cellVal(row, col) {
  let v = row[col.key]
  if (col.badge === 'status') return statusLabel[v] || v
  if (col.key === 'source') return sourceLabel[v] || v
  return v
}
function statusCls(s) {
  const map = {
    generated: 'blue', pushed: 'amber', pending_review: 'amber', edited: 'blue',
    approved: 'green', rejected: 'red', published: 'green', backfilled: 'green', generation_failed: 'red',
  }
  return map[s] || 'gray'
}
function isLink(col) { return col.link === true }
function isDate(col) {
  return ['created_at', 'published_at', 'stat_date', 'analyzed_at', 'first_analyzed_at'].includes(col.key)
}

function fmt(n) { return n == null ? 0 : n }

function openInReview(row) {
  const aid = row && (row.article_id ?? row.id)
  if (!aid) return
  sessionStorage.setItem('articleBackTo', '#/dashboard')
  location.hash = '#/article/' + aid
}

// 任务链:环节状态图标
function chainIcon(node) {
  if (!node.last) return node.key === 'review' ? '·' : '·'
  return node.last.status === 'success' ? '✓' : '✕'
}
function chainCls(node) {
  if (!node.last) return 'gray'
  return node.last.status === 'success' ? 'green' : 'red'
}

onMounted(async () => {
  await load()
  await loadMetric()
  // 接管"可能已经在跑"的任务:从别的标签切回来也能看到进度
  await attachPipeline()
  offDone = onPipelineDone(async () => {
    await load()
    await loadMetric()
  })
})
// 注意:**不要**在这里停轮询 —— 轮询归全局所有,停了就看不到后台运行的任务了
onUnmounted(() => { if (offDone) offDone() })

// KeepAlive:切走再回来刷新数字(看板是只读的,刷新不会丢用户的东西);
// attachPipeline/onPipelineDone 只在 onMounted 挂一次,别在这里重复订阅。
let entered = false
onActivated(() => {
  if (entered) { load(); loadMetric() }
  entered = true
})
</script>

<template>
  <div class="page">
    <div class="page-title">
      运营看板
      <!-- 流水线操作从左侧大卡片移到标题行:它是一次性动作,不该占掉首屏 1/4 -->
      <div class="dash-actions">
        <button class="btn primary" :disabled="busy" @click="triggerStage('all', '一键流水线')">
          {{ running === 'all' ? '执行中…' : '一键流水线' }}
        </button>
        <button v-for="b in STAGE_BTNS" :key="b.stage" class="btn sm" :disabled="busy"
          @click="triggerStage(b.stage, b.label)">{{ b.label }}{{ running === b.stage ? '…' : '' }}</button>
        <span class="head-divider"></span>
        <button class="btn" @click="load(); loadMetric(); refreshStatus()" :disabled="loading">{{ loading ? '加载中…' : '刷新' }}</button>
      </div>
    </div>

    <div v-if="error" class="empty">加载失败: {{ error }} (请确认后端已启动, dev 端口 8000)</div>

    <div v-else-if="!data" class="empty">加载中…</div>

    <div v-else class="dash-layout">
      <section class="detail-area">
        <!-- 执行进度面板 -->
        <div v-if="showPanel && progress" class="card progress-card" :class="{ failed: summary && !summary.ok }">
          <div class="row between">
            <h3 style="margin:0;">
              执行进度 · {{ progress.label || STEP_LABEL[progress.stage] || '流水线' }}
              <span v-if="progress.running" class="badge blue" style="margin-left:8px;">执行中 {{ progress.elapsed }}s</span>
              <span v-else-if="progress.ok === true" class="badge green" style="margin-left:8px;">成功 · 耗时 {{ progress.elapsed }}s</span>
              <span v-else-if="progress.ok === false" class="badge red" style="margin-left:8px;">失败 · 耗时 {{ progress.elapsed }}s</span>
            </h3>
            <button class="btn sm" @click="showPanel = false">收起</button>
          </div>

          <!-- 阶段步骤 -->
          <div class="steps">
            <template v-for="(s, i) in progress.steps" :key="s.stage">
              <div class="step" :class="s.status">
                <span class="dot">
                  <template v-if="s.status === 'success'">✓</template>
                  <template v-else-if="s.status === 'failed'">✕</template>
                  <template v-else-if="s.status === 'running'">⟳</template>
                  <template v-else>○</template>
                </span>
                <div class="step-body">
                  <div class="step-name">{{ s.label }}</div>
                  <div class="step-detail">{{ s.detail || (s.status === 'pending' ? '等待中' : '') }}</div>
                </div>
              </div>
              <div v-if="i < progress.steps.length - 1" class="arrow">→</div>
            </template>
          </div>

          <!-- 结果 / 失败原因 -->
          <div v-if="summary" class="result" :class="summary.ok ? 'ok' : 'bad'">
            <strong>{{ summary.title }}</strong>
            <div v-if="summary.error" class="err-line">{{ summary.error }}</div>
            <div v-if="summary.hint" :class="summary.ok ? 'note-line' : 'hint-line'">
              {{ summary.ok ? '明细:' : '建议:' }}{{ summary.hint }}
            </div>
          </div>

          <!-- 逐源抓取明细 -->
          <div v-if="lastResult && lastResult.sources && lastResult.sources.length" class="sources">
            <div class="menu-title" style="padding-left:0;">信息源明细</div>
            <div class="row wrap">
              <span v-for="s in lastResult.sources" :key="s.name" class="src-chip" :class="s.ok ? 'ok' : 'bad'">
                {{ s.name }}:{{ s.ok ? s.count + ' 条' : '失败' }}<span class="src-cost">({{ s.elapsed }}s)</span>
              </span>
            </div>
            <div v-for="f in failedSources" :key="f.name" class="err-line" style="margin-top:6px;">
              ✕ {{ f.name }}:{{ f.error }}
            </div>
          </div>

          <!-- 实时日志 -->
          <div v-if="progress.logs && progress.logs.length" class="logs">
            <div v-for="(l, i) in progress.logs.slice(-6)" :key="i" class="log-line">
              <span class="log-t">{{ l.t.slice(11) }}</span>
              <span class="badge" :class="l.status === 'success' ? 'green' : (l.status === 'failed' ? 'red' : 'gray')">{{ l.label }}</span>
              <span class="log-d">{{ l.detail }}</span>
            </div>
          </div>
        </div>

        <!-- 任务链进度:同时充当"指标切换器" -->
        <!-- 原先左边另有一列「数据指标」,7 个数字里有 4 个和这里的节点完全相同,
             等于同一批数字在一屏里出现两次。现在点节点即切明细,数字只留一份。 -->
        <div class="card chain-card">
          <div class="row between">
            <h3 style="margin:0;">今日任务链<span class="meta" style="margin-left:8px;">{{ data.date }}</span></h3>
            <span class="chain-aside">
              <button class="link-btn" :class="{ on: curKey === 'generation_failed' }"
                @click="pick('generation_failed')">生成失败 {{ fmt(data.blacklist_or_fail) }}</button>
              <button class="link-btn" :class="{ on: curKey === 'backfilled' }"
                @click="pick('backfilled')">已回流 {{ fmt(data.backfilled_total) }}</button>
            </span>
          </div>
          <div class="chain">
            <template v-for="(c, i) in data.chain || []" :key="c.key">
              <div class="chain-node clickable"
                   :class="{ on: CHAIN_METRIC[c.key] === curKey, stuck: c.key === 'review' && c.count > 0 }"
                   @click="pickChain(c.key)">
                <div class="chain-top">
                  <span class="badge" :class="chainCls(c)">{{ chainIcon(c) }}</span>
                  <strong>{{ c.label }}</strong>
                </div>
                <div class="chain-count">{{ c.count }} <span class="unit">{{ c.unit }}</span></div>
                <div class="chain-last">
                  <template v-if="c.last">
                    {{ c.last.status === 'success' ? '最近成功' : '最近失败' }} {{ (c.last.finished_at || c.last.started_at || '').slice(5, 16) }}
                  </template>
                  <template v-else>待人工处理</template>
                </div>
              </div>
              <div v-if="i < (data.chain || []).length - 1" class="arrow">→</div>
            </template>
          </div>
        </div>

        <!-- 指标明细 -->
        <div class="card">
          <div class="row between">
            <h3 style="margin:0;">{{ curMetric.label }}<span v-if="detail" class="meta" style="margin-left:8px;">共 {{ detail.total }} 条</span></h3>
            <span class="meta">{{ detailLoading ? '加载中…' : '' }}</span>
          </div>
          <div v-if="detail && detail.note" class="filter-note">{{ detail.note }}</div>
          <div v-if="detail && detail.title && detail.title !== curMetric.label" class="meta" style="margin-top:2px;">{{ detail.title }}</div>
          <div v-if="detailLoading" class="empty">加载中…</div>
          <div v-else-if="!detail || !detail.rows.length" class="empty">暂无数据</div>
          <div v-else style="overflow:auto; max-height:52vh; margin-top:8px;">
            <table>
              <thead>
                <tr>
                  <th v-for="c in detail.cols" :key="c.key">{{ c.label }}</th>
                  <th v-if="curMetric.type === 'article'">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, i) in detail.rows" :key="i">
                  <td v-for="c in detail.cols" :key="c.key">
                    <a v-if="isLink(c) && row[c.key]" :href="row[c.key]" target="_blank">{{ row[c.key] }}</a>
                    <span v-else-if="c.badge === 'status'" class="badge" :class="statusCls(row[c.key])">{{ statusLabel[row[c.key]] || row[c.key] }}</span>
                    <span v-else-if="c.key === 'source'" class="badge blue">{{ sourceLabel[row[c.key]] || row[c.key] }}</span>
                    <span v-else-if="isDate(c)">{{ row[c.key] || '—' }}</span>
                    <span v-else>{{ cellVal(row, c) ?? '—' }}</span>
                  </td>
                  <td v-if="curMetric.type === 'article'"><button class="btn sm primary" @click="openInReview(row)">查看全文/处理</button></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
/* 单列:左侧那份指标列表已经并入任务链,不再需要两栏 */
.dash-layout { display: block; }
.menu-title { font-size: 11px; color: var(--text-mute); padding: 10px 6px 6px; letter-spacing: 0.04em; }
.detail-area { display: flex; flex-direction: column; gap: 14px; }

/* 标题行操作区 */
.dash-actions { display: flex; align-items: center; gap: 6px; margin-left: auto; flex-wrap: wrap; }
.head-divider { width: 1px; height: 18px; background: var(--border); margin: 0 4px; }
/* 外层用 gap 排版,卡片自带的 margin-bottom 会变成双倍间距 */
.detail-area .card { margin-bottom: 0; }

/* 进度面板 */
.progress-card { border-left: 3px solid var(--primary); }
.progress-card.failed { border-left-color: var(--danger); }
.steps { display: flex; align-items: stretch; gap: 6px; flex-wrap: wrap; margin-top: 12px; }
.step { display: flex; gap: 8px; align-items: flex-start; padding: 9px 12px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-3); min-width: 150px; }
.step .dot { font-weight: 700; font-size: 13px; color: var(--text-mute); }
.step.running { border-color: var(--primary); background: var(--primary-soft); }
.step.running .dot { color: var(--primary); }
.step.success { border-color: #b7e2ce; background: var(--success-light); }
.step.success .dot { color: var(--success); }
.step.failed { border-color: #f0c6c3; background: var(--danger-light); }
.step.failed .dot { color: var(--danger); }
.step-name { font-size: 12.5px; font-weight: 600; }
.step-detail { font-size: 11px; color: var(--text-sub); margin-top: 2px; max-width: 230px; }
.arrow { align-self: center; color: var(--text-mute); font-size: 12px; }
.result { margin-top: 12px; padding: 10px 12px; border-radius: var(--radius-sm); font-size: 13px; border: 1px solid var(--border); }
.result.ok { background: var(--success-light); border-color: #b7e2ce; color: #0a5c3f; }
.result.bad { background: var(--danger-light); border-color: #f0c6c3; color: #8f2722; }
.err-line { color: var(--danger); font-size: 12px; margin-top: 4px; word-break: break-all; }
.hint-line { color: var(--warn); font-size: 12px; margin-top: 4px; }
.note-line { color: var(--success); font-size: 12px; margin-top: 4px; }
.filter-note {
  margin-top: 8px; font-size: 11.5px; color: var(--primary);
  background: var(--primary-light); border-radius: 6px; padding: 4px 10px; display: inline-block;
}
.sources { margin-top: 14px; }
.src-chip {
  display: inline-block; font-size: 11.5px; padding: 2px 9px; border-radius: 20px;
  margin: 2px 6px 2px 0; border: 1px solid var(--border);
  color: var(--text-sub); background: var(--surface-3); font-variant-numeric: tabular-nums;
}
.src-chip.ok { background: var(--success-light); border-color: #b7e2ce; color: var(--success); }
.src-chip.bad { background: var(--danger-light); border-color: #f0c6c3; color: var(--danger); }
.src-cost { color: var(--text-mute); margin-left: 3px; }
.logs { margin-top: 14px; border-top: 1px solid var(--border); padding-top: 10px; }
.log-line { display: flex; gap: 8px; align-items: center; font-size: 12px; padding: 2px 0; }
.log-t { color: var(--text-mute); font-variant-numeric: tabular-nums; }
.log-d { color: var(--text-sub); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* 任务链 */
/* 用 grid 而不是 flex:链路节点数量是数据决定的(实测有 6 个),
   flex 的 min-width 一超宽就变成"5 个一行 + 1 个独占一行",很难看。
   grid 的 auto-fit 会自动均分,窄屏也能整齐降级。
   节点之间的 → 箭头在换列之后会指向错误的方向,所以直接隐藏。 */
.chain {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(118px, 1fr));
  gap: 8px;
  margin-top: 12px;
}
.chain .arrow { display: none; }
.chain-node { border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 11px 12px; background: var(--surface-3); }
/* 节点本身是"指标切换器":可点、可选。选中用浅底 + 主色边,不用实心块 */
.chain-node.clickable { cursor: pointer; transition: border-color 0.12s ease, background 0.12s ease; }
.chain-node.clickable:hover { border-color: var(--border-strong); background: var(--card); }
.chain-node.on { border-color: var(--primary); background: var(--primary-soft); }
/* 待审核积压:唯一值得加警示色的环节 —— 它卡住,后面全不流动 */
.chain-node.stuck { border-color: var(--warn); background: var(--warn-light); }
.chain-node.stuck.on { border-color: var(--primary); background: var(--primary-soft); }
.chain-aside { display: flex; align-items: center; gap: 12px; }
.link-btn {
  border: 0; background: none; cursor: pointer; padding: 2px 0;
  font-size: 12px; color: var(--text-mute); font-family: inherit;
  font-variant-numeric: tabular-nums;
}
.link-btn:hover { color: var(--primary); }
.link-btn.on { color: var(--primary); font-weight: 600; }
.chain-top { display: flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--text-sub); }
.chain-top strong { color: var(--text); font-weight: 600; }
.chain-count { font-size: 21px; font-weight: 600; margin: 6px 0 2px; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
.chain-count .unit { font-size: 11.5px; font-weight: 400; color: var(--text-mute); letter-spacing: 0; }
.chain-last { font-size: 11px; color: var(--text-mute); }

@media (max-width: 860px) {
  .dash-actions { margin-left: 0; width: 100%; margin-top: 8px; }
  .head-divider { display: none; }
}
</style>
