<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { PhWarning } from '@phosphor-icons/vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberDialog from '@/components/ember/EmberDialog.vue'
import { useMcpStore } from '@/stores/mcp'

const props = defineProps<{ peerId: string }>()
const mcp = useMcpStore()
const open = ref(false)
const confirming = ref<number | null>(null)
const grant = computed(() => mcp.state?.grants.find((g) => g.id === confirming.value))
let timer: ReturnType<typeof setInterval>

function sync() {
  if (document.hidden) return
  void mcp.refresh()
}

function poll() {
  const state = mcp.state
  // 功能关闭且没有可显示内容时不必轮询；仍有授权时继续刷新，才能看到另一端的撤权。
  if (state && !state.enabled && !state.requests.length && !state.grants.length) return
  sync()
}

function show() {
  open.value = true
  confirming.value = null
  mcp.feedback = ''
  sync()
}

onMounted(() => {
  mcp.reset(props.peerId)
  sync()
  timer = setInterval(() => {
    poll()
  }, 5000)
  document.addEventListener('visibilitychange', sync)
  window.addEventListener('focus', sync)
})

onUnmounted(() => {
  clearInterval(timer)
  document.removeEventListener('visibilitychange', sync)
  window.removeEventListener('focus', sync)
  mcp.reset()
})
</script>

<template>
  <div v-if="mcp.state?.requests.length || mcp.state?.grants.length || mcp.state?.last_call" class="mcp">
    <EmberButton variant="text" @click="show">
      {{ mcp.state.requests.length ? '节假日查询待确认' : mcp.state.last_call ? '日历 · ' + mcp.state.last_call : '管理日历授权' }}
    </EmberButton>
  </div>
  <EmberDialog v-if="open" :title="grant ? '撤销日历授权？' : '节假日查询'" @close="open = false">
    <template v-if="grant">
      <p><PhWarning aria-hidden="true" /> 停止使用 {{ grant.provider }} 的这项授权。已发送的数据无法收回。</p>
      <EmberButton variant="secondary" :disabled="mcp.busy" @click="confirming = null">取消</EmberButton>
      <EmberButton variant="danger" :loading="mcp.busy" @click="mcp.change(grant.id, 'revoke')">确认撤销</EmberButton>
    </template>
    <template v-else>
      <p v-if="mcp.state?.last_call">最近一次 · {{ mcp.state.last_call }}</p>
      <p v-if="!mcp.feedback && !mcp.state?.requests.length && !mcp.state?.grants.length">
        申请已处理或过期，当前没有可用授权。
      </p>
      <section v-for="card in mcp.state?.requests" :key="card.id" class="mcp__card">
        <strong>{{ card.provider }}</strong>
        <p>仅发送地区代码 {{ card.region }} 和日期 {{ card.date }}，不发送聊天内容。</p>
        <p>持续授权后，这位搭子可在你询问其他日期时使用同一服务，可随时撤销。</p>
        <EmberButton :disabled="mcp.busy" @click="mcp.change(card.id, 'once')">仅本次允许</EmberButton>
        <EmberButton variant="secondary" :disabled="mcp.busy" @click="mcp.change(card.id, 'always')">持续允许</EmberButton>
        <EmberButton variant="text" :disabled="mcp.busy" @click="mcp.change(card.id, 'deny')">拒绝</EmberButton>
      </section>
      <section v-for="item in mcp.state?.grants" :key="item.id" class="mcp__card">
        <strong>{{ item.provider }} · {{ item.once ? '仅本次' : '持续授权' }}</strong>
        <EmberButton variant="danger" :disabled="mcp.busy" @click="confirming = item.id">撤销授权</EmberButton>
      </section>
    </template>
    <p v-if="mcp.feedback" role="status">{{ mcp.feedback }}</p>
  </EmberDialog>
</template>

<style scoped>
.mcp {
  text-align: center;
  background: var(--color-surface-card);
}
.mcp__card {
  display: grid;
  gap: var(--space-8);
  padding: var(--space-16);
  color: var(--color-text-primary);
  background: var(--color-surface-sunken);
  border-radius: var(--radius-lg);
}
p {
  margin: 0;
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
  color: var(--color-text-secondary);
}
</style>
