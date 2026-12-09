import { el, picture, button, actions, link } from '../ui.js';
import { dialog } from './dialog.js';

export function lightbox(items, start = 0) {
  const list = items.filter((p) => p.thumb_url || p.original_url);
  if (!list.length) return;
  let at = Math.max(0, list.indexOf(items[start]));
  const view = el('div', 'lightbox');
  function paint() {
    const p = list[at];
    const name = p.title_zh || '作品预览';
    const details = el('p', '', p.time_label ? p.time_label + ' · ' + name : name);
    const prev = button('上一张', () => {
      at--;
      paint();
    });
    const next = button('下一张', () => {
      at++;
      paint();
    });
    prev.disabled = at === 0;
    next.disabled = at === list.length - 1;
    view.replaceChildren(
      picture(p.original_url || p.thumb_url, name, { lazy: false }),
      details,
      actions(
        prev,
        el('span', 'mono', at + 1 + ' / ' + list.length),
        next,
        p.original_url
          ? link(
              '下载原图',
              p.original_url + (p.original_url.includes('?') ? '&' : '?') + 'download=1',
              'button',
            )
          : null,
      ),
    );
  }
  paint();
  dialog('作品预览', view, { wide: true });
}
