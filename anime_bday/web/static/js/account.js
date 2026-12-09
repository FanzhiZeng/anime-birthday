import { api, post, put } from './api.js';
import { store, refresh, statusName, characterURL } from './store.js';
import { el, field, input, button, actions, link, notice, empty } from './ui.js';
import { dialog, formDialog } from './components/dialog.js';

export async function account() {
  if (store.role === 'guest') {
    const name = input('text', '', { required: true, autocomplete: 'username' }),
      pass = input('password', '', { required: true, autocomplete: 'current-password' });
    formDialog('账号登录', [field('用户名', name), field('密码', pass)], '登录', async () => {
      await post('/auth/login', { username: name.value, password: pass.value });
      refresh();
    });
    return;
  }
  const [sub, requests] = await Promise.all([api('/me/subscription'), api('/requests/mine')]);
  const email = input('email', sub.email, { required: true }),
    nick = input('text', sub.nickname),
    active = input('checkbox', sub.is_active);
  const content = el(
    'div',
    'stack',
    el('p', 'eyebrow', store.role === 'admin' ? '管理员' : '会员'),
    el('h3', '', '每日生贺邮件'),
  );
  const form = el(
    'form',
    'form',
    field('邮箱', email),
    field('称呼', nick),
    field('接收每日邮件', active),
  );
  const save = el('button', 'button', '保存订阅');
  save.type = 'submit';
  form.append(save);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    const submitted = { email: email.value, nickname: nick.value, is_active: active.checked };
    try {
      await put('/me/subscription', submitted);
      if (email.value === submitted.email && nick.value === submitted.nickname && active.checked === submitted.is_active)
        box.dispatchEvent(new Event('dialog-clean'));
      notice('订阅已保存');
    } catch (err) {
      notice(err.message);
    } finally {
      save.disabled = false;
    }
  });
  content.append(form, el('h3', '', '我的申请'));
  if (!requests.requests.length) content.append(empty('暂无申请记录'));
  requests.requests.forEach((r) =>
    content.append(
      el(
        'article',
        'list-row',
        link(
          r.request_type === 'redraw_panel' ? '单图重绘' : '整套生贺',
          characterURL(r.character_id, r.run_id),
        ),
        el('span', 'status', statusName(r.status)),
        el('p', 'muted', r.review_note || r.comment),
      ),
    ),
  );
  const box = dialog(store.user.username, content, { edit: true });
  content.append(
    actions(
      button(
        '退出登录',
        async () => {
          await post('/auth/logout');
          box.close();
          if (!location.hash || location.hash === '#/') refresh();
          else location.hash = '/';
        },
        'button danger',
      ),
    ),
  );
}
