import os
import re
import sys
import math
import uuid
import atexit
import datetime
import threading
import subprocess
from flask import Flask, render_template, jsonify, send_from_directory, request

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "flood_results")

jobs_lock = threading.Lock()
jobs = {}
active_job_id = None
active_process = None


def no_cache_json(payload, status=200):
    resp = jsonify(payload)
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


def update_job(job_id, **kwargs):
    with jobs_lock:
        if job_id in jobs:
            jobs[job_id].update(kwargs)


def is_cancelled(job_id):
    with jobs_lock:
        return bool(jobs.get(job_id, {}).get("cancelled"))


def cleanup_child():
    with jobs_lock:
        proc = active_process
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass


atexit.register(cleanup_child)


def run_worker(job_id, cmd, mode, target_date):
    global active_job_id, active_process
    log_lines = []
    total_h = None
    process = None
    date_prefix = f"[{target_date}] " if target_date else ""

    try:
        if is_cancelled(job_id):
            return

        # 先清掉上一輪的結果檔，避免失敗或缺少檔案時誤顯示舊圖
        for old_file in ("hazard_map.png", "max_depth.png", "flood_3d.html"):
            old_path = os.path.join(OUTPUT_DIR, old_file)
            if os.path.exists(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        print(f"[啟動指令] {' '.join(cmd)}", flush=True)
        process = subprocess.Popen(
            cmd,
            cwd=BASE_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            env=env
        )

        with jobs_lock:
            if jobs.get(job_id, {}).get("cancelled"):
                process.terminate()
                return
            active_process = process

        for line in process.stdout:
            if is_cancelled(job_id):
                break
            print(line, end='', flush=True)
            log_lines.append(line)

            if "reading x/y" in line:
                update_job(job_id, percent=5, text=f"{date_prefix}讀取地形資料中...")
            elif "Elevation: downloading" in line:
                update_job(job_id, percent=5, text=f"{date_prefix}下載地形資料中...")
            elif "Elevation: using cached" in line:
                update_job(job_id, percent=5, text=f"{date_prefix}載入快取地形資料中...")
            elif "Rain: downloading" in line:
                update_job(job_id, percent=8, text=f"{date_prefix}下載降雨資料中...")
            elif "Rain: using cached" in line:
                update_job(job_id, percent=8, text=f"{date_prefix}載入快取降雨資料中...")
            elif "Warm-up:" in line:
                update_job(job_id, percent=10, text=f"{date_prefix}河川預熱運算中...")

            m_total = re.search(r"simulate\s+([\d.]+)\s*h", line)
            if m_total:
                total_h = float(m_total.group(1))

            m_step = re.search(r"^\s*T\+(\d+):(\d+).*?\(ETA\s*([\d,]+)\s*s\)", line)
            if m_step and total_h:
                cur_h = int(m_step.group(1)) + int(m_step.group(2)) / 60.0
                if cur_h >= total_h:
                    update_job(job_id, percent=95, text=f"{date_prefix}運算完成，正在繪製圖表與 3D 檔案...")
                else:
                    pct = min(95, 10 + int((cur_h / total_h) * 85))
                    with jobs_lock:
                        prev_pct = jobs.get(job_id, {}).get("percent", 0)
                    update_job(
                        job_id,
                        percent=max(prev_pct, pct),
                        text=(
                            f"{date_prefix}模擬中 {m_step.group(1)}:{m_step.group(2)} / {total_h:g} 小時"
                            f"（剩餘約 {m_step.group(3)} 秒）"
                        )
                    )

        process.wait()
        if is_cancelled(job_id):
            return

        full_log = "".join(log_lines)
        if process.returncode != 0:
            update_job(
                job_id,
                status="error",
                text="執行失敗",
                message=f"flood_sim.py 執行失敗（錯誤碼: {process.returncode}）",
                log=full_log
            )
            return

        has_3d = os.path.exists(os.path.join(OUTPUT_DIR, 'flood_3d.html'))
        has_hazard = os.path.exists(os.path.join(OUTPUT_DIR, 'hazard_map.png'))
        has_depth = os.path.exists(os.path.join(OUTPUT_DIR, 'max_depth.png'))

        date_note = f"，日期：{target_date}" if target_date else ""
        update_job(
            job_id,
            status="success",
            percent=100,
            text=f"{date_prefix}模擬完成！",
            message=f"模擬執行完成！（模式：{mode}{date_note}）",
            image_url="/results/hazard_map.png" if has_hazard else None,
            depth_url="/results/max_depth.png" if has_depth else None,
            html_3d_url="/results/flood_3d.html" if has_3d else None,
            log=full_log
        )

    except Exception as e:
        if not is_cancelled(job_id):
            update_job(
                job_id,
                status="error",
                text="執行發生錯誤",
                message=str(e),
                log="".join(log_lines)
            )
    finally:
        if process is not None and process.stdout is not None:
            try:
                process.stdout.close()
            except Exception:
                pass
        with jobs_lock:
            job = jobs.get(job_id)
            if job:
                if job.get("cancelled"):
                    job["status"] = "cancelled"
                    job["text"] = "已手動停止"
                    job["message"] = "已停止模擬，現在可以重新選擇日期執行。"
                elif job.get("status") == "running":
                    job["status"] = "error"
                    job["text"] = "執行異常中斷"
                    job["message"] = "模擬程序未正常完成。"
            if active_job_id == job_id:
                active_job_id = None
                active_process = None


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/active_job')
def get_active_job():
    with jobs_lock:
        if active_job_id and jobs.get(active_job_id, {}).get("status") == "running":
            job = jobs[active_job_id]
            return no_cache_json({
                "job_id": active_job_id,
                "mode": job.get("mode"),
                "date": job.get("date")
            })
    return no_cache_json({"job_id": None})


@app.route('/progress/<job_id>')
def get_progress(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return no_cache_json({"status": "error", "message": "找不到這筆模擬任務（伺服器可能已重新啟動）。"}, 404)
        return no_cache_json(dict(job))


@app.route('/stop_simulation', methods=['POST'])
def stop_simulation():
    global active_job_id, active_process
    with jobs_lock:
        jid = active_job_id
        proc = active_process
        if not jid:
            return no_cache_json({"status": "idle", "message": "目前沒有執行中的模擬。"})
        if jid in jobs:
            jobs[jid]["cancelled"] = True
            jobs[jid]["text"] = "正在停止模擬..."

    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass

    with jobs_lock:
        if jid in jobs:
            jobs[jid]["status"] = "cancelled"
            jobs[jid]["text"] = "已手動停止"
            jobs[jid]["message"] = "已停止模擬，現在可以重新選擇日期執行。"
        if active_job_id == jid:
            active_job_id = None
            active_process = None

    print("[已手動停止模擬]", flush=True)
    return no_cache_json({"status": "stopped", "message": "已停止模擬。"})


@app.route('/run_simulation', methods=['POST'])
def run_simulation():
    global active_job_id, active_process
    data = request.get_json(silent=True) or {}
    mode = data.get('mode', 'taipei')
    raw_date = (data.get('date') or '').strip()
    print(f"[收到模擬請求] mode={mode}, date={raw_date!r}", flush=True)

    with jobs_lock:
        if active_job_id and jobs.get(active_job_id, {}).get("status") == "running":
            cur = jobs[active_job_id]
            busy_label = f"{cur.get('mode')} / {cur.get('date')}" if cur.get("date") else str(cur.get("mode"))
            return no_cache_json({
                "status": "busy",
                "job_id": active_job_id,
                "message": f"目前已有模擬正在執行中（{busy_label}），請先按「停止模擬」再跑其他日期。"
            })

    target_date = None
    if mode in ('taipei', 'my_location'):
        if not raw_date:
            return no_cache_json({"status": "error", "message": "請提供預測日期！"})
        try:
            datetime.date.fromisoformat(raw_date)
        except ValueError:
            return no_cache_json({"status": "error", "message": f"日期格式不正確：{raw_date}"})
        target_date = raw_date

    if mode == 'taipei':
        if not os.path.exists(os.path.join(BASE_DIR, "taipei_lon_data")):
            return no_cache_json({
                "status": "error",
                "message": "找不到 taipei_lon_data 資料夾，請確認資料夾已放在專案根目錄，或先改用 Demo 模式測試。"
            })

        cmd = [
            sys.executable, "-X", "utf8", "-u", "flood_sim.py",
            "--dem", "taipei_lon_data",
            "--rain", "online",
            "--start", target_date,
            "--end", target_date,
            "--out", OUTPUT_DIR,
            "--no-animation"
        ]
    elif mode == 'my_location':
        try:
            lat = float(data.get('lat'))
            lon = float(data.get('lon'))
        except (TypeError, ValueError):
            return no_cache_json({"status": "error", "message": "座標格式不正確，請重新允許瀏覽器定位。"})
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return no_cache_json({"status": "error", "message": "座標超出合法範圍。"})

        radius_km = 3.0
        d_lat = radius_km / 111.0
        d_lon = radius_km / (111.0 * max(math.cos(math.radians(lat)), 0.1))

        area_str = (
            f"{round(lat - d_lat, 4)},{round(lon - d_lon, 4)},"
            f"{round(lat + d_lat, 4)},{round(lon + d_lon, 4)}"
        )
        cmd = [
            sys.executable, "-X", "utf8", "-u", "flood_sim.py",
            "--dem", "online",
            "--area", area_str,
            "--cell", "100",
            "--rain", "online",
            "--start", target_date,
            "--end", target_date,
            "--out", OUTPUT_DIR,
            "--no-animation"
        ]
    elif mode in ('valley', 'basin', 'coast'):
        cmd = [
            sys.executable, "-X", "utf8", "-u", "flood_sim.py",
            "--demo", mode,
            "--out", OUTPUT_DIR,
            "--no-animation"
        ]
    else:
        return no_cache_json({"status": "error", "message": f"不支援的模擬模式：{mode}"})

    job_id = uuid.uuid4().hex
    with jobs_lock:
        if active_job_id and jobs.get(active_job_id, {}).get("status") == "running":
            cur = jobs[active_job_id]
            busy_label = f"{cur.get('mode')} / {cur.get('date')}" if cur.get("date") else str(cur.get("mode"))
            return no_cache_json({
                "status": "busy",
                "job_id": active_job_id,
                "message": f"目前已有模擬正在執行中（{busy_label}），請先按「停止模擬」再跑其他日期。"
            })
        active_job_id = job_id
        active_process = None
        jobs[job_id] = {
            "status": "running",
            "mode": mode,
            "date": target_date,
            "cancelled": False,
            "percent": 0,
            "text": f"[{target_date}] 啟動模擬中..." if target_date else "啟動模擬中...",
            "message": "",
            "image_url": None,
            "depth_url": None,
            "html_3d_url": None,
            "log": ""
        }

    t = threading.Thread(target=run_worker, args=(job_id, cmd, mode, target_date), daemon=True)
    t.start()

    return no_cache_json({"status": "started", "job_id": job_id})


@app.route('/results/<path:filename>')
def get_results(filename):
    return send_from_directory(OUTPUT_DIR, filename)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, threaded=True)
