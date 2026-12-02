<script setup>
// 全局统一的时间范围选择器。
//
// 为什么要抽成组件:分析报告、文章库、数据回流都要用,而"今天"到底怎么算必须
// 各处一致 —— 否则一个页面说今日 57 条、另一个说今日 3 篇,用户没法对账。
// 取值与后端 app/core/daterange.py 的白名单严格对应。
//
// 支持两种模式:
//   ① 快捷区间(今天 / 近 7 天 / 近 30 天 / 全部)
//   ② 自定义区间:选起止日期,起止同一天即"单日"。
import { computed, ref, watch } from 'vue'

const RANGES = [
  { v: 'today', t: '今天' },
  { v: '7d', t: '近 7 天' },
  { v: '30d', t: '近 30 天' },
  { v: 'all', t: '全部时间' },
]

const props = defineProps({
  modelValue: { type: String, default: 'today' },
  // 自定义区间的起止(YYYY-MM-DD)。只在本组件内部维护,变更时随 change 一起抛出。
  from: { type: String, default: '' },
  to: { type: String, default: '' },
  hint: { type: String, default: '' },
})

const emit = defineEmits(['update:modelValue', 'update:from', 'update:to', 'change'])

const open = ref(props.modelValue === 'custom')
const innerFrom = ref(props.from || '')
const innerTo = ref(props.to || '')

watch(() => props.modelValue, (v) => { if (v === 'custom') open.value = true })
watch(() => props.from, (v) => { innerFrom.value = v || '' })
watch(() => props.to, (v) => { innerTo.value = v || '' })

const isCustom = computed(() => props.modelValue === 'custom')

// 自定义区间的合法性:两端都填且顺序反了,提示一下(后端会自动交换,这里只是让人看见)
const reversed = computed(
  () => !!(innerFrom.value && innerTo.value && innerFrom.value > innerTo.value)
)

function pick(key) {
  open.value = false
  emit('update:modelValue', key)
  emit('change')
}

function openCustom() {
  open.value = true
  // 首次进自定义:给一个合理的默认窗口(近 7 天),避免两个空输入框让人不知道填什么
  if (!innerFrom.value && !innerTo.value) {
    const end = new Date()
    const start = new Date(end.getTime() - 6 * 86400000)
    innerFrom.value = fmt(start)
    innerTo.value = fmt(end)
  }
  emit('update:modelValue', 'custom')
  emit('update:from', innerFrom.value)
  emit('update:to', innerTo.value)
  emit('change')
}

function fmt(d) {
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

function applyCustom() {
  emit('update:modelValue', 'custom')
  emit('update:from', innerFrom.value)
  emit('update:to', innerTo.value)
  emit('change')
}

function quickSingle(kind) {
  const d = new Date()
  if (kind === 'yesterday') d.setDate(d.getDate() - 1)
  const day = fmt(d)
  innerFrom.value = day
  innerTo.value = day
  open.value = true
  applyCustom()
}
</script>

<template>
  <div class="range-picker">
    <span class="rp-label">时间范围</span>

    <button v-for="r in RANGES" :key="r.v" class="chip"
      :class="{ active: modelValue === r.v && !open }"
      @click="pick(r.v)">{{ r.t }}</button>

    <button class="chip" :class="{ active: isCustom }" @click="openCustom">自定义</button>

    <span v-if="hint" class="rp-hint">{{ hint }}</span>

    <!-- 自定义区间:展开成一行,不弹浮层(浮层在窄屏上会被裁掉) -->
    <div v-if="open" class="custom-row">
      <span class="cr-label">从</span>
      <input class="cr-input" type="date" v-model="innerFrom" @change="applyCustom" />
      <span class="cr-label">到</span>
      <input class="cr-input" type="date" v-model="innerTo" @change="applyCustom" />
      <button class="cr-quick" @click="quickSingle('yesterday')">昨天</button>
      <button class="cr-quick" @click="quickSingle('today')">仅今天</button>
      <span v-if="reversed" class="cr-warn">起止顺序已自动调换</span>
    </div>
  </div>
</template>

<style scoped>
.range-picker {
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
}
.rp-label { font-size: 12px; color: var(--text-sub); font-weight: 500; }
.rp-hint { font-size: 12px; color: var(--text-mute); }

/* 与文章库的筛选 chip 保持同一套外观,免得两个页面各长一样 */
.chip {
  border: 1px solid var(--border);
  background: var(--card);
  padding: 4px 12px;
  border-radius: 20px;
  cursor: pointer;
  font-size: 12.5px;
  color: var(--text-sub);
  font-family: inherit;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  transition: border-color 0.12s ease, background 0.12s ease, color 0.12s ease;
}
.chip:hover { border-color: var(--primary); color: var(--primary); }
.chip.active {
  border-color: var(--primary);
  background: var(--primary-light);
  color: var(--primary);
  font-weight: 600;
}

.custom-row {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  padding: 6px 10px; border: 1px solid var(--border);
  border-radius: 10px; background: var(--surface-2);
}
.cr-label { font-size: 12px; color: var(--text-sub); }
.cr-input {
  border: 1px solid var(--border); border-radius: 6px;
  padding: 3px 7px; font-size: 12.5px; font-family: inherit;
  color: var(--text); background: var(--card);
  font-variant-numeric: tabular-nums;
}
.cr-input:focus { outline: none; border-color: var(--primary); }
.cr-quick {
  border: 1px solid var(--border); background: var(--card);
  border-radius: 6px; padding: 3px 9px; cursor: pointer;
  font-size: 12px; color: var(--text-sub); font-family: inherit;
}
.cr-quick:hover { border-color: var(--primary); color: var(--primary); }
.cr-warn { font-size: 11.5px; color: var(--warn); }
</style>
