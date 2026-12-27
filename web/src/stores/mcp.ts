import { defineStore } from 'pinia'
import { ref } from 'vue'
import { parseApiError } from '@/api/error'
import * as api from '@/api/mcp'

export const useMcpStore = defineStore('mcp', () => {
  const state = ref<api.McpState | null>(null)
  const busy = ref(false)
  const feedback = ref('')
  let revision = 0
  let session = 0
  let peer = ''

  function reset(peerId = '') {
    ++session
    ++revision
    peer = peerId
    state.value = null
    busy.value = false
    feedback.value = ''
  }

  async function register(botId: number, msgId: string) {
    // 旧后端没有授权接口，登记失败不能把 IM 已发送的消息标成失败。
    if (state.value?.enabled === false) return
    await api.register(botId, msgId).catch(() => {})
  }

  async function refresh() {
    if (!peer || busy.value) return
    const current = ++revision
    try {
      const next = await api.fetchState()
      if (revision !== current) return
      state.value = `u${next.bot_user_id}` === peer ? next : null
    } catch {
      if (revision === current) state.value = null
    }
  }

  async function change(id: number, choice: api.McpChoice | 'revoke') {
    if (busy.value || !state.value) return
    const current = session
    const item = choice === 'revoke'
      ? state.value.grants.find((grant) => grant.id === id)
      : state.value.requests.find((card) => card.id === id && Date.parse(card.expires_at) > Date.now())
    if (!item) {
      feedback.value = '申请已处理或过期'
      await refresh()
      return
    }
    ++revision
    busy.value = true
    feedback.value = ''
    try {
      if (choice === 'revoke') await api.revoke(id)
      else await api.decide(id, choice)
      if (current === session) {
        feedback.value = choice === 'revoke' ? '已撤销授权'
          : choice === 'deny' ? '已拒绝本次查询' : '已授权，查询结果会发到会话中'
      }
    } catch (error) {
      if (current === session) feedback.value = parseApiError(error).message
    } finally {
      if (current === session) {
        state.value = null
        busy.value = false
        await refresh()
      }
    }
  }

  return { state, busy, feedback, reset, register, refresh, change }
})
