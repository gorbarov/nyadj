#!/usr/bin/env python3
"""Generate standalone interactive HTML playlist viewer for all 442 tracks."""
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
seed = json.loads((BASE / "data" / "playlist_seed.json").read_text(encoding="utf-8"))
blocks = seed["blocks"]
tracks = [
    [t["artist"], t["title"], t["block"], t["lang"], t["default_mode"], 1 if t.get("karaoke") else 0]
    for t in seed["tracks"]
]

html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>🎄 Плейлист «Включи Би-2» — 442 трека по категориям</title>
  <style>
    :root {{
      --bg: #0b1020; --card: #141c33; --border: rgba(255,255,255,0.12);
      --gold: #fbbf24; --cyan: #38bdf8; --text: #f8fafc; --muted: #94a3b8; --red: #ef4444;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; padding: 24px 16px 60px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top, #172554 0%, var(--bg) 60%); color: var(--text);
    }}
    .wrap {{ max-width: 1040px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }}
    h1 {{ margin: 0; font-size: 28px; }}
    .stats {{ display: flex; flex-wrap: wrap; gap: 10px; }}
    .pill {{
      background: var(--card); border: 1px solid var(--border);
      padding: 7px 14px; border-radius: 999px; font-size: 13px; font-weight: 600;
    }}
    .controls {{
      position: sticky; top: 10px; z-index: 20;
      background: rgba(15,23,42,0.92); backdrop-filter: blur(12px);
      border: 1px solid var(--border); border-radius: 18px; padding: 14px;
      display: flex; flex-direction: column; gap: 10px;
    }}
    .row {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
    .input {{
      flex: 1; min-width: 220px; background: rgba(0,0,0,0.35); border: 1px solid var(--border);
      color: #fff; padding: 11px 14px; border-radius: 12px; font-size: 15px; outline: none;
    }}
    .btn {{
      border: none; border-radius: 12px; padding: 10px 14px; font-size: 13px; font-weight: 800;
      background: linear-gradient(135deg, #f59e0b, #ea580c); color: #fff; cursor: pointer;
    }}
    .btn.sec {{ background: rgba(255,255,255,0.1); }}
    .chips {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    .chip {{
      background: rgba(255,255,255,0.07); border: 1px solid var(--border);
      color: #e2e8f0; border-radius: 999px; padding: 6px 12px; font-size: 13px; font-weight: 600; cursor: pointer;
    }}
    .chip.active {{ background: rgba(56,189,248,0.28); border-color: var(--cyan); color: #fff; }}
    .block-card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 18px; overflow: hidden;
    }}
    .block-head {{
      padding: 14px 18px; background: rgba(255,255,255,0.04);
      border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center;
    }}
    .block-head h2 {{ margin: 0; font-size: 18px; }}
    .track-grid {{
      display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
      gap: 8px; padding: 14px;
    }}
    .track {{
      display: flex; justify-content: space-between; align-items: center; gap: 8px;
      padding: 9px 12px; border-radius: 12px; background: rgba(255,255,255,0.035);
      border: 1px solid rgba(255,255,255,0.07);
    }}
    .track.marked {{ opacity: 0.45; text-decoration: line-through; border-color: rgba(239,68,68,0.5); }}
    .t-art {{ font-size: 12px; color: var(--gold); font-weight: 700; }}
    .t-tit {{ font-size: 14px; font-weight: 700; }}
    .t-meta {{ font-size: 11px; color: var(--muted); margin-top: 2px; }}
    .del-btn {{
      background: transparent; border: 1px solid rgba(255,255,255,0.14); color: var(--muted);
      border-radius: 8px; padding: 4px 8px; cursor: pointer; font-size: 12px; flex-shrink: 0;
    }}
    .del-btn:hover {{ border-color: var(--red); color: #fff; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>🎄 Плейлист «Включи Би-2»</h1>
    <div class="stats" id="stats"></div>

    <div class="controls">
      <div class="row">
        <input class="input" id="q" placeholder="🔎 Поиск по артисту или песне..." oninput="render()" />
        <button class="btn sec" onclick="toggleLang()" id="langBtn">Язык: Все</button>
        <button class="btn" onclick="copyRemoved()" id="copyBtn" style="display:none;">📋 Скопировать вычеркнутые (0)</button>
      </div>
      <div class="chips" id="chips"></div>
    </div>

    <div id="content" style="display:flex; flex-direction:column; gap:16px;"></div>
  </div>

  <script>
    const BLOCKS = {json.dumps(blocks, ensure_ascii=False)};
    const TRACKS = {json.dumps(tracks, ensure_ascii=False)};
    const MODE_RU = {{ full: 'Целиком', dance: 'Хитовая (~95с)', popurri: 'Хитовая (~75с)', reels: 'Короткая' }};
    let activeBlock = 'all';
    let langFilter = 'all';
    const removed = new Set();

    function esc(s) {{ return String(s||'').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c])); }}

    const ruCnt = TRACKS.filter(t => t[3] === 'ru').length;
    const enCnt = TRACKS.length - ruCnt;
    document.getElementById('stats').innerHTML = `
      <div class="pill">🎵 Всего треков: <b>${{TRACKS.length}}</b> (~24 часа)</div>
      <div class="pill">🇷🇺 Русских: <b>${{ruCnt}}</b> (${{Math.round(ruCnt*100/TRACKS.length)}}%)</div>
      <div class="pill">🌍 Зарубежных: <b>${{enCnt}}</b> (${{Math.round(enCnt*100/TRACKS.length)}}%)</div>
      <div class="pill">📁 Категорий: <b>${{Object.keys(BLOCKS).length}}</b></div>
      <div class="pill">💡 Можно тыкать ✕ на лишние треки и скопировать список правок</div>
    `;

    function renderChips() {{
      const items = [['all', `🔥 Все (${{TRACKS.length}})`]];
      for (const [k, v] of Object.entries(BLOCKS)) {{
        const cnt = TRACKS.filter(t => t[2] === k).length;
        items.push([k, `${{v.emoji}} ${{v.name.split('(')[0].trim()}} (${{cnt}})`]);
      }}
      document.getElementById('chips').innerHTML = items.map(([k, lbl]) => `
        <button class="chip ${{k===activeBlock?'active':''}}" onclick="activeBlock='${{k}}';renderChips();render();">${{esc(lbl)}}</button>
      `).join('');
    }}

    function toggleLang() {{
      langFilter = langFilter === 'all' ? 'ru' : (langFilter === 'ru' ? 'en' : 'all');
      document.getElementById('langBtn').textContent = 'Язык: ' + (langFilter === 'all' ? 'Все' : (langFilter === 'ru' ? '🇷🇺 Русские' : '🌍 Зарубеж'));
      render();
    }}

    function toggleMark(key) {{
      if (removed.has(key)) removed.delete(key);
      else removed.add(key);
      const cb = document.getElementById('copyBtn');
      cb.style.display = removed.size ? 'inline-block' : 'none';
      cb.textContent = `📋 Скопировать вычеркнутые (${{removed.size}})`;
      render();
    }}

    async function copyRemoved() {{
      const text = 'Убрать из плейлиста:\\n' + Array.from(removed).map(x => '- ' + x).join('\\n');
      try {{ await navigator.clipboard.writeText(text); alert('Скопировано! Просто скинь список в чат.'); }}
      catch (_) {{ prompt('Скопируй список:', text); }}
    }}

    function render() {{
      const q = document.getElementById('q').value.trim().toLowerCase().replace(/ё/g,'е');
      const blockIds = activeBlock === 'all' ? Object.keys(BLOCKS) : [activeBlock];
      const out = [];
      for (const bid of blockIds) {{
        const meta = BLOCKS[bid];
        const list = TRACKS.filter(t => {{
          if (t[2] !== bid) return false;
          if (langFilter !== 'all' && t[3] !== langFilter) return false;
          if (q && !(t[0] + ' ' + t[1]).toLowerCase().replace(/ё/g,'е').includes(q)) return false;
          return true;
        }});
        if (!list.length) continue;
        out.push(`
          <div class="block-card">
            <div class="block-head">
              <h2>${{meta.emoji}} ${{esc(meta.name)}}</h2>
              <span style="font-size:13px; color:#94a3b8; font-weight:700;">${{list.length}} треков</span>
            </div>
            <div class="track-grid">
              ${{list.map(t => {{
                const key = `${{t[0]}} — ${{t[1]}}`;
                const isM = removed.has(key);
                return `<div class="track ${{isM?'marked':''}}">
                  <div style="min-width:0;">
                    <div class="t-art">${{esc(t[0])}}</div>
                    <div class="t-tit">${{esc(t[1])}}</div>
                    <div class="t-meta">${{t[3]==='ru'?'🇷🇺':'🌍'}} · ${{MODE_RU[t[4]] || t[4]}} ${{t[5] ? '· 🎤 караоке' : ''}}</div>
                  </div>
                  <button class="del-btn" onclick="toggleMark('${{esc(key)}}')" title="Отметить на удаление">${{isM?'↺':'✕'}}</button>
                </div>`;
              }}).join('')}}
            </div>
          </div>
        `);
      }}
      document.getElementById('content').innerHTML = out.length ? out.join('') : '<div style="text-align:center; color:#94a3b8; padding:40px;">Ничего не найдено</div>';
    }}

    renderChips();
    render();
  </script>
</body>
</html>
"""

out = BASE / "Плейлист (обзор 442 треков).html"
out.write_text(html, encoding="utf-8")
print("Generated:", out, f"({len(html)} bytes)")
