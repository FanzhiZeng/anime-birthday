import { post, runPath } from '../api.js';
import { store, refresh } from '../store.js';
import { el, field, textarea, input, select, optionsForStyles, notice } from '../ui.js';
import { formDialog } from './dialog.js';

export function redrawModal(run, panel, request = null) {
  const admin = store.role === 'admin';
  const prompt = textarea(admin ? [panel.prompt, request?.comment].filter(Boolean).join('\n') : '');
  prompt.required = true;
  prompt.maxLength = admin ? 12000 : 4000;
  const fields = [field(admin ? '绘制提示词' : '希望调整的内容', prompt)];
  const style = select(optionsForStyles(store.presets), run.style_preset);
  const upload = input('file', '', { accept: 'image/png,image/jpeg,image/webp' });
  const refs = [];
  if (admin) {
    if (panel.panel_index === 0) fields.push(field('封面风格', style));
    if (run.references?.length) {
      const group = el('fieldset', '', el('legend', '', '参考图'));
      for (const ref of run.references) {
        const check = input('checkbox', true);
        refs.push([ref.name, check]);
        group.append(field(ref.name, check));
      }
      fields.push(group);
    }
    fields.push(field('追加参考图（最大 10 MiB）', upload));
    if (run.published)
      fields.push(el('p', 'muted', '入队后此图立即隐藏。审阅新图后，可恢复公开或会员可见。'));
  }
  formDialog(
    (admin ? '重绘' : '申请重绘') + ' · ' + panel.title_zh,
    fields,
    admin ? '加入重绘队列' : '提交申请',
    async () => {
      if (admin) {
        const data = new FormData();
        data.set('panel_index', panel.panel_index);
        data.set('prompt', prompt.value);
        if (!panel.panel_index && style.value !== run.style_preset)
          data.set('style_preset', style.value);
        data.set(
          'ref_paths_json',
          JSON.stringify(refs.filter(([, c]) => c.checked).map(([name]) => 'references/' + name)),
        );
        if (request) data.set('request_id', request.id);
        if (upload.files.length) {
          if (upload.files[0].size > 10 * 1024 ** 2) throw new Error('参考图超过 10 MiB');
          data.set('upload_ref', upload.files[0]);
        }
        await post(runPath(run.id) + '/redraw', data);
      } else
        await post('/requests/redraw', {
          run_id: run.id,
          panel_index: panel.panel_index,
          comment: prompt.value,
        });
      notice(admin ? '重绘已入队' : '申请已提交');
      refresh();
    },
  );
}
