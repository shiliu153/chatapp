import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http } from 'msw'
import { expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import FriendRequestsPage from '@/features/friends/FriendRequestsPage.vue'
import NotificationsPage from '@/features/notifications/NotificationsPage.vue'
import { useFriendsStore } from '@/stores/friends'
import { primevuePlugin } from '../support/ember'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

it('点好友申请通知直达收到的待处理列表,发出的历史请求晚到也不能覆盖它', async () => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { name: 'notifications', path: '/notifications', component: NotificationsPage },
      { name: 'friends-requests', path: '/friends/requests', component: FriendRequestsPage },
      { name: 'chat', path: '/chat/:peerId', component: { template: '<div />' } },
    ],
  })
  const pinia = freshPinia()
  const friends = useFriendsStore(pinia)
  friends.$patch({ direction: 'out', status: 'all' })
  const page = (results: unknown[]) => ({ count: results.length, next_cursor: null, results })
  const notification = {
    id: 42, kind: 'friend_request', text: '小明 申请加你为好友', is_read: false,
    created_at: new Date().toISOString(), actor: null, target: { kind: 'user', id: 7 },
  }
  let finishOld!: () => void
  const oldResponse = new Promise<void>((resolve) => { finishOld = resolve })
  const queries: string[] = []
  const markRead = vi.fn()
  server.use(
    http.get('/api/v1/notifications', () => HttpResponse.json(page([notification]))),
    http.post('/api/v1/notifications/read', async ({ request }) => {
      markRead(await request.json())
      return new HttpResponse(null, { status: 204 })
    }),
    http.get('/api/v1/notifications/unread_count', () => HttpResponse.json({ unread: 0 })),
    http.get('/api/v1/friends/requests', async ({ request }) => {
      const query = new URL(request.url).searchParams
      queries.push(`${query.get('direction')}/${query.get('status')}`)
      if (query.get('direction') === 'out') {
        await oldResponse
        return HttpResponse.json(page([]))
      }
      return HttpResponse.json(page([{
        id: 8, status: 'pending', message: '你好', created_at: notification.created_at,
        from_user: { user_id: 7, nickname: '小明', avatar_url: null },
        to_user: { user_id: 9, nickname: '我', avatar_url: null },
      }]))
    }),
  )

  const oldLoad = friends.load()
  await router.push({ name: 'notifications' })
  const w = mount(RouterView, {
    global: { plugins: [pinia, router, primevuePlugin], stubs: { RouterLink: true } },
  })
  await flushPromises()
  await w.get('.notifications__row').trigger('click')
  await flushPromises()
  finishOld()
  await oldLoad
  await flushPromises()

  expect(markRead).toHaveBeenCalledWith({ ids: [42] })
  expect(router.currentRoute.value.name).toBe('friends-requests')
  expect(queries).toEqual(['out/all', 'in/pending'])
  expect(w.get('.friend-requests__row').text()).toContain('小明')
  expect(w.get('.friend-requests__actions').text()).toContain('同意')
  w.unmount()
})
