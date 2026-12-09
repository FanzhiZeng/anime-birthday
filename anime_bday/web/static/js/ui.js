export function el(tag, cls = '', ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children.filter((c) => c != null));
  return node;
}
export function link(text, href, cls = '') {
  const a = el('a', cls, text);
  a.href = href;
  return a;
}
let timer;
export function notice(text) {
  const n = document.getElementById('notice');
  clearTimeout(timer);
  n.textContent = text;
  n.hidden = false;
  if (n.showPopover) n.showPopover();
  else n.classList.add('visible');
  timer = setTimeout(() => {
    n.hidePopover?.();
    n.classList.remove('visible');
    n.hidden = true;
  }, 4500);
}
export function button(text, action, cls = 'button') {
  const b = el('button', cls, text);
  b.type = 'button';
  b.addEventListener('click', async () => {
    if (b.disabled) return;
    try {
      const result = action(b);
      if (result && typeof result.then === 'function') {
        b.disabled = true;
        try {
          await result;
        } finally {
          b.disabled = false;
        }
      }
    } catch (error) {
      if (error.name !== 'AbortError') notice(error.message);
    }
  });
  return b;
}
export const actions = (...items) => el('div', 'actions', ...items);
export const heading = (title, side) => el('div', 'section-head', el('h2', '', title), side);
export const empty = (text) => el('p', 'empty', text);
export function field(text, control) {
  return el('label', 'field', el('span', '', text), control);
}
export function input(type, value = '', attrs = {}) {
  const n = el('input');
  n.type = type;
  if (type === 'checkbox') n.checked = Boolean(value);
  else n.value = value;
  Object.assign(n, attrs);
  return n;
}
export function select(options, value) {
  const n = el('select');
  for (const [key, label] of options) n.add(new Option(label, key));
  if (value != null) n.value = value;
  return n;
}
export function textarea(value = '') {
  const n = el('textarea');
  n.value = value;
  n.rows = 4;
  return n;
}
export function picture(src, alt, { priority = '', lazy = true } = {}) {
  if (!src) return el('span', 'image-placeholder', '✿');
  const img = el('img');
  img.alt = alt;
  if (priority) img.fetchPriority = priority;
  if (lazy) img.loading = 'lazy';
  img.decoding = 'async';
  img.src = src;
  return img;
}
export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const focus = document.activeElement;
    const t = textarea(text);
    t.className = 'clipboard-field';
    (document.querySelector('dialog[open]') || document.body).append(t);
    try {
      t.select();
      if (!document.execCommand('copy')) throw new Error('请选中文案后复制。');
    } finally {
      t.remove();
      focus?.focus({ preventScroll: true });
    }
  }
  notice('已复制');
}
export function copyBlock(text) {
  return text?.trim()
    ? el(
        'div',
        'copy-block',
        el('p', 'copy-text', text),
        button('复制文案', () => copyText(text), 'button small'),
      )
    : null;
}
export function optionsForStyles(presets) {
  return presets.map((p) => [p.id, p.name_zh]);
}
