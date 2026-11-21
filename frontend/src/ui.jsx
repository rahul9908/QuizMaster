import { useEffect, useId, useRef, useState } from 'react';
import Ico from './icons.jsx';
import { onChange, onStatus } from './live.js';

// Toasts: any module calls toast('text'); <ToastHost/> (mounted once) shows it in an aria-live region.
const bus = new EventTarget();
export const toast = (text, ms = 3500) => bus.dispatchEvent(new CustomEvent('toast', { detail: { text, ms } }));
// Soft light-blue glow around the whole screen while anything on the page is in the
// "AI working" state (.ai-working). Decorative only; the in-card label carries the meaning.
// Keeps a view live for everyone: loads now, re-loads the moment the server says `channel` changed
// (any user's action, via the shared live stream), and also every `ms` as a fallback. Hidden tabs wait and
// catch up as soon as they are shown again. `deps` restart the cycle.
export function useLive(load, ms, deps = [], channel = null) {
  const ref = useRef(load);
  ref.current = load;
  useEffect(() => {
    let stale = false;
    let soon = 0;
    const run = () => {
      if (document.visibilityState !== 'visible') { stale = true; return; }
      stale = false;
      ref.current();
    };
    const changed = () => { clearTimeout(soon); soon = setTimeout(run, 150); }; // coalesce bursts of changes
    const shown = () => { if (document.visibilityState === 'visible') run(); };
    ref.current();
    const timer = setInterval(run, ms);
    const off = channel ? onChange(channel, changed) : () => {};
    document.addEventListener('visibilitychange', shown);
    return () => { clearInterval(timer); clearTimeout(soon); off(); document.removeEventListener('visibilitychange', shown); };
  }, [ms, channel, ...deps]);
}

// "Live" marker: green while the real-time connection is up, grey while it reconnects.
export function LiveDot() {
  const [on, setOn] = useState(false);
  useEffect(() => onStatus(setOn), []);
  return (
    <span className={'live-dot' + (on ? '' : ' off')} title={on ? 'Updates instantly' : 'Reconnecting; refreshing every few seconds'}>
      {on ? 'Live' : 'Connecting'}
    </span>
  );
}

export function ScreenGlow() {
  const [on, setOn] = useState(false);
  useEffect(() => {
    const check = () => setOn(!!document.querySelector('.ai-working'));
    check();
    const mo = new MutationObserver(check);
    mo.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['class'] });
    return () => mo.disconnect();
  }, []);
  return <div className={'screen-glow' + (on ? ' on' : '')} aria-hidden="true" />;
}

export function ToastHost() {
  const [items, setItems] = useState([]);
  useEffect(() => {
    let n = 0;
    const on = (e) => {
      const id = ++n;
      setItems((l) => [...l, { id, text: e.detail.text }]);
      setTimeout(() => setItems((l) => l.filter((x) => x.id !== id)), e.detail.ms);
    };
    bus.addEventListener('toast', on);
    return () => bus.removeEventListener('toast', on);
  }, []);
  return (
    <div className="toasts" role="status" aria-live="polite">
      {items.map((t) => <p key={t.id} className="toast"><Ico n="check" size={16} />{t.text}</p>)}
    </div>
  );
}

// Label shown inside a card with the .ai-working glow (the glow itself is decorative CSS).
export function Working({ text }) {
  return <p className="ai-label" aria-live="polite"><Ico n="sparkles" size={16} />{text}</p>;
}

// Skeleton placeholder instead of "Loading...".
export function Skel({ rows = 3, label = 'Loading' }) {
  return (
    <div className="skel" role="status" aria-label={label}>
      {Array.from({ length: rows }, (_, i) => <span key={i} style={{ width: `${90 - i * 18}%` }} />)}
    </div>
  );
}

// Button with leading icon. variant: 'primary' | undefined (secondary) | 'ghost'.
export function Btn({ icon, variant, className = '', children, ...rest }) {
  return (
    <button type="button" className={`${variant || ''} ${className}`.trim()} {...rest}>
      {icon && <Ico n={icon} />}{children}
    </button>
  );
}
export function IconBtn({ icon, label, ...rest }) {
  return <button type="button" className="ghost icon" aria-label={label} title={rest.title || label} {...rest}><Ico n={icon} /></button>;
}

// "?" help with the long explanation as a tooltip (hover and keyboard focus).
export function Tip({ text }) {
  const id = useId();
  return (
    <span className="tip">
      <button type="button" className="ghost icon sm" aria-label="Help" aria-describedby={id}><Ico n="help" size={16} /></button>
      <span role="tooltip" id={id}>{text}</span>
    </span>
  );
}

// Overflow menu for less-used actions. Children are buttons/links; clicking any closes it.
export function Menu({ label = 'More actions', children }) {
  const [open, setOpen] = useState(false);
  const box = useRef(null);
  const btn = useRef(null);
  useEffect(() => {
    if (!open) return;
    const click = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const key = (e) => { if (e.key === 'Escape') { setOpen(false); btn.current?.focus(); } };
    document.addEventListener('mousedown', click);
    document.addEventListener('keydown', key);
    return () => { document.removeEventListener('mousedown', click); document.removeEventListener('keydown', key); };
  }, [open]);
  return (
    <span className="menu" ref={box}>
      <button type="button" ref={btn} className="ghost icon" aria-label={label} title={label} aria-haspopup="true" aria-expanded={open} onClick={() => setOpen(!open)}><Ico n="more" /></button>
      {open && <div className="menu-list" onClick={() => setOpen(false)}>{children}</div>}
    </span>
  );
}

// Shown where this browser holds the quiz's edit key.
export function Owner({ className = '' }) {
  return (
    <span className={`owner ${className}`.trim()} role="note" aria-label="You own this quiz" title="You uploaded this quiz. Your attempts are listed but not ranked.">
      <Ico n="user" size={14} />Owner
    </span>
  );
}
