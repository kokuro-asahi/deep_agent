import { useEffect, useRef } from 'react';

export function useModal(onClose) {
  const ref = useRef(null), close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const previous = document.activeElement;
    const element = ref.current;
    const focusable = () => [...element.querySelectorAll('button, input, select, textarea, a[href], [tabindex="0"]')]
      .filter((item) => !item.disabled && !item.hidden);
    focusable()[0]?.focus();
    const keydown = (event) => {
      if (event.key === 'Escape') close.current?.();
      if (event.key !== 'Tab') return;
      const items = focusable(), first = items[0], last = items.at(-1);
      if (event.shiftKey && (document.activeElement === first || !element.contains(document.activeElement))) {
        event.preventDefault(); last?.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !element.contains(document.activeElement))) {
        event.preventDefault(); first?.focus();
      }
    };
    element.addEventListener('keydown', keydown);
    return () => { element.removeEventListener('keydown', keydown); if (previous?.isConnected) previous.focus(); };
  }, []);
  return ref;
}
