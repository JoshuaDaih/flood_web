import json
import math
import numpy as np


def write_3d_html(
    out_path,
    frames,
    terrain,
    sea,
    towns,
    kk,
    dx,
    series,
    labels,
    fc=None,
    title="3D 淹水模擬",
    evac_depth=0.5,
    warn_depth=0.3,
):
    """根據 flood_sim.py 產生的模擬結果，輸出可互動的 3D 淹水 HTML 視圖。"""
    if not frames:
        return False

    # 將地形與海域遮罩對齊 frames 的縮放倍率 kk
    z_base = np.asarray(terrain[::kk, ::kk], dtype=np.float32)
    sea_sub = np.asarray(sea[::kk, ::kk], dtype=bool)
    ny, nx = z_base.shape

    # 為了讓瀏覽器 3D 渲染流暢，網格上限縮減至約 120x120
    stride = max(1, int(math.ceil(max(ny, nx) / 120)))
    z_grid = z_base[::stride, ::stride]
    sea_grid = sea_sub[::stride, ::stride]
    z_clean = np.where(np.isfinite(z_grid), z_grid, 0.0)
    z_clean = np.where(sea_grid, np.minimum(z_clean, 0.0), z_clean)

    # 若影格數過多，等距抽樣至最多 30 格，避免 HTML 檔案過大
    max_frames = 30
    if len(frames) > max_frames:
        idx_list = np.linspace(0, len(frames) - 1, max_frames, dtype=int).tolist()
    else:
        idx_list = list(range(len(frames)))

    step_km = (dx * kk * stride) / 1000.0
    sy, sx = z_clean.shape
    x_coords = [round(i * step_km, 3) for i in range(sx)]
    y_coords = [round(j * step_km, 3) for j in range(sy)]

    z_list = np.round(z_clean, 2).tolist()
    z_min = float(np.nanmin(z_clean))
    z_max = float(np.nanmax(z_clean))

    frame_data = []
    for idx in idx_list:
        f = frames[idx]
        d_raw = np.asarray(f["d"], dtype=np.float32)[::stride, ::stride]
        # 對齊形狀（避免邊界相差 1 格）
        h = min(sy, d_raw.shape[0])
        w = min(sx, d_raw.shape[1])
        d_aligned = np.full((sy, sx), np.nan, dtype=np.float32)
        d_aligned[:h, :w] = d_raw[:h, :w]

        # 只顯示水深 >= 0.03m 的水面高度（地形高度 + 水深）
        wet = np.isfinite(d_aligned) & (d_aligned >= 0.03)
        water_z = np.where(wet, z_clean + d_aligned, np.nan)
        water_z_list = [
            [None if np.isnan(v) else round(float(v), 2) for v in row]
            for row in water_z
        ]
        depth_list = [
            [None if np.isnan(v) else round(float(v), 2) for v in row]
            for row in np.where(wet, d_aligned, np.nan)
        ]

        lbl = labels[idx] if idx < len(labels) else f"Frame {idx}"
        frame_data.append({
            "label": lbl,
            "water_z": water_z_list,
            "depth": depth_list,
            "dmax": round(float(f.get("dmax", 0.0)), 2),
            "cum": round(float(f.get("cum", 0.0)), 1),
            "area": round(float(f.get("area", 0.0)), 2),
        })

    payload = {
        "title": title,
        "x": x_coords,
        "y": y_coords,
        "z": z_list,
        "z_min": round(z_min, 2),
        "z_max": round(max(z_max, z_min + 10.0), 2),
        "frames": frame_data,
        "warn_depth": warn_depth,
        "evac_depth": evac_depth,
    }

    html = f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<script src="https://cdn.plot.ly/plotly-2.32.0.min.js"></script>
