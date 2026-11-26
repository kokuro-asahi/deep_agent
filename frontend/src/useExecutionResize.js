import { useEffect, useLayoutEffect, useRef, useState } from 'react';

const DEFAULT_WIDTH = 344, MIN_WIDTH = 280, MAX_WIDTH = 720;
const STORAGE_KEY = 'deepagent.execution-panel-width';

function savedWidth(storageKey, defaultWidth, minimum, maximum) {
  try {
    const saved = window.localStorage.getItem(storageKey);
    const width = saved ? Number(saved) : defaultWidth;
    return Number.isFinite(width) ? Math.round(Math.max(minimum, Math.min(width, maximum))) : defaultWidth;
  } catch { return defaultWidth; }
}

export default function useExecutionResize(open, onOpen, options = {}) {
  const { storageKey = STORAGE_KEY, defaultWidth = DEFAULT_WIDTH, minimum = MIN_WIDTH,
    maximum = MAX_WIDTH, overlayViewport, label = '执行侧栏', controls = 'executionPanel' } = options;
  const bounded = (value, max = maximum) => Math.round(Math.max(minimum, Math.min(value, max)));
  const stageRef = useRef(null), drag = useRef(null);
  const [preferredWidth, setPreferredWidth] = useState(() => savedWidth(storageKey, defaultWidth, minimum, maximum));
  const [stageWidth, setStageWidth] = useState(0);
  const [resizing, setResizing] = useState(false);
  const pendingWidth = useRef(preferredWidth);
  const overlay = overlayViewport ? window.innerWidth <= overlayViewport : stageWidth <= 900;
  const maxWidth = stageWidth ? Math.max(minimum, Math.min(maximum,
    Math.floor(stageWidth) - (overlay ? 40 : 420))) : maximum;
  const width = bounded(preferredWidth, maxWidth);

  function applyWidth(value, persist = false) {
    const next = bounded(value, maxWidth);
    pendingWidth.current = next;
    setPreferredWidth(next);
    if (persist) {
      try { window.localStorage.setItem(storageKey, String(next)); } catch { /* Resizing also works without browser storage. */ }
    }
  }
  function stopResize() {
    const current = drag.current;
    if (!current) return;
    drag.current = null;
    setResizing(false);
    if (current.moved) applyWidth(pendingWidth.current, true);
    if (current.element.hasPointerCapture?.(current.pointerId)) current.element.releasePointerCapture(current.pointerId);
  }
  useLayoutEffect(() => {
    const stage = stageRef.current;
    const measure = () => setStageWidth(stage.getBoundingClientRect().width);
    measure();
    window.addEventListener('resize', measure);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    observer?.observe(stage);
    return () => { observer?.disconnect(); window.removeEventListener('resize', measure); };
  }, []);
  useEffect(() => {
    if ((!open && drag.current?.expanded) || window.innerWidth <= 760) stopResize();
  }, [open, stageWidth]);

  return { stageRef, width, resizing, separatorProps: {
    role: 'separator', tabIndex: 0, 'aria-label': open ? `调整${label}宽度` : `拖动展开${label}`, 'aria-orientation': 'vertical',
    'aria-controls': controls, 'aria-valuemin': 0, 'aria-valuemax': maxWidth,
    'aria-valuenow': open ? width : 0, 'aria-valuetext': open ? `${width} 像素` : '已收起，向左拖动展开',
    title: open ? '拖动调整宽度，双击恢复默认；也可使用左右方向键调整' : `向左拖动展开${label}，双击恢复默认宽度`,
    onPointerDown(event) {
      if (event.button !== 0 || drag.current || window.innerWidth <= 760) return;
      event.preventDefault();
      event.currentTarget.focus();
      event.currentTarget.setPointerCapture?.(event.pointerId);
      drag.current = { pointerId: event.pointerId, startX: event.clientX, width: open ? width : 0,
        expanded: open, moved: false, element: event.currentTarget };
      pendingWidth.current = width;
      setResizing(true);
    },
    onPointerMove(event) {
      const current = drag.current;
      if (!current || current.pointerId !== event.pointerId) return;
      const next = current.width + current.startX - event.clientX;
      if (!current.expanded) {
        if (next < 8) return;
        current.expanded = true; onOpen();
      }
      current.moved = true;
      applyWidth(next);
    },
    onPointerUp: stopResize, onPointerCancel: stopResize, onLostPointerCapture: stopResize,
    onDoubleClick() { onOpen(); applyWidth(defaultWidth, true); },
    onKeyDown(event) {
      const step = event.shiftKey ? 48 : 16;
      const next = { ArrowLeft: width + step, ArrowRight: width - step,
        Home: minimum, End: maxWidth, Enter: defaultWidth }[event.key];
      if (next === undefined) return;
      event.preventDefault(); onOpen(); applyWidth(next, true);
    },
  } };
}
