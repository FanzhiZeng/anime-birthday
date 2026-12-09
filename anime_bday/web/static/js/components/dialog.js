import { el, button, actions } from '../ui.js';

let nextId = 0;
export function dialog(title, content, { edit = false, wide = false } = {}) {
  const box = document.createElement('dialog');
  if (wide) box.className = 'wide-dialog';
  if (edit) box.setAttribute('closedby', 'none');
  else box.setAttribute('closedby', 'any');
  const label = el('h2', '', title);
  label.id = 'dialog-label-' + ++nextId;
  box.setAttribute('aria-labelledby', label.id);
  let dirty = false;
  const guard = el(
    'div',
    'discard',
    el('p', '', '放弃未保存的更改？'),
    actions(
      button('继续编辑', () => {
        guard.hidden = true;
      }),
      button('放弃更改', () => box.close(), 'button danger'),
    ),
  );
  guard.hidden = true;
  const dismiss = () => {
    if (edit && dirty) {
      guard.hidden = false;
      guard.querySelector('button').focus();
    } else box.close();
  };
  const close = button('关闭', dismiss, 'button small');
  box.append(el('header', 'dialog-head', label, close), content, guard);
  const markDirty = () => {
    dirty = true;
  };
  box.addEventListener('input', markDirty);
  box.addEventListener('change', markDirty);
  box.addEventListener('dialog-clean', () => {
    dirty = false;
    guard.hidden = true;
  });
  box.addEventListener('cancel', (event) => {
    if (edit && dirty) {
      event.preventDefault();
      dismiss();
    }
  });
  if (!edit && !('closedBy' in HTMLDialogElement.prototype)) {
    const outside = (e) => {
      const r = box.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pointer = null;
    box.addEventListener('pointerdown', (e) => {
      pointer = outside(e) ? e.pointerId : null;
    });
    box.addEventListener('pointerup', (e) => {
      if (pointer === e.pointerId && outside(e)) box.close();
      pointer = null;
    });
  }
  box.addEventListener(
    'close',
    () => {
      box.returnValue = '';
      box.remove();
    },
    { once: true },
  );
  document.body.append(box);
  box.showModal();
  return box;
}
export function formDialog(title, fields, submitText, submit, { wide = false } = {}) {
  const form = el('form', 'form');
  const issue = el('p', 'form-error');
  issue.setAttribute('role', 'alert');
  const save = el('button', 'button primary', submitText);
  save.type = 'submit';
  form.append(...fields, issue, actions(save));
  const box = dialog(title, form, { edit: true, wide });
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    issue.textContent = '';
    try {
      await submit();
      box.close();
    } catch (err) {
      issue.textContent = err.message;
    } finally {
      save.disabled = false;
    }
  });
  return box;
}
export function confirmAction(title, detail, label, run) {
  return formDialog(title, [el('p', '', detail)], label, run);
}
