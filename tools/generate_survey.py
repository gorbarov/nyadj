#!/usr/bin/env python3
"""Generate standalone 'Три песни.html' survey file from playlist_seed.json to share in group chat."""
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
seed = json.loads((BASE / "data" / "playlist_seed.json").read_text(encoding="utf-8"))
blocks = seed["blocks"]
tracks = [{"artist": t["artist"], "title": t["title"], "block": t["block"]} for t in seed["tracks"]]

html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>🎄 Три песни на Новый год • Включи Би-2</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; padding: 18px 14px 48px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top, #1b2855 0%, #0b1020 65%); color: #f8fafc;
    }}
    .wrap {{ max-width: 560px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; }}
    h1 {{ margin: 0; font-size: 24px; text-align: center; }}
    .sub {{ text-align: center; color: #94a3b8; font-size: 14px; margin: 0; }}
    .card {{ background: #151e38; border: 1px solid rgba(255,255,255,0.12); border-radius: 18px; padding: 15px; }}
    .input {{
      width: 100%; background: rgba(0,0,0,0.35); border: 1px solid rgba(255,255,255,0.16);
      color: #fff; padding: 12px 14px; border-radius: 12px; font-size: 15px; outline: none;
    }}
    .chips {{ display: flex; gap: 6px; overflow-x: auto; padding-bottom: 4px; margin-top: 10px; }}
    .chip {{
      background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.14);
      color: #e2e8f0; border-radius: 999px; padding: 7px 12px; font-size: 13px; font-weight: 600;
      cursor: pointer; white-space: nowrap; flex-shrink: 0;
    }}
    .chip.active {{ background: rgba(56,189,248,0.3); border-color: #38bdf8; color: #fff; }}
    .row {{
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.1);
      border-radius: 12px; padding: 10px 12px;
    }}
    .btn {{
      border: none; border-radius: 12px; padding: 10px 14px; font-size: 14px; font-weight: 800;
      background: linear-gradient(135deg, #f59e0b, #ea580c); color: #fff; cursor: pointer;
    }}
    .btn.sec {{ background: rgba(255,255,255,0.1); }}
    .picked {{ display: flex; flex-direction: column; gap: 8px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>🎄 Выбери 3 песни на Новый год!</h1>
    <p class="sub">Под что ты точно вылезешь из-за стола? Выбери из списка или впиши свои — потом скопируй и скинь в чат.</p>

    <div class="card">
      <div style="font-size:12px; font-weight:800; color:#fbbf24; margin-bottom:8px;">ТВОЙ ВЫБОР (<span id="cnt">0</span> / 3)</div>
      <div class="picked" id="pickedBox"></div>
      <div style="display:flex; gap:8px; margin-top:10px;">
        <input class="input" id="customInput" placeholder="Или впиши свою: Исполнитель - Песня" />
        <button class="btn sec" onclick="addCustom()">➕</button>
      </div>
      <button class="btn" onclick="copyResult()" style="width:100%; margin-top:12px; padding:14px; font-size:16px;">📋 Скопировать ответ для чата</button>
      <div id="copyMsg" style="text-align:center; font-size:13px; color:#6ee7b7; margin-top:8px; min-height:18px;"></div>
    </div>

    <div class="card">
      <input class="input" id="filterInput" placeholder="🔎 Поиск по нашей коллекции (442 трека)..." oninput="renderList()" />
      <div class="chips" id="catChips"></div>
      <div id="listBox" style="display:flex; flex-direction:column; gap:8px; margin-top:10px; max-height:420px; overflow-y:auto;"></div>
    </div>
  </div>

  <script>
    const BLOCKS = {json.dumps(blocks, ensure_ascii=False)};
    const TRACKS = {json.dumps(tracks, ensure_ascii=False)};
    let activeBlock = 'all';
    let picked = [];

    function esc(s) {{ return String(s||'').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c])); }}

    function renderChips() {{
      const items = [['all', '🔥 Все'], ...Object.entries(BLOCKS).map(([k, v]) => [k, `${{v.emoji}} ${{v.name.split('(')[0].trim()}}`])];
      document.getElementById('catChips').innerHTML = items.map(([k, label]) => `
        <button class="chip ${{k===activeBlock?'active':''}}" onclick="activeBlock='${{k}}';renderChips();renderList();">${{esc(label)}}</button>
      `).join('');
    }}

    function toggleSong(str) {{
      if (picked.includes(str)) {{
        picked = picked.filter(x => x !== str);
      }} else {{
        if (picked.length >= 3) {{ alert('Уже выбрано 3 песни — убери одну, чтобы добавить новую!'); return; }}
        picked.push(str);
      }}
      renderPicked(); renderList();
    }}

    function addCustom() {{
      const inp = document.getElementById('customInput');
      const v = inp.value.trim();
      if (!v) return;
      toggleSong(v);
      inp.value = '';
    }}

    function renderPicked() {{
      document.getElementById('cnt').textContent = picked.length;
      document.getElementById('pickedBox').innerHTML = picked.length
        ? picked.map((s, i) => `<div class="row"><span><b>${{i+1}}.</b> ${{esc(s)}}</span><button class="btn sec" style="padding:6px 10px;" onclick="toggleSong('${{esc(s)}}')">✕</button></div>`).join('')
        : '<div style="color:#94a3b8; font-size:13px;">Пока ничего не выбрано — ткни 3 песни ниже!</div>';
    }}

    function renderList() {{
      const q = document.getElementById('filterInput').value.trim().toLowerCase().replace(/ё/g,'е');
      const filtered = TRACKS.filter(t => {{
        if (activeBlock !== 'all' && t.block !== activeBlock) return false;
        if (q && !(t.artist + ' ' + t.title).toLowerCase().replace(/ё/g,'е').includes(q)) return false;
        return true;
      }}).slice(0, 80);
      document.getElementById('listBox').innerHTML = filtered.map(t => {{
        const label = `${{t.artist}} - ${{t.title}}`;
        const isSel = picked.includes(label);
        return `<div class="row">
          <div style="font-weight:700; font-size:14px;">${{esc(t.artist)}} — ${{esc(t.title)}}</div>
          <button class="btn ${{isSel?'sec':''}}" style="padding:8px 12px;" onclick="toggleSong('${{esc(label)}}')">${{isSel?'✔':'Выбрать'}}</button>
        </div>`;
      }}).join('');
    }}

    async function copyResult() {{
      if (!picked.length) {{ alert('Выбери хотя бы одну песню!'); return; }}
      const text = picked.join('\\n');
      try {{
        await navigator.clipboard.writeText(text);
        document.getElementById('copyMsg').textContent = '✅ Скопировано! Просто вставь в чат ведущему.';
      }} catch (_) {{
        prompt('Скопируй и отправь ведущему:', text);
      }}
    }}

    renderChips(); renderPicked(); renderList();
  </script>
</body>
</html>
"""

out = BASE / "Три песни (анкета для чата).html"
out.write_text(html, encoding="utf-8")
print("Created:", out)
