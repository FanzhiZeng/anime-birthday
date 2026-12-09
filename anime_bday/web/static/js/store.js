import { api } from './api.js';

export const store = { role: 'guest', user: null, today: '', presets: [] };
export async function session(signal) {
  const [me, styles] = await Promise.all([
    api('/auth/me', { signal }),
    store.presets.length ? null : api('/presets', { signal }),
  ]);
  signal.throwIfAborted();
  Object.assign(store, me);
  if (styles) store.presets = styles.presets;
}
export const styleName = (id) => store.presets.find((p) => p.id === id)?.name_zh || id;
export const refresh = () => window.dispatchEvent(new Event('gallery-refresh'));
export function characterURL(id, run = '') {
  return (
    '#/character/' + encodeURIComponent(id) + (run ? '?' + new URLSearchParams({ run_id: run }) : '')
  );
}
export const states = {
  none: '尚无套图',
  queued: '排队中',
  planning: '分镜规划中',
  awaiting_cover_confirm: '待确认封面',
  running: '进行中',
  generating: '绘制中',
  composing: '拼图中',
  completed: '已完成',
  partial: '部分完成',
  failed: '失败',
  interrupted: '已中断',
  approved: '已采纳',
  rejected: '已驳回',
  pending: '待审批',
  cancelled: '已取消',
};
export const statusName = (value) => states[value] || value;
