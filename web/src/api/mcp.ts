import { http } from './http'
import type { components } from './schema'

export type McpState = components['schemas']['McpState']
export type McpChoice = components['schemas']['McpDecisionRequest']['choice']

export async function fetchState(): Promise<McpState> {
  return (await http.get<McpState>('/bots/mcp')).data
}

export async function register(botId: number, msgId: string) {
  await http.post('/bots/mcp/requests', { bot_user_id: botId, msg_id: msgId })
}

export async function decide(id: number, choice: McpChoice) {
  await http.post(`/bots/mcp/requests/${id}/decision`, { choice })
}

export async function revoke(id: number) {
  await http.delete(`/bots/mcp/grants/${id}`)
}
