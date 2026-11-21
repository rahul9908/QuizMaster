// Inline SVG icons (no icon library): 24px grid, one 1.75 stroke. Decorative: hidden from assistive tech.
const P = {
  mark: <><rect x="3" y="3" width="18" height="18" rx="4" /><path d="M9.5 9.2a2.6 2.6 0 1 1 3.6 2.4c-.7.4-1.1.9-1.1 1.7M12 16.6v.1" /></>,
  library: <><rect x="4" y="4" width="6.5" height="6.5" rx="1" /><rect x="13.5" y="4" width="6.5" height="6.5" rx="1" /><rect x="4" y="13.5" width="6.5" height="6.5" rx="1" /><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1" /></>,
  coin: <path d="M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M15 9.2c-.5-.9-1.6-1.4-3-1.4c-1.7 0-2.9.8-2.9 2s1.1 1.7 2.9 2.1s2.9 1 2.9 2.2s-1.2 2-2.9 2c-1.4 0-2.6-.6-3.1-1.6M12 6v1.8M12 16.2V18" />,
  trash: <path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3" />,
  board: <path d="M8 4h8v6a4 4 0 0 1-8 0zM8 6H4v1a3 3 0 0 0 4 3M16 6h4v1a3 3 0 0 1-4 3M12 14v4M8 20h8" />,
  history: <path d="M4 12a8 8 0 1 0 2.5-5.8L4 8.5M4 4v4.5h4.5M12 8v4.5l3 1.8" />,
  bell: <path d="M6 17V11a6 6 0 0 1 12 0v6l1.5 2h-15zM10 21h4" />,
  user: <><circle cx="12" cy="8.5" r="3.5" /><path d="M5 20c.8-3.6 3.7-5.5 7-5.5s6.2 1.9 7 5.5" /></>,
  upload: <path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3" />,
  play: <path d="M7 5l12 7-12 7z" />,
  edit: <path d="M4 20l1-4L16.5 4.5a2 2 0 0 1 3 3L8 19zM14 7l3 3" />,
  link: <path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1" />,
  hint: <path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z" />,
  retry: <path d="M20 12a8 8 0 1 1-2.5-5.8M20 4v5h-5" />,
  sparkles: <path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 16l.7 2 2 .7-2 .7-.7 2-.7-2-2-.7 2-.7z" />,
  back: <path d="M19 12H5m0 0l6-6m-6 6l6 6" />,
  next: <path d="M5 12h14m0 0l-6-6m6 6l-6 6" />,
  more: <><circle cx="5" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" /></>,
  check: <path d="M5 12.5l4.5 4.5L19 7.5" />,
  file: <path d="M7 3h7l5 5v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1zM14 3v5h5" />,
  flag: <path d="M5 21V4m0 0h11l-2 4 2 4H5" />,
  sound: <path d="M4 9.5h3.5L12 6v12l-4.5-3.5H4zM15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11" />,
  mute: <path d="M4 9.5h3.5L12 6v12l-4.5-3.5H4zM16 9.5l5 5M21 9.5l-5 5" />,
  mic: <path d="M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M9 21h6" />,
  send: <path d="M4 12L20 4l-5 16-3.5-6.5zM11.5 13.5L20 4" />,
  help: <><circle cx="12" cy="12" r="9" /><path d="M9.7 9.5a2.4 2.4 0 1 1 3.4 2.2c-.6.3-1.1.8-1.1 1.6M12 16.6v.1" /></>,
};
// The app's mark: a question mark wearing a crown (quiz + master).
export function BrandMark({ size = 32 }) {
  return (
    <svg className="brand-mark" width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <rect width="32" height="32" rx="8" fill="#3E6AE1" />
      <path d="M10.5 11.6 9.4 6.4l3.6 2.7L16 4.8l3 4.3 3.6-2.7-1.1 5.2z" fill="#F5B932" stroke="#F5B932" strokeWidth="0.8" strokeLinejoin="round" />
      <path d="M12.3 16.4a3.7 3.7 0 1 1 5.5 3.2c-1.1.6-1.8 1.3-1.8 2.5v.6" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="16" cy="26.4" r="1.55" fill="#fff" />
    </svg>
  );
}

export default function Ico({ n, size = 20 }) {
  return (
    <svg className="ico" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">{P[n]}</svg>
  );
}
