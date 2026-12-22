// 草稿仅存于本页内存，按举报编号隔离，离开后台时不写入浏览器存储。
(() => {
  const drafts = new Map();
  const error = document.querySelector('#request-error');
  const menu = document.querySelector('.menu-toggle');

  menu.addEventListener('click', () => {
    menu.setAttribute('aria-expanded', String(menu.getAttribute('aria-expanded') !== 'true'));
  });

  document.addEventListener('click', event => {
    if (event.target.closest('[data-open-ban]')) document.querySelector('#ban-dialog').showModal();
    if (event.target.closest('[data-close-ban]')) document.querySelector('#ban-dialog').close();
    if (!event.target.closest('.type-filter')) document.querySelector('.type-filter')?.removeAttribute('open');
  });

  document.addEventListener('input', event => {
    if (event.target.matches('#resolve textarea')) {
      drafts.set(event.target.closest('#report-panel').dataset.id, event.target.value);
    }
  });

  // 表单回车提交也要确认。已有 hx-confirm 的 PIN 重置由 HTMX 自行处理。
  document.addEventListener('submit', event => {
    const button = event.submitter;
    if (!button || event.target.closest('dialog, [hx-confirm]')) return;
    const question = button.dataset.confirm;
    if (question && !window.confirm(question)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);

  function syncReview() {
    const review = document.querySelector('#review');
    if (!review) return;
    const badge = document.querySelector('[data-badge="reports"]');
    badge.hidden = review.dataset.pending === '0';
    badge.textContent = badge.hidden ? '' : review.dataset.pending;
    const panel = document.querySelector('#report-panel');
    const note = panel?.querySelector('textarea[name=note]');
    if (note) note.value = drafts.get(panel.dataset.id) || '';
    const selected = review.querySelector('.inbox-row[aria-current]');
    selected?.scrollIntoView({block: 'nearest'});
  }

  syncReview();
  document.addEventListener('htmx:beforeRequest', () => { error.hidden = true; });
  document.addEventListener('htmx:afterSettle', event => {
    if (event.target.id === 'review') syncReview();
    if (event.target.id !== 'report-panel') return;
    const panel = event.target;
    if (!panel.hasAttribute('data-resolved')) {
      syncReview();
      return;
    }
    drafts.delete(panel.dataset.id);
    // 只有结案成功才切换，顺序沿用当前筛选；最后一条处理完后回到原队列。
    const header = document.querySelector('.case .review-head');
    const link = header.querySelector('[rel=next]') || header.querySelector('[rel=prev]') ||
      header.querySelector('.back');
    link.click();
  });

  function showError() {
    document.querySelector('#ban-dialog')?.close();
    error.textContent = '请求未完成，请刷新页面核对当前状态后再试。';
    error.hidden = false;
  }
  document.addEventListener('htmx:responseError', showError);
  document.addEventListener('htmx:sendError', showError);
})();
