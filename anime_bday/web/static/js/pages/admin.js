import { api, post, put, patch, remove } from '../api.js';
import { store, refresh, characterURL, statusName } from '../store.js';
import {
  el,
  button,
  link,
  field,
  input,
  select,
  textarea,
  empty,
  notice,
  actions,
  heading,
  optionsForStyles,
} from '../ui.js';
import { formDialog, confirmAction } from '../components/dialog.js';
import { redrawModal } from '../components/redraw_modal.js';
import { jobBanner } from '../components/job_banner.js';
import { dayField } from './today.js';

const tabs = [
  ['queue', '审批与队列'],
  ['order', '生日排期'],
  ['schedule', '定时与通知'],
  ['users', '用户与订阅'],
  ['system', '系统维护'],
];
const href = (tab, params = {}) => '#/admin?' + new URLSearchParams({ tab, ...params });
async function queuePage({ signal, query }) {
  const state = query.get('status') || 'pending';
  const resp = await api(
    '/admin/requests' + (state === 'all' ? '' : '?' + new URLSearchParams({ status: state })),
    { signal },
  );
  const filter = select(
    [
      ['pending', '待审批'],
      ['approved', '已采纳'],
      ['running', '运行中'],
      ['completed', '已完成'],
      ['rejected', '已驳回'],
      ['all', '全部'],
    ],
    state,
  );
  filter.addEventListener('change', () => {
    location.hash = href('queue', { status: filter.value });
  });
  const section = el('section', 'stack', heading('申请审批', field('筛选', filter)));
  if (!resp.requests.length) section.append(empty('当前没有此状态的申请。'));
  for (const r of resp.requests) {
    const kind = r.request_type === 'redraw_panel' ? '重绘第 ' + r.panel_index + ' 格' : '生成整套';
    const detail = el(
      'article',
      'box',
      el('span', 'eyebrow', '#' + r.id + ' · ' + r.requested_by_name + ' · ' + statusName(r.status)),
      el(
        'h3',
        '',
        link(
          (r.character_name || '角色 ' + r.character_id) + ' · ' + kind,
          characterURL(r.character_id, r.run_id),
        ),
      ),
      el('p', 'copy-text', r.comment || '未填写说明'),
    );
    if (r.thumb_url) {
      const img = el('img', 'request-thumb');
      img.src = r.thumb_url;
      img.alt = '申请重绘的当前图片';
      img.loading = 'lazy';
      detail.append(img);
    }
    if (r.review_note) detail.append(el('p', 'muted', r.review_note));
    if (['pending', 'approved'].includes(r.status)) {
      detail.append(
        actions(
          button(
            '采纳申请',
            async () => {
              if (r.request_type === 'redraw_panel') {
                const d = await api(
                  '/characters/' + r.character_id + '?' + new URLSearchParams({ run_id: r.run_id }),
                );
                const p = d.active_run?.panels?.find((p) => p.panel_index === r.panel_index);
                if (!p) throw new Error('找不到申请对应的分镜');
                redrawModal(d.active_run, p, r);
              } else {
                const mode = select([
                  ['manual', '手动审阅'],
                  ['auto', '自动生成'],
                ]);
                formDialog('采纳生成申请', [field('生成模式', mode)], '确认入队', async () => {
                  await post('/admin/requests/' + r.id + '/approve', { mode: mode.value });
                  notice('申请已入队');
                  refresh();
                });
              }
            },
            'button primary',
          ),
          button('驳回', () => {
            const note = textarea();
            formDialog('驳回申请', [field('给申请人的说明', note)], '确认驳回', async () => {
              await post('/admin/requests/' + r.id + '/reject', { review_note: note.value });
              refresh();
            });
          }),
        ),
      );
    }
    section.append(detail);
  }
  section.append(heading('待审套图'));
  if (!resp.pending_runs.length) section.append(empty('当前没有待确认的封面或成品。'));
  for (const r of resp.pending_runs)
    section.append(
      el(
        'div',
        'list-row',
        link(r.character_name, characterURL(r.character_id, r.id)),
        el('span', 'mono', r.date_str),
        el('span', 'status', r.status === 'awaiting_cover_confirm' ? '待确认封面' : '待审批成品'),
      ),
    );
  section.append(
    jobBanner(signal, {
      history: true,
      onChange: (jobs, prior) => {
        if (
          prior &&
          !document.querySelector('dialog[open]') &&
          jobs.some(
            (j) =>
              prior.has(j.id) &&
              prior.get(j.id) !== j.status &&
              ['completed', 'failed', 'interrupted'].includes(j.status),
          )
        )
          refresh();
      },
    }),
  );
  return section;
}
async function orderPage({ signal, query }) {
  const day = query.get('date') || store.today.slice(5);
  const path = '/admin/birthdays/' + encodeURIComponent(day) + '/order';
  const { characters } = await api(path, { signal });
  let rows = [...characters];
  const list = el('ol', 'rank-list'),
    save = button(
      '保存顺序',
      async () => {
        await put(path, { character_ids: rows.map((r) => r.id) });
        notice('排序已保存');
        refresh();
      },
      'button primary',
    );
  function draw() {
    list.replaceChildren();
    rows.forEach((r, i) => {
      const move = (by) => {
        [rows[i], rows[i + by]] = [rows[i + by], rows[i]];
        draw();
        list.children[i + by].querySelector('a')?.focus();
      };
      const up = button('上移', () => move(-1), 'button small'),
        down = button('下移', () => move(1), 'button small');
      up.disabled = i === 0;
      down.disabled = i === rows.length - 1;
      list.append(
        el(
          'li',
          'list-row',
          el('span', 'mono', String(i + 1).padStart(2, '0')),
          link(r.name_zh || r.name_full, characterURL(r.id)),
          actions(up, down),
        ),
      );
    });
  }
  draw();
  return el(
    'section',
    'stack',
    heading(
      '生日排期',
      dayField(day, (d) => {
        location.hash = href('order', { date: d });
      }),
    ),
    rows.length ? list : empty('这一天暂无收录角色。'),
    rows.length
      ? actions(
          save,
          button('恢复人气排序', () =>
            confirmAction('恢复人气排序', '将清除本日的手动排名。', '恢复排序', async () => {
              await put(path, { reset: true });
              refresh();
            }),
          ),
        )
      : null,
  );
}
async function schedulePage({ signal }) {
  const s = await api('/admin/scheduler', { signal });
  const ed = () => {
    const enabled = input('checkbox', s.enabled),
      lead = input('number', s.lead_days, { min: 0, max: 14, required: true }),
      top = input('number', s.top_z, { min: 1, max: 10, required: true }),
      rt = input('time', s.run_time, { required: true }),
      nt = input('time', s.notify_time, { required: true }),
      zone = input('text', s.timezone, { required: true }),
      style = select(optionsForStyles(store.presets), s.default_style_preset),
      auto = input('checkbox', s.auto_confirm_cover);
    formDialog(
      '编辑排期设置',
      [
        field('启用提前生成', enabled),
        field('提前天数', lead),
        field('生成时间', rt),
        field('每日角色数', top),
        field('默认风格', style),
        field('自动确认封面', auto),
        field('通知时间', nt),
        field('时区', zone),
      ],
      '保存设置',
      async () => {
        await put('/admin/scheduler', {
          enabled: enabled.checked,
          lead_days: lead.valueAsNumber,
          top_z: top.valueAsNumber,
          run_time: rt.value,
          notify_time: nt.value,
          timezone: zone.value,
          default_style_preset: style.value,
          auto_confirm_cover: auto.checked,
        });
        refresh();
      },
    );
  };
  const result = el('p', 'muted');
  const test = () => {
    const channel = select([
      ['email', '邮件'],
      ['webhook', 'Webhook'],
      ['all', '全部'],
    ]);
    const email = input('email', '', { placeholder: 'name@example.com' });
    formDialog(
      '测试通知',
      [field('渠道', channel), field('测试收件人', email)],
      '发送测试',
      async () => {
        if (channel.value !== 'webhook' && !email.value) throw new Error('请填写测试收件人');
        const res = await post('/admin/test-notify', { channel: channel.value, to_email: email.value });
        notice(
          res.mock
            ? 'Mock 模式，已模拟通知'
            : '邮件 ' +
                res.emails_sent +
                ' 封 · Webhook ' +
                res.webhooks_sent +
                ' 条' +
                (res.errors?.length ? ' · ' + res.errors.join('、') : ''),
        );
      },
    );
  };
  return el(
    'section',
    'stack',
    heading('定时与通知', button('编辑设置', ed)),
    el(
      'div',
      'box',
      el('p', 'eyebrow', s.timezone),
      el('h3', '', s.enabled ? '提前 ' + s.lead_days + ' 天 · 每日 ' + s.run_time : '提前生成已暂停'),
      el(
        'p',
        'muted',
        '每日 ' +
          s.top_z +
          ' 位 · ' +
          (s.auto_confirm_cover ? '自动确认封面' : '人工确认封面') +
          ' · 通知 ' +
          s.notify_time,
      ),
      el(
        'p',
        'muted',
        '心跳' +
          (s.heartbeat_running ? '运行中' : '未启动') +
          (s.next_trigger_at ? ' · 下次触发 ' + s.next_trigger_at : ''),
      ),
      actions(
        button('预览本次排期', async () => {
          const r = await post('/admin/scheduler/run-now', { dry_run: true });
          result.textContent =
            r.target_date +
            ' · ' +
            (r.character_ids.length ? '候选角色 ' + r.character_ids.join('、') : '暂无待生成角色');
        }),
        button('立即调度', () =>
          confirmAction(
            '立即调度',
            '按当前排期设置为符合条件的角色创建生成任务。',
            '确认调度',
            async () => {
              const r = await post('/admin/scheduler/run-now', { dry_run: false });
              result.textContent = r.target_date + ' · 已入队 ' + r.enqueued + ' 个角色';
            },
          ),
        ),
        button('测试通知', test),
      ),
      result,
    ),
  );
}
async function usersPage({ signal }) {
  const [{ users }, { subscribers }] = await Promise.all([
    api('/admin/users', { signal }),
    api('/admin/subscribers', { signal }),
  ]);
  const addUser = () => {
    const name = input('text', '', { required: true, autocomplete: 'off' }),
      pass = input('password', '', { required: true, autocomplete: 'new-password' });
    formDialog('新增会员', [field('用户名', name), field('初始密码', pass)], '创建账号', async () => {
      await post('/admin/users', { username: name.value, password: pass.value, role: 'member' });
      refresh();
    });
  };
  const addSub = () => {
    const email = input('email', '', { required: true }),
      nick = input('text');
    formDialog('新增邮件订阅', [field('邮箱', email), field('称呼', nick)], '保存订阅', async () => {
      await post('/admin/subscribers', { email: email.value, nickname: nick.value, is_active: true });
      refresh();
    });
  };
  const page = el('section', 'stack', heading('用户', button('新增会员', addUser)));
  for (const u of users) {
    const url = '/admin/users/' + u.id;
    page.append(
      el(
        'div',
        'list-row',
        el('strong', '', u.username),
        el(
          'span',
          'muted',
          (u.role === 'admin' ? '管理员' : '会员') + ' · ' + (u.is_active ? '启用' : '停用'),
        ),
        actions(
          button(
            '重置密码',
            () => {
              const pass = input('password', '', { required: true, autocomplete: 'new-password' });
              formDialog(
                '重置 ' + u.username + ' 的密码',
                [field('新密码', pass)],
                '重置',
                async () => {
                  await patch(url, { password: pass.value });
                  notice('密码已重置');
                  refresh();
                },
              );
            },
            'button small',
          ),
          button(
            u.is_active ? '停用' : '启用',
            () =>
              confirmAction(
                '更改账号状态',
                u.username + ' 将被' + (u.is_active ? '停用' : '启用') + '。',
                '确认',
                async () => {
                  await patch(url, { is_active: !u.is_active });
                  refresh();
                },
              ),
            'button small',
          ),
        ),
      ),
    );
  }
  page.append(heading('邮件订阅', button('新增订阅', addSub)));
  if (!subscribers.length) page.append(empty('尚无订阅人'));
  for (const s of subscribers)
    page.append(
      el(
        'div',
        'list-row',
        el('strong', '', s.email),
        el('span', 'muted', (s.nickname || '') + ' · ' + (s.is_active ? '订阅中' : '已退订')),
        button(
          '移除',
          () =>
            confirmAction('移除订阅', s.email, '确认移除', async () => {
              await remove('/admin/subscribers/' + s.id);
              refresh();
            }),
          'button small danger',
        ),
      ),
    );
  return page;
}
const bytes = (n) =>
  new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 }).format(n / 1024 / 1024) + ' MiB';
