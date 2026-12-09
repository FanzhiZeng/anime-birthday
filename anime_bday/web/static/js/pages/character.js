import { api, post, patch, remove, runPath } from '../api.js';
import { store, refresh, characterURL, styleName, statusName } from '../store.js';
import {
  el,
  actions,
  field,
  heading,
  input,
  select,
  textarea,
  button,
  link,
  picture,
  empty,
  copyBlock,
  notice,
  optionsForStyles,
} from '../ui.js';
import { formDialog, confirmAction } from '../components/dialog.js';
import { lightbox } from '../components/lightbox.js';
import { redrawModal } from '../components/redraw_modal.js';
import { jobBanner } from '../components/job_banner.js';

const access = [
  ['public', '公开'],
  ['members', '会员可见'],
  ['hidden', '隐藏'],
];
let lastCatchUp = '';
function newRun(c) {
  const admin = store.role === 'admin';
  const style = select(optionsForStyles(store.presets), 'classic_cel');
  const date = input('date', store.today.slice(0, 4) + '-' + c.birthday_mmdd, { required: true });
  if (!date.value) date.value = store.today;
  const mode = select([
    ['manual', '手动确认'],
    ['auto', '自动生成'],
  ]);
  const note = textarea(),
    include = input('checkbox', false);
  formDialog(
    admin ? '生成新套图' : '申请整套生贺图',
    [
      field('风格', style),
      ...(admin
        ? [field('目标日期', date), field('流程', mode), field('封面参与拼图', include)]
        : [field('申请说明', note)]),
    ],
    admin ? '开始生成' : '提交申请',
    async () => {
      const base = { character_id: c.id, style_preset: style.value };
      if (admin) {
        const r = await post('/admin/runs', {
          ...base,
          date_str: date.value,
          mode: mode.value,
          include_cover_in_grid: include.checked,
        });
        location.hash = characterURL(c.id, r.run_id);
      } else await post('/requests/generate', { ...base, comment: note.value });
      notice(admin ? '生成任务已入队' : '申请已提交');
    },
  );
}
function runActions(run, c) {
  const base = runPath(run.id);
  const act = (label, suffix, body) =>
    button(label, async () => {
      await post(base + suffix, body);
      notice('已完成操作');
      refresh();
    });
  const bar = actions();
  if (run.status === 'awaiting_cover_confirm') bar.append(act('确认封面并继续', '/confirm-cover'));
  if (['failed', 'partial', 'interrupted'].includes(run.status)) bar.append(act('断点续跑', '/resume'));
  if (run.status === 'completed' && !run.published) {
    if (run.mode === 'manual' && !run.publish_approved_at)
      bar.append(act('审批当前成品', '/approve-publication', { revision: run.revision }));
    if (run.mode === 'auto' || run.publish_approved_at)
      bar.append(
        button('立即发布', () =>
          confirmAction('立即发布', '按当前可见性设置提前发布这套作品。', '确认发布', async () => {
            await post(base + '/publish-now');
            refresh();
          }),
        ),
      );
  }
  bar.append(
    button('编辑套图', () => {
      const theme = textarea(run.theme_summary_zh),
        copy = textarea(run.social_copy_zh),
        incl = input('checkbox', run.include_cover_in_grid);
      formDialog(
        '编辑套图',
        [field('主题', theme), field('社媒文案', copy), field('封面参与合集', incl)],
        '保存',
        async () => {
          await patch(base, {
            theme_summary_zh: theme.value,
            social_copy_zh: copy.value,
            include_cover_in_grid: incl.checked,
          });
          refresh();
        },
      );
    }),
    act('重建合集', '/rebuild-artifacts'),
    button(
      '删除套图',
      () =>
        confirmAction('删除套图', '此套原图、合集及历史版本将一并删除。', '确认删除', async () => {
          await remove(base);
          location.hash = characterURL(c.id);
          refresh();
        }),
      'button danger',
    ),
  );
  return bar;
}
function panelTile(run, p, index) {
  const name = p.title_zh || (p.panel_index ? '分镜 ' + p.panel_index : '封面');
  const image = button('', () => lightbox(run.panels, index), 'art-button');
  image.disabled = !p.thumb_url;
  image.setAttribute('aria-label', '预览' + name);
  image.append(picture(p.thumb_url, name));
  const tile = el(
    'article',
    'panel-card',
    image,
    el('span', 'eyebrow', p.panel_index ? p.time_label : '封面'),
    el('h3', '', name),
    el('p', 'muted', p.caption_zh),
  );
  if (store.role === 'admin' || (store.role === 'member' && p.thumb_url))
    tile.append(
      button(
        store.role === 'admin' ? '重绘此图' : '申请重绘',
        () => redrawModal(run, p),
        'button small',
      ),
    );
  if (store.role === 'admin') {
    let saved = run.published ? p.visibility : p.scheduled_visibility;
    let retryPath, retryButton;
    const sel = select(access, saved);
    sel.addEventListener('change', async () => {
      sel.disabled = true;
      try {
        await patch(
          runPath(run.id) + '/panels/' + p.panel_index + '/visibility',
          run.published ? { visibility: sel.value } : { scheduled_visibility: sel.value },
        );
        saved = sel.value;
        notice('可见范围已保存');
        refresh();
      } catch (e) {
        if (e.detail?.visibility_saved) {
          saved = sel.value;
          const url = e.detail.retry_url;
          retryPath = typeof url === 'string' && url.startsWith('/api/')
            ? url.slice(4)
            : runPath(run.id) + '/rebuild-artifacts';
          notice('权限已生效，合集待重建');
          if (!retryButton) {
            retryButton = button('重试重建合集', async () => {
              await post(retryPath);
              refresh();
            });
            tile.append(retryButton);
          }
        } else {
          sel.value = saved;
          notice(e.message);
        }
      } finally {
        sel.disabled = false;
      }
    });
    tile.append(field(run.published ? '当前可见范围' : '发布后可见范围', sel));
  }
  return tile;
}
export async function character({ id, query, signal }) {
  const q = query.get('run_id');
  const data = await api(
    '/characters/' + encodeURIComponent(id) + (q ? '?' + new URLSearchParams({ run_id: q }) : ''),
    { signal },
  );
  const c = data.character,
    run = data.active_run;
  const title = c.name_zh || c.name_native || c.name_full;
  const bio = el(
    'header',
    'profile',
    picture(c.avatar_url, title),
    el(
      'div',
      '',
      el('span', 'eyebrow', c.birthday_mmdd.replace('-', ' / ') + ' · 角色档案'),
      el('h1', '', title),
      el('p', 'series', c.series_zh || c.series_title),
      el('p', 'bio', c.description_zh || c.description),
    ),
  );
  const page = el('div', 'page', link('← 生日历', '#/today', 'back'), bio);
  let pendingRefresh = false;
  if (store.role !== 'guest')
    page.append(
      actions(
        button(
          store.role === 'admin' ? '生成新套图' : '申请整套生贺图',
          () => newRun(c),
          'button primary',
        ),
      ),
      jobBanner(signal, {
        onChange: (jobs, prior) => {
          const related = jobs.filter((j) => j.run_id === run?.id);
          const active = related.some((j) => ['queued', 'running'].includes(j.status));
          const settled =
            !active &&
            related.length &&
            ['queued', 'planning', 'generating', 'composing'].includes(run?.status);
          const changed = prior && related.some((j) => prior.has(j.id) && prior.get(j.id) !== j.status);
          if (changed) pendingRefresh = true;
          const catchUp = settled ? JSON.stringify([run.id, run.status, related[0].id, related[0].status]) : '';
          if (!document.querySelector('dialog[open]') && (pendingRefresh || (catchUp && catchUp !== lastCatchUp))) {
            lastCatchUp = catchUp;
            refresh();
          }
        },
      }),
    );
  if (!run) {
    page.append(empty('该角色目前没有可见套图。'));
    return page;
  }
  const chooser = select(
    data.runs.map((r) => [
      r.id,
      r.date_str +
        ' · ' +
        styleName(r.style_preset) +
        ' · ' +
        statusName(r.status) +
        ' · ' +
        r.id.slice(-6),
    ]),
    run.id,
  );
  chooser.addEventListener('change', () => {
    location.hash = characterURL(c.id, chooser.value);
  });
  page.append(
    heading('生贺套图', field('选择套图', chooser)),
    el(
      'p',
      'eyebrow',
      styleName(run.style_preset) +
        ' · ' +
        statusName(run.status) +
        (store.role === 'admin' ? (run.published ? ' · 已发布' : ' · 草稿') : ''),
    ),
  );
  if (run.theme_summary_zh) page.append(el('p', 'theme', run.theme_summary_zh));
  if (store.role === 'admin') page.append(runActions(run, c));
  if (run.social_copy_zh) page.append(copyBlock(run.social_copy_zh));
  const grids = el('div', 'collections');
  for (const [key, label] of [
    ['clean', '纯净合集'],
    ['poster', '海报合集'],
  ]) {
    const thumb = run.grid_thumb_urls[key];
    if (!thumb) continue;
    const download = run.download_urls?.[key];
    const preview = download ? new URL(download, location.origin) : null;
    preview?.searchParams.delete('download');
    const b = button(
      '',
      () =>
        lightbox([
          {
            title_zh: label,
            thumb_url: thumb,
            original_url: preview?.href,
          },
        ]),
      'grid-preview',
    );
    b.append(picture(thumb, label), el('strong', '', label));
    grids.append(b);
  }
  if (grids.childElementCount) page.append(heading('合集'), grids);
  if (run.download_urls)
    page.append(
      actions(
        ...Object.entries(run.download_urls).map(([k, url]) =>
          link({ clean: '下载纯净版', poster: '下载海报版', bundle: '下载 ZIP' }[k], url, 'button'),
        ),
      ),
    );
  page.append(
    heading('生日的一天'),
    run.panels.length
      ? el('div', 'gallery-grid', ...run.panels.map((p, i) => panelTile(run, p, i)))
      : empty('当前无可见图片。'),
  );
  if (run.references?.length) {
    const refs = el('details', 'box', el('summary', '', '参考图 · ' + run.references.length));
    const images = run.references.map((r) => ({ thumb_url: r.url, title_zh: r.name }));
    refs.append(
      el(
        'div',
        'mini-grid',
        ...images.map((r, i) => {
          const b = button('', () => lightbox(images, i), 'art-button');
          b.setAttribute('aria-label', r.title_zh);
          b.append(picture(r.thumb_url, r.title_zh));
          return b;
        }),
      ),
    );
    page.append(refs);
  }
  return page;
}
