// Tiny helpers for the demo web pages. No React here on purpose:
// the project is about security, so the UI is plain HTML strings.

/** Escape text before putting it in HTML, so a name like <script> can't run. */
export const esc = (s: unknown) =>
  String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

export function page(title: string, body: string, accent = "#4f46e5") {
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(title)}</title>
<style>
  body{font-family:system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#1f2937;background:#f9fafb}
  h1{color:${accent}} h2{margin-top:2rem}
  .card{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:1rem 1.25rem;margin:1rem 0}
  button,.btn{background:${accent};color:#fff;border:0;border-radius:8px;padding:.5rem 1rem;cursor:pointer;text-decoration:none;display:inline-block;font-size:.95rem}
  button.danger{background:#dc2626} button.ghost{background:#e5e7eb;color:#111}
  code,pre{background:#f3f4f6;border-radius:6px;padding:.1rem .35rem;font-size:.85rem}
  pre{padding:.75rem;overflow:auto;white-space:pre-wrap;word-break:break-all}
  table{width:100%;border-collapse:collapse;font-size:.9rem} td,th{text-align:left;padding:.4rem;border-bottom:1px solid #eee}
  .pill{display:inline-block;background:#eef2ff;color:#3730a3;border-radius:99px;padding:.05rem .55rem;font-size:.8rem;margin:.1rem}
  .bad{background:#fee2e2;color:#991b1b} .ok{background:#dcfce7;color:#166534}
  form{display:inline}
</style></head><body>${body}</body></html>`;
}
