import { api } from '../api.js';
import { el, field, select, link, picture, empty } from '../ui.js';
import { store, characterURL, statusName } from '../store.js';

export function dayField(day, onChange) {
  const lengths = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  const options = (n, unit) =>
    Array.from({ length: n }, (_, i) => [String(i + 1).padStart(2, '0'), i + 1 + unit]);
  const [m, d] = day.split('-');
  const month = select(options(12, ' 月'), m),
    date = select(options(lengths[Number(m) - 1], ' 日'), d);
  month.addEventListener('change', () => {
    const last = lengths[Number(month.value) - 1];
    onChange(month.value + '-' + String(Math.min(Number(date.value), last)).padStart(2, '0'));
  });
  date.addEventListener('change', () => onChange(month.value + '-' + date.value));
  return el('div', 'day-picker', field('月份', month), field('日期', date));
}
export async function today({ query, signal }) {
  const day = store.role === 'guest' ? store.today.slice(5) : query.get('date') || store.today.slice(5);
  const data = await api('/birthdays?' + new URLSearchParams({ date: day }), { signal });
  const title = day === store.today.slice(5) ? '今日寿星' : '生日排期';
  const page = el(
    'div',
    'page',
    el('header', 'page-head', el('h1', '', title), el('span', 'date-stamp', day.replace('-', ' / '))),
  );
  if (store.role !== 'guest')
    page.append(
      dayField(day, (d) => {
        location.hash = '/today?date=' + d;
      }),
    );
  const list = el('div', 'people');
  data.characters.forEach((c) => {
    const name = c.name_zh || c.name_native || c.name_full;
    const a = link('', characterURL(c.id), 'person');
    a.append(
      picture(c.avatar_url, name),
      el('div', '', el('h2', '', name), el('p', 'muted', c.series_zh || c.series_title)),
      el('span', 'status', statusName(c.latest_run_status)),
      el('span', 'arrow', '↗'),
    );
    list.append(a);
  });
  page.append(data.characters.length ? list : empty('这一天暂无已收录的角色。'));
  return page;
}
