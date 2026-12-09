import { api } from '../api.js';
import { store, statusName, characterURL } from '../store.js';
import { el, link } from '../ui.js';
const labels = {
  generate_full: '整套生成',
  generate_stage_a: '规划与封面',
  generate_stage_b: '分镜生成',
  redraw_panel: '单格重绘',
  sync_characters: '角色库同步',
};

export function jobBanner(signal, { history = false, onChange } = {}) {
  const node = el('section', 'jobs');
  if (store.role === 'guest') {
    node.hidden = true;
    return node;
  }
  let timer,
    prior = null;
  async function poll() {
    try {
      const { jobs } = await api('/jobs?limit=20', { signal });
      const visible = history ? jobs : jobs.filter((j) => ['queued', 'running'].includes(j.status));
      node.hidden = !history && !visible.length;
      node.replaceChildren();
      if (history) node.append(el('h3', '', '任务队列'));
      if (history && !visible.length) node.append(el('p', 'muted', '暂无生成任务'));
      for (const j of visible) {
        const row = el(
          'div',
          'job',
          el('strong', '', labels[j.job_type] || j.job_type),
          el('span', '', statusName(j.status)),
        );
        if (j.run_id)
          row.append(
            j.character_id
              ? link('查看套图 ↗', characterURL(j.character_id, j.run_id))
              : el('small', 'mono', j.run_id),
          );
        if (j.status === 'running') {
          const progress = el('progress');
          progress.max = 100;
          if (Number.isFinite(j.progress.percent)) progress.value = j.progress.percent;
          progress.setAttribute('aria-label', '生成进度');
          row.append(progress);
          if (j.progress.completed_panels != null)
            row.append(el('small', '', j.progress.completed_panels + ' / 9 格'));
        }
        if (j.error) row.append(el('p', 'form-error', j.error));
        node.append(row);
      }
      onChange?.(jobs, prior);
      prior = new Map(jobs.map((j) => [j.id, j.status]));
    } catch (e) {
      if (!signal.aborted && history) node.replaceChildren(el('p', 'form-error', e.message));
    } finally {
      if (!signal.aborted) timer = setTimeout(poll, document.hidden ? 15000 : 3500);
    }
  }
  poll();
  signal.addEventListener('abort', () => clearTimeout(timer), { once: true });
  return node;
}