async function systemPage({ signal }) {
  const s = await api('/admin/system', { signal });
  const info = el('dl', 'metrics');
  for (const [k, v] of [
    ['Codex', s.codex.logged_in ? '已登录' : s.codex.installed ? '未登录' : '未安装'],
    ['收录角色', s.characters],
    ['生日覆盖', s.covered_days + ' / ' + s.total_days + ' 天'],
    ['数据用量', bytes(s.disk_used_bytes)],
    ['可用磁盘', bytes(s.disk_free_bytes)],
    ['历史重绘', bytes(s.previous_bytes)],
  ])
    info.append(el('div', 'metric', el('dt', '', k), el('dd', '', String(v))));
  return el(
    'section',
    'stack',
    heading('系统维护'),
    info,
    actions(
      button('同步角色库', () => {
        const limit = input('number', 4000, { min: 1, max: 4000, required: true }),
          days = input('number', 30, { min: 0, max: 366, required: true });
        formDialog(
          '同步角色库',
          [field('扫描角色上限', limit), field('补全未来天数', days)],
          '开始同步',
          async () => {
            await post('/admin/sync-characters', {
              limit: limit.valueAsNumber,
              enrich_days: days.valueAsNumber,
            });
            notice('同步已入队');
            location.hash = href('queue');
          },
        );
      }),
      button(
        '清理旧版本',
        () =>
          confirmAction('清理重绘历史', '将删除已归档的旧版原图及缩略图。', '确认清理', async () => {
            const r = await post('/admin/storage/cleanup');
            notice('已清理 ' + r.deleted_files + ' 个文件');
            refresh();
          }),
        'button danger',
      ),
    ),
  );
}
const views = {
  queue: queuePage,
  order: orderPage,
  schedule: schedulePage,
  users: usersPage,
  system: systemPage,
};
export async function admin(ctx) {
  if (store.role !== 'admin')
    return el('section', 'page', el('h1', '', '管理后台'), empty('此页面需要管理员账号。'));
  const tab = ctx.query.get('tab') || 'queue';
  const selected = Object.hasOwn(views, tab) ? tab : 'queue';
  const nav = el('nav', 'tabs');
  nav.setAttribute('aria-label', '管理功能');
  for (const [key, title] of tabs) {
    const a = link(title, href(key));
    if (key === selected) a.setAttribute('aria-current', 'page');
    nav.append(a);
  }
  return el(
    'div',
    'page',
    el('header', 'page-head', el('h1', '', '管理后台')),
    nav,
    await views[selected](ctx),
  );
}
