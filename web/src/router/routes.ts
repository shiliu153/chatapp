import type { RouteRecordRaw } from 'vue-router'

/** 页面组件一律懒加载:首屏只加载当前路由需要的代码。 */
export const routes: RouteRecordRaw[] = [
  {
    // 根路径必须有落点:登录态直接访问 `/` 时守卫不会重定向(没有匹配到任何路由),
    // RouterView 会渲染成空白页(2026-10-26 生产手测发现)。
    // 重定向到 home 后由守卫决定:未登录 → login,已登录 → discovery。
    path: '/',
    redirect: { name: 'home' },
  },
  {
    path: '/login',
    name: 'login',
    component: () => import('@/features/auth/LoginPage.vue'),
    meta: { public: true },
  },
  {
    path: '/legal/agreement',
    name: 'legal-agreement',
    component: () => import('@/features/legal/LegalPage.vue'),
    props: { kind: 'agreement' },
    meta: { public: true },
  },
  {
    path: '/legal/privacy',
    name: 'legal-privacy',
    component: () => import('@/features/legal/LegalPage.vue'),
    props: { kind: 'privacy' },
    meta: { public: true },
  },
  {
    path: '/mobile-guard',
    name: 'mobile-guard',
    component: () => import('@/layouts/MobileGuard.vue'),
    meta: { public: true },
  },
  {
    path: '/banned',
    name: 'banned',
    component: () => import('@/features/shell/BannedPage.vue'),
    meta: { public: true },
  },
  {
    path: '/onboarding',
    name: 'onboarding',
    component: () => import('@/features/onboarding/OnboardingPage.vue'),
  },
  {
    path: '/home',
    component: () => import('@/layouts/DesktopShell.vue'),
    children: [
      // 名字给「空路径子路由」而不是父级:否则 Vue Router 报 R0103 ——
      // 用父级的名字跳转不会渲染这个空路径子路由
      { path: '', name: 'home', redirect: { name: 'discovery' } },
      {
        path: 'discovery',
        name: 'discovery',
        component: () => import('@/features/discovery/DiscoveryPage.vue'),
      },
      {
        path: 'square',
        name: 'square',
        component: () => import('@/features/square/SquarePage.vue'),
      },
      { path: 'chats', name: 'chats', component: () => import('@/features/chat/ChatsPage.vue') },
      { path: 'mine', name: 'mine', component: () => import('@/features/profile/MyProfilePage.vue') },
    ],
  },
  {
    path: '/search',
    name: 'search',
    component: () => import('@/features/chat/SearchPage.vue'),
  },
  {
    path: '/chat/:peerId',
    name: 'chat',
    component: () => import('@/features/chat/ChatPage.vue'),
    props: true,
  },
  {
    path: '/users/:id',
    name: 'user-profile',
    component: () => import('@/features/profile/UserProfilePage.vue'),
    props: true,
  },
  {
    path: '/posts/compose',
    name: 'post-compose',
    component: () => import('@/features/square/PostComposePage.vue'),
  },
  {
    path: '/my-posts',
    name: 'my-posts',
    component: () => import('@/features/square/MyPostsPage.vue'),
  },
  {
    path: '/posts/:id',
    name: 'post-detail',
    component: () => import('@/features/square/PostDetailPage.vue'),
    props: true,
  },
  {
    // 点赞列表(批次 U,feed.md §5.16):卡片上「♥ 的数字」点进来
    path: '/posts/:id/likes',
    name: 'post-likes',
    component: () => import('@/features/square/PostLikesPage.vue'),
    props: true,
  },
  {
    // 我的收藏(批次 U,feed.md §5.19):设置页「我的动态」旁边的入口
    path: '/favorites',
    name: 'favorites',
    component: () => import('@/features/square/FavoritesPage.vue'),
  },
  {
    path: '/stats',
    name: 'stats',
    component: () => import('@/features/stats/StatsPage.vue'),
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('@/features/settings/SettingsPage.vue'),
  },
  {
    path: '/settings/blocks',
    name: 'settings-blocks',
    component: () => import('@/features/settings/BlockedUsersPage.vue'),
  },
  {
    path: '/settings/devices',
    name: 'settings-devices',
    component: () => import('@/features/settings/DevicesPage.vue'),
  },
  {
    path: '/settings/notifications',
    name: 'settings-notifications',
    component: () => import('@/features/settings/NotificationSettingsPage.vue'),
  },
  {
    path: '/settings/about',
    name: 'settings-about',
    component: () => import('@/features/settings/AboutPage.vue'),
  },
  {
    // 「Ta 的记忆」(P2 / T14):聊天页「更多」菜单与设置页「感情 bot」两个入口都指向它。
    // 路径放在 /bot 下而不是 /settings:它不是设置项,而是「这一段关系」的二级页。
    path: '/bot/memories',
    name: 'bot-memories',
    component: () => import('@/features/bot/MemoriesPage.vue'),
  },
  {
    path: '/settings/feedback',
    name: 'settings-feedback',
    component: () => import('@/features/settings/FeedbackPage.vue'),
  },
  {
    path: '/likes',
    name: 'likes',
    component: () => import('@/features/discovery/LikesPage.vue'),
  },
  {
    // 好友申请收件箱(W1,discovery.md §3.14):侧栏「好友」入口
    path: '/friends/requests',
    name: 'friends-requests',
    component: () => import('@/features/friends/FriendRequestsPage.vue'),
  },
  {
    // 我的邀请二维码(W1,users.md §2.15):好友申请页右上角与「我」页的入口。
    // Web **只展示**、不扫码(设计决策 4),所以没有对应的 /friends/scan 路由。
    path: '/friends/qr',
    name: 'friends-qr',
    component: () => import('@/features/friends/MyQrPage.vue'),
  },
  {
    path: '/visits',
    name: 'visits',
    component: () => import('@/features/discovery/VisitsPage.vue'),
  },
  {
    path: '/notifications',
    name: 'notifications',
    component: () => import('@/features/notifications/NotificationsPage.vue'),
  },
  {
    path: '/profile/edit',
    name: 'profile-edit',
    component: () => import('@/features/profile/ProfileEditPage.vue'),
  },
  {
    path: '/preference',
    name: 'preference',
    component: () => import('@/features/profile/PreferencePage.vue'),
  },
]
