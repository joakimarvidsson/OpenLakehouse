// Small original stroke icon set (24x24 grid).
const PATHS: Record<string, string> = {
  home: "M3 11l9-7 9 7M5 10v10h5v-6h4v6h5V10",
  folder: "M3 6h6l2 2h10v11H3z",
  database: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zm0 0v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  code: "M8 8l-5 4 5 4M16 8l5 4-5 4M14 4l-4 16",
  flow: "M4 5h6v5H4zM14 14h6v5h-6zM7 10v3a2 2 0 002 2h5",
  brain: "M9 4a3 3 0 00-3 3v.5A3 3 0 004 10.5 3 3 0 006 14v.5A3 3 0 009 18h1V4zM15 4a3 3 0 013 3v.5a3 3 0 012 3 3 3 0 01-2 3.5v.5a3 3 0 01-3 3h-1V4z",
  chart: "M4 20V10M10 20V4M16 20v-7M22 20H2",
  cpu: "M7 7h10v10H7zM10 2v3M14 2v3M10 19v3M14 19v3M2 10h3M2 14h3M19 10h3M19 14h3",
  gear: "M12 9a3 3 0 100 6 3 3 0 000-6zM19 12l2-1-1-3-2 .2-1.3-1.5.5-2L14 3l-1 2h-2L10 3 7.8 4.7l.5 2L7 8.2 5 8 4 11l2 1v0l-2 1 1 3 2-.2 1.3 1.5-.5 2L10 21l1-2h2l1 2 2.2-1.7-.5-2 1.3-1.5 2 .2 1-3z",
  search: "M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-5-5",
  sun: "M12 8a4 4 0 100 8 4 4 0 000-8zM12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4",
  moon: "M20 14.5A8 8 0 019.5 4a8 8 0 1010.5 10.5z",
  user: "M12 12a4 4 0 100-8 4 4 0 000 8zM4 21a8 8 0 0116 0",
  menu: "M4 6h16M4 12h16M4 18h16",
  play: "M7 4l13 8-13 8z",
  stop: "M6 6h12v12H6z",
  table: "M3 5h18v14H3zM3 10h18M3 15h18M9 5v14",
  chevron: "M9 6l6 6-6 6",
  plus: "M12 5v14M5 12h14",
  download: "M12 4v11M7 10l5 5 5-5M5 20h14",
  refresh: "M20 11a8 8 0 10-2.3 5.7M20 4v7h-7",
  logout: "M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10",
  save: "M5 4h11l3 3v13H5zM8 4v5h7V4M8 20v-6h8v6",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13",
  clock: "M12 3a9 9 0 100 18 9 9 0 000-18zM12 7v5l3 2",
  plug: "M9 3v5M15 3v5M6 8h12v3a6 6 0 01-12 0zM12 17v4",
  upload: "M12 20V9M7 14l5-5 5 5M5 4h14",
  edit: "M4 20h4L19 9l-4-4L4 16zM13 7l4 4",
  notebook: "M6 3h12v18H6zM9 3v18M12 8h4M12 12h4",
  external: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6",
  chat: "M4 5h16v11H9l-5 4zM8 9h8M8 12h5",
};

export function Icon({ name, size = 16, className }: { name: keyof typeof PATHS | string; size?: number; className?: string }) {
  return (
    <svg
      className={`icon ${className ?? ""}`}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={PATHS[name] ?? ""} />
    </svg>
  );
}
