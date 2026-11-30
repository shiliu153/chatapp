/**
 * jsdom 缺口的兜底(只影响测试环境,不改变生产行为)。
 *
 * 为什么需要:jsdom 没有实现 `ResizeObserver`,而 `primevue/textarea` 的 `autoResize`
 * 在 `mounted` 里 `new ResizeObserver(...)`。少了这个桩,凡挂载 `EmberTextarea` 的用例
 * 都会在 **mount 阶段**抛 `ReferenceError: ResizeObserver is not defined` —— 那是环境缺口,
 * 不是断言失败,定位成本远高于写这十行。
 *
 * 桩实现是空操作:jsdom 里 `offsetParent` 恒为 null,`Textarea.resize()` 本来就会提前返回,
 * 所以「有没有真的观察尺寸」在单测里无从验证(真实高度自适应由 e2e / 手测兜)。
 */
class ResizeObserverStub implements ResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = ResizeObserverStub
}
