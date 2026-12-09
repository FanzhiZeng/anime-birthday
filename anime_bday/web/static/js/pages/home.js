import { api } from '../api.js';
import { store, styleName, characterURL } from '../store.js';
import { el, picture, link, heading, empty, button, actions, copyBlock } from '../ui.js';
import { carousel } from '../components/carousel.js';

function art(run, hero = false, i = 0) {
  return picture(
    run.thumb_url || run.grid_thumb_urls?.clean,
    run.name_zh + '的生日插画',
    hero ? { priority: i === 0 ? 'high' : 'low', lazy: i !== 0 } : {},
  );
}
function slide(run, i) {
  return el(
    'article',
    'feature',
    el('div', 'feature-art', art(run, true, i)),
    el(
      'div',
      'feature-info',
      el('span', 'eyebrow', run.date_str.replaceAll('-', ' / ') + ' · ' + styleName(run.style_preset)),
      el('h2', 'feature-name', run.name_zh),
      el('p', 'series', run.series_zh),
      run.theme_summary_zh ? el('p', 'theme', run.theme_summary_zh) : null,
      link('翻开生贺画册 ↗', characterURL(run.character_id, run.id), 'button primary'),
      copyBlock(run.social_copy_zh),
    ),
  );
}
function card(run) {
  const a = link('', characterURL(run.character_id, run.id), 'gallery-card');
  a.append(
    el('div', 'art-tile', art(run)),
    el('span', 'eyebrow', run.date_str + ' · ' + styleName(run.style_preset)),
    el('h3', '', run.name_zh),
    el('p', 'muted', run.series_zh),
  );
  return el('article', '', a, copyBlock(run.social_copy_zh));
}
export async function home({ signal }) {
  const size = 12;
  const data = await api('/home?limit=' + size, { signal });
  const page = el(
    'div',
    'page home',
    el(
      'header',
      'page-head',
      el('h1', '', '生贺画廊'),
      el('span', 'date-stamp', data.today.replaceAll('-', ' / ')),
    ),
  );
  if (data.featured.length) page.append(carousel(data.featured.map(slide), signal));
  else {
    const parts = data.today.split('-');
    page.append(
      el(
        'section',
        'feature empty-feature',
        el(
          'div',
          'date-print',
          el('span', 'month', parts[1] + ' 月'),
          el('strong', '', parts[2]),
          el('span', 'year', parts[0]),
        ),
        el(
          'div',
          'feature-info',
          el('h2', '', '今日画册待更新'),
          el('p', 'muted', '可以先到生日历看看今天的寿星。'),
          link('查看今日寿星 →', '#/today', 'button primary'),
        ),
      ),
    );
  }
  const grid = el('div', 'gallery-grid', ...data.gallery.map(card));
  page.append(
    heading(store.role === 'guest' ? '今日作品' : '作品收藏'),
    data.gallery.length ? grid : empty('暂无可浏览的作品'),
  );
  let offset = data.gallery.length;
  if (offset === size)
    page.append(
      button('加载更多作品', async (b) => {
        const more = await api('/home?limit=' + size + '&offset=' + offset, { signal });
        grid.append(...more.gallery.map(card));
        offset += more.gallery.length;
        if (more.gallery.length < size) b.remove();
      }),
    );
  return page;
}
