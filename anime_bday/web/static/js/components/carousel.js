import { el, button, actions } from '../ui.js';

export function carousel(slides, signal) {
  const wrapper = el('section', 'carousel');
  wrapper.setAttribute('aria-roledescription', 'carousel');
  wrapper.setAttribute('aria-label', '今日精选');
  const track = el('div', 'carousel-track');
  track.tabIndex = 0;
  slides.forEach((slide, i) => {
    slide.classList.add('slide');
    slide.setAttribute('role', 'group');
    slide.setAttribute('aria-roledescription', 'slide');
    slide.setAttribute('aria-label', i + 1 + ' / ' + slides.length);
    track.append(slide);
  });
  wrapper.append(track);
  if (slides.length < 2) return wrapper;
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let at = 0,
    target = 0,
    paused = reduced.matches,
    hover = false,
    focused = false,
    timer,
    debounce;
  const status = el('span', 'sr-only');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  const counter = el('span', 'mono');
  const dots = slides.map((_, i) => button('•', () => go(i), 'dot'));
  dots.forEach((d, i) => d.setAttribute('aria-label', '第 ' + (i + 1) + ' 张'));
  const toggle = button('', () => {
    paused = !paused;
    sync();
  });
  function go(i) {
    target = (i + slides.length) % slides.length;
    track.scrollTo({
      left: slides[target].offsetLeft - slides[0].offsetLeft,
      behavior: reduced.matches ? 'instant' : 'auto',
    });
  }
  function sync() {
    clearInterval(timer);
    counter.textContent = at + 1 + ' / ' + slides.length;
    dots.forEach((d, i) => d.setAttribute('aria-current', String(i === at)));
    toggle.textContent = paused ? '播放' : '暂停';
    toggle.hidden = reduced.matches;
    if (!paused && !hover && !focused && !reduced.matches && !document.hidden)
      timer = setInterval(() => go(target + 1), 8000);
  }
  function settle() {
    at = slides.reduce(
      (best, slide, i) =>
        Math.abs(slide.offsetLeft - slides[0].offsetLeft - track.scrollLeft) <
        Math.abs(slides[best].offsetLeft - slides[0].offsetLeft - track.scrollLeft)
          ? i
          : best,
      0,
    );
    target = at;
    if (focused || hover || paused) status.textContent = '当前第 ' + (at + 1) + ' 张';
    sync();
  }
  if ('onscrollend' in track) track.addEventListener('scrollend', settle, { signal });
  else
    track.addEventListener(
      'scroll',
      () => {
        clearTimeout(debounce);
        debounce = setTimeout(settle, 120);
      },
      { signal },
    );
  wrapper.addEventListener(
    'mouseenter',
    () => {
      hover = true;
      sync();
    },
    { signal },
  );
  wrapper.addEventListener(
    'mouseleave',
    () => {
      hover = false;
      sync();
    },
    { signal },
  );
  wrapper.addEventListener(
    'focusin',
    () => {
      focused = true;
      sync();
    },
    { signal },
  );
  wrapper.addEventListener(
    'focusout',
    (e) => {
      focused = wrapper.contains(e.relatedTarget);
      sync();
    },
    { signal },
  );
  reduced.addEventListener(
    'change',
    () => {
      if (reduced.matches) paused = true;
      sync();
    },
    { signal },
  );
  document.addEventListener('visibilitychange', sync, { signal });
  signal.addEventListener(
    'abort',
    () => {
      clearInterval(timer);
      clearTimeout(debounce);
    },
    { once: true },
  );
  wrapper.append(
    actions(
      button('上一张', () => go(target - 1)),
      ...dots,
      counter,
      button('下一张', () => go(target + 1)),
      toggle,
    ),
    status,
  );
  sync();
  return wrapper;
}