<style>
  body {{ margin: 0; font-family: 'Segoe UI', sans-serif; background: #121212; color: #eee; }}
  #topbar {{ padding: 12px 20px; background: #1e1e1e; display: flex; flex-wrap: wrap; align-items: center; gap: 15px; border-bottom: 1px solid #333; }}
  #plot {{ width: 100vw; height: calc(100vh - 75px); }}
  input[type="range"] {{ width: 260px; }}
  button {{ padding: 6px 14px; background: #007bff; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-weight: bold; }}
  button:hover {{ background: #0056b3; }}
  .stat {{ font-size: 14px; color: #90caf9; }}
</style>
</head>
<body>
<div id="topbar">
  <strong>{title}</strong>
  <button id="playBtn" onclick="togglePlay()">▶ 播放</button>
  <input id="slider" type="range" min="0" max="{len(frame_data) - 1}" value="{len(frame_data) - 1}" oninput="showFrame(this.value)">
  <span id="frameInfo" class="stat"></span>
</div>
<div id="plot"></div>

<script>
const DATA = {json.dumps(payload, ensure_ascii=False)};
let currentIdx = DATA.frames.length - 1;
let timer = null;

function buildTraces(idx) {{
  const f = DATA.frames[idx];
  return [
    {{
      type: 'surface',
      name: '地形',
      x: DATA.x,
      y: DATA.y,
      z: DATA.z,
      colorscale: 'Earth',
      showscale: false,
      opacity: 0.95,
      hovertemplate: 'X: %{{x}} km<br>Y: %{{y}} km<br>海拔: %{{z}} m<extra>地形</extra>'
    }},
    {{
      type: 'surface',
      name: '積水',
      x: DATA.x,
      y: DATA.y,
      z: f.water_z,
      surfacecolor: f.depth,
      colorscale: [[0, '#4fc3f7'], [0.5, '#0288d1'], [1, '#0d47a1']],
      cmin: 0.03,
      cmax: Math.max(DATA.evac_depth * 2, 1.0),
      colorbar: {{ title: '水深 (m)', x: 1.02 }},
      opacity: 0.85,
      hovertemplate: 'X: %{{x}} km<br>Y: %{{y}} km<br>水位: %{{z}} m<br>水深: %{{surfacecolor}} m<extra>積水</extra>'
    }}
  ];
}}

const layout = {{
  paper_bgcolor: '#121212',
  font: {{ color: '#eee' }},
  margin: {{ l: 0, r: 0, t: 10, b: 0 }},
  scene: {{
    xaxis: {{ title: '東西距離 (km)' }},
    yaxis: {{ title: '南北距離 (km)' }},
    zaxis: {{ title: '海拔 (m)', range: [DATA.z_min, DATA.z_max] }},
    aspectratio: {{ x: 1, y: 1, z: 0.35 }}
  }}
}};

function updateInfo(idx) {{
  const f = DATA.frames[idx];
  document.getElementById('frameInfo').innerText =
    `時間: ${{f.label}} ｜ 最大水深: ${{f.dmax}} m ｜ 累積雨量: ${{f.cum}} mm ｜ 淹水面積: ${{f.area}} km²`;
}}

function showFrame(idx) {{
  currentIdx = parseInt(idx, 10);
  document.getElementById('slider').value = currentIdx;
  updateInfo(currentIdx);
  Plotly.react('plot', buildTraces(currentIdx), layout);
}}

function togglePlay() {{
  const btn = document.getElementById('playBtn');
  if (timer) {{
    clearInterval(timer);
    timer = null;
    btn.innerText = '▶ 播放';
  }} else {{
    btn.innerText = '⏸ 暫停';
    timer = setInterval(() => {{
      currentIdx = (currentIdx + 1) % DATA.frames.length;
      showFrame(currentIdx);
    }}, 500);
  }}
}}

Plotly.newPlot('plot', buildTraces(currentIdx), layout, {{ responsive: true }});
updateInfo(currentIdx);
</script>
</body>
</html>
"""

    with open(out_path, "w", encoding="utf-8") as fp:
        fp.write(html)
    return True