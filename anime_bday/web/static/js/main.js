import { route } from './router.js';
import { session, store, refresh } from './store.js';
import { el, button, notice } from './ui.js';
import { account } from './account.js';

const main = document.querySelector('main');
const accountButton = document.getElementById('account');
let current;
async function render() {
  current?.abort();
  const controller = new AbortController();
  current = controller;
  const signal = controller.signal;
  const ctx = route();
  document.querySelectorAll('dialog[open]').forEach((box) => box.close());
  main.setAttribute('aria-busy', 'true');
  main.replaceChildren(el('p', 'loading', '正在打开画册…'));
  accountButton.disabled = true;
  try {
    await session(signal);
    accountButton.textContent = store.user?.username || '登录';
    accountButton.disabled = false;
    document.querySelector('[data-page="admin"]').hidden = store.role !== 'admin';
    for (const a of document.querySelectorAll('[data-page]')) {
      if (a.dataset.page === ctx.page) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    }
    const view = await ctx.view({ ...ctx, signal });
    signal.throwIfAborted();
    main.replaceChildren(view);
    document.title = (view.querySelector('h1')?.textContent || ctx.title) + ' · 生贺画册';
    main.focus({ preventScroll: true });
  } catch (e) {
    if (signal.aborted) return;
    main.replaceChildren(
      el(
        'section',
        'box',
        el('h1', '', '暂时无法打开'),
        el('p', 'form-error', e.message),
        button('重试', render),
      ),
    );
  } finally {
    if (!signal.aborted) main.removeAttribute('aria-busy');
  }
}
accountButton.addEventListener('click', async () => {
  accountButton.disabled = true;
  try {
    await account();
  } catch (e) {
    notice(e.message);
  } finally {
    accountButton.disabled = false;
  }
});
document.querySelector('.skip').addEventListener('click', (e) => {
  e.preventDefault();
  main.focus();
});
window.addEventListener('hashchange', () => {
  window.scrollTo(0, 0);
  render();
});
window.addEventListener('gallery-refresh', render);
window.addEventListener('session-expired', () => {
  if (store.role !== 'guest') {
    store.role = 'guest';
    store.user = null;
    store.authenticated = false;
    accountButton.textContent = '登录';
    document.querySelector('[data-page="admin"]').hidden = true;
    const box = document.querySelector('dialog[open]');
    if (box) {
      const expiredPage = current;
      expiredPage?.abort();
      main.replaceChildren();
      box.addEventListener('close', () => {
        if (current === expiredPage) refresh();
      }, { once: true });
    } else refresh();
    notice('登录已过期，请重新登录');
  }
});
window.addEventListener('pageshow', (e) => {
  if (e.persisted) refresh();
});
render();
