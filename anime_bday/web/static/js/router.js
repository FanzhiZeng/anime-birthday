import { home } from './pages/home.js';
import { today } from './pages/today.js';
import { character } from './pages/character.js';
import { admin } from './pages/admin.js';
import { el, link } from './ui.js';

export function route() {
  const [path, search = ''] = location.hash.slice(1).split('?');
  const query = new URLSearchParams(search);
  if (!path || path === '/') return { view: home, page: 'home', title: '生贺画廊', query };
  if (path === '/today') return { view: today, page: 'today', title: '生日历', query };
  if (path === '/admin') return { view: admin, page: 'admin', title: '管理后台', query };
  const match = /^\/character\/(\d+)$/.exec(path);
  if (match) return { view: character, page: 'character', title: '角色画册', id: match[1], query };
  return {
    page: 'missing',
    title: '页面未找到',
    query,
    view: () => el('section', 'page', el('h1', '', '页面未找到'), link('返回画廊', '#/', 'button')),
  };
}
