from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import requests
import soundfile as sf

pytestmark = pytest.mark.e2e


_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def _midi_note_name(midi: int) -> str:
    return f"{_NOTE_NAMES[int(midi) % 12]}{int(midi) // 12 - 1}"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_http(url: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            response = requests.get(url, timeout=3)
            if response.status_code == 200:
                return
        except Exception as exc:  # service still starting
            last_error = exc
        time.sleep(0.35)
    raise AssertionError(f"Service did not become ready at {url}: {last_error}")


def _browser_executable() -> str | None:
    env = os.environ.get("M2B_BROWSER_PATH")
    candidates = [env] if env else []
    if os.name == "nt":
        candidates.extend([
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ])
    else:
        candidates.extend([
            "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ])
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=12)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


@pytest.mark.timeout(700)
def test_browser_end_to_end_both_modes_upload_wait_audio_ab_tab_download_rescore(tmp_path, workspace_root, monkeypatch):
    from playwright.sync_api import sync_playwright

    sample = workspace_root / "samples" / "demo_band.wav"
    assert sample.is_file()
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    data_dir = tmp_path / "e2e-data"
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir()
    browser_tmp = tmp_path / "browser-temp"
    browser_tmp.mkdir()
    monkeypatch.setenv("TEMP", str(browser_tmp))
    monkeypatch.setenv("TMP", str(browser_tmp))
    env = os.environ.copy()
    env["M2B_DATA_DIR"] = str(data_dir)
    env["PYTHONUTF8"] = "1"
    env["TEMP"] = str(browser_tmp)
    env["TMP"] = str(browser_tmp)
    api_log = (logs_dir / "api.log").open("w", encoding="utf-8")
    worker_log = (logs_dir / "worker.log").open("w", encoding="utf-8")
    api = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "music2bass.api:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(workspace_root), env=env, stdout=api_log, stderr=subprocess.STDOUT,
    )
    worker = subprocess.Popen(
        [sys.executable, "-m", "music2bass.worker", "--poll", "0.25"],
        cwd=str(workspace_root), env=env, stdout=worker_log, stderr=subprocess.STDOUT,
    )
    report: dict = {
        "base_url": base_url,
        "sample": "samples/demo_band.wav",
        "data_dir": str(data_dir),
        "browser_executable": _browser_executable(),
        "external_requests": [],
        "console_errors": [],
        "page_errors": [],
    }
    timings: dict[str, float] = {}
    started_all = time.perf_counter()
    try:
        _wait_http(f"{base_url}/health")
        with sync_playwright() as playwright:
            executable = _browser_executable()
            browser = playwright.chromium.launch(
                headless=True,
                executable_path=executable,
                args=["--autoplay-policy=no-user-gesture-required"],
                env=env,
            )
            context = browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
            page = context.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            external_requests: list[str] = []

            def on_console(message):
                if message.type == "error":
                    console_errors.append(message.text[:500])

            def on_request(request):
                url = request.url
                if url.startswith("http://") or url.startswith("https://"):
                    if not url.startswith(base_url):
                        external_requests.append(url)

            page.on("console", on_console)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)[:500]))
            page.on("request", on_request)

            # ---------- initial HTML / native form controls / health ----------
            page.goto(base_url + "/", wait_until="domcontentloaded")
            page.wait_for_function("document.getElementById('health-text').textContent.includes('本机引擎就绪')", timeout=30000)
            assert page.locator("#upload-form").is_visible()
            assert page.locator('input[name="mode"][value="stems"]').is_checked()
            assert page.locator('input[name="mode"][value="bass_remix"]').count() == 1
            assert "分离音轨" in page.locator('.mode-option[data-mode="stems"]').inner_text()
            assert "改写为 Bass Version" in page.locator('.mode-option[data-mode="bass_remix"]').inner_text()
            assert "自动编配初稿，可试听后下载" in page.locator('.mode-option[data-mode="bass_remix"]').inner_text()
            # No framework runtime is loaded: only local hand-written JS and the vendored alphaTab bundle.
            scripts = page.evaluate("Array.from(document.scripts).map(s => s.getAttribute('src'))")
            assert scripts == ["/static/vendor/alphatab/alphaTab.min.js", "/static/app.js"], scripts
            assert page.evaluate("typeof window.React === 'undefined' && typeof window.Vue === 'undefined' && typeof window.angular === 'undefined'")
            page.screenshot(path=str(workspace_root / "test-results" / "e2e_00_upload.png"))

            # ================= MODE A through real browser upload + real worker =================
            t0 = time.perf_counter()
            page.locator("#file-input").set_input_files(str(sample))
            assert page.locator("#selected-file").is_visible()
            assert "demo_band.wav" in page.locator("#selected-file-name").inner_text()
            page.locator("#submit-btn").click()
            page.wait_for_function("new URL(window.location.href).searchParams.has('job')", timeout=30000)
            page.wait_for_function("!document.getElementById('job-section').hidden", timeout=20000)
            page.wait_for_function("!document.getElementById('result-section').hidden", timeout=180000)
            page.wait_for_selector("#audio-container audio", timeout=30000)
            timings["mode_a_upload_to_rendered_sec"] = round(time.perf_counter() - t0, 2)
            job_a_id = page.evaluate("new URL(window.location.href).searchParams.get('job')")
            assert "MODE A" in page.locator("#result-mode-badge").inner_text()
            assert "分离音轨" in page.locator("#result-mode-badge").inner_text()
            assert "E1 A1 D2 G2" in page.locator("#result-stats").inner_text()
            assert "自动编配" not in page.locator("#result-notice").inner_text()
            audio_a_count = page.locator("#audio-container audio").count()
            assert audio_a_count == 7, audio_a_count  # original + vocals/drums/bass/guitar/piano/other
            for audio in page.locator("#audio-container audio").all():
                assert audio.get_attribute("controls") is not None
                assert audio.get_attribute("src").startswith(f"/api/jobs/{job_a_id}/artifacts/")
            assert page.locator("#audio-container audio").first.get_attribute("preload") == "metadata"
            # Native player really loads and plays the separated preview; seek tests Range in a real browser.
            page.wait_for_function("document.querySelector('#audio-container audio').readyState >= 1", timeout=30000)
            play_result = page.evaluate(
                """async () => {
                    const a = document.querySelector('#audio-container audio');
                    a.currentTime = 1.0;
                    await a.play();
                    await new Promise(r => setTimeout(r, 550));
                    const value = {currentTime: a.currentTime, paused: a.paused, duration: a.duration, readyState: a.readyState};
                    a.pause();
                    return value;
                }"""
            )
            assert play_result["paused"] is False and play_result["duration"] > 19.0 and play_result["readyState"] >= 2
            # Scroll the actual tab into the viewport to prove alphaTab produced visible SVG notation.
            page.locator(".score-card").scroll_into_view_if_needed()
            page.wait_for_function("document.getElementById('score-render-status').textContent.includes('四线谱已渲染')", timeout=30000)
            page.wait_for_function("document.querySelectorAll('#score-viewer svg').length > 0", timeout=15000)
            svg_a = page.locator("#score-viewer svg").count()
            assert svg_a >= 2, svg_a
            assert page.locator("#score-error").is_hidden()
            assert "四线谱已渲染" in page.locator("#score-render-status").inner_text()
            # ----- tab performance preview (alphaTab built-in synthesizer + vendored local SoundFont) -----
            page.wait_for_function(
                "!document.getElementById('tab-play-btn').disabled && document.getElementById('tab-player-status').textContent.includes('本地音色已就绪')",
                timeout=30000,
            )
            assert page.locator("#tab-play-label").inner_text() == "播放谱面"
            assert page.locator("#tab-stop-btn").is_enabled() and page.locator("#tab-speed").is_enabled() and page.locator("#tab-loop").is_enabled()
            tab_idle_a = page.evaluate(
                """() => ({tag:document.getElementById('tab-current-note-tag').textContent, note:document.getElementById('tab-current-note').textContent,
                    detail:document.getElementById('tab-current-note-detail').textContent, aria:document.getElementById('tab-progress-bar').getAttribute('aria-valuenow'),
                    fill:document.getElementById('tab-progress-fill').style.width, markers:document.querySelectorAll('#tab-progress-markers .tab-progress-marker').length})"""
            )
            assert tab_idle_a["tag"] == "待播放" and tab_idle_a["note"] == "准备就绪" and "小节" in tab_idle_a["detail"], tab_idle_a
            assert tab_idle_a["aria"] == "0" and tab_idle_a["fill"] == "0%" and tab_idle_a["markers"] >= 1, tab_idle_a
            page.locator("#tab-play-btn").click()
            page.wait_for_function(
                "document.getElementById('tab-play-btn').classList.contains('is-playing') && document.getElementById('tab-player-status').textContent.includes('正在演奏')",
                timeout=10000,
            )
            page.wait_for_timeout(1700)
            tab_playing_a = page.evaluate(
                """() => ({progress:Number(document.getElementById('tab-progress').value), current:document.getElementById('tab-current-time').textContent,
                    total:document.getElementById('tab-total-time').textContent, label:document.getElementById('tab-play-label').textContent,
                    pressed:document.getElementById('tab-play-btn').getAttribute('aria-pressed'), status:document.getElementById('tab-player-status').textContent,
                    playerClass:document.getElementById('tab-play-btn').className,
                    barAria:document.getElementById('tab-progress-bar').getAttribute('aria-valuenow'), fillWidth:document.getElementById('tab-progress-fill').style.width,
                    thumbLeft:document.getElementById('tab-progress-thumb').style.left, barMarkers:document.querySelectorAll('#tab-progress-markers .tab-progress-marker').length,
                    noteTag:document.getElementById('tab-current-note-tag').textContent, note:document.getElementById('tab-current-note').textContent,
                    noteDetail:document.getElementById('tab-current-note-detail').textContent})"""
            )
            assert tab_playing_a["progress"] > 0 and tab_playing_a["current"] != "0:00", tab_playing_a
            assert tab_playing_a["label"] == "暂停演奏" and tab_playing_a["pressed"] == "true"
            assert "is-playing" in tab_playing_a["playerClass"] and "正在演奏" in tab_playing_a["status"]
            assert 0 < float(tab_playing_a["barAria"]) <= 100 and float(tab_playing_a["fillWidth"].rstrip("%")) > 0, tab_playing_a
            assert tab_playing_a["thumbLeft"] == tab_playing_a["fillWidth"] and tab_playing_a["barMarkers"] >= 1
            assert tab_playing_a["noteTag"] in ("正在演奏", "延音", "休止"), tab_playing_a
            assert "小节" in tab_playing_a["noteDetail"] and "拍" in tab_playing_a["noteDetail"], tab_playing_a
            page.locator("#tab-speed").select_option("1.5")
            page.wait_for_timeout(350)
            assert "1.5×" in page.locator("#tab-player-status").inner_text()
            page.locator("#tab-play-btn").click()
            page.wait_for_function("!document.getElementById('tab-play-btn').classList.contains('is-playing')", timeout=8000)
            tab_paused_a = page.evaluate(
                """() => ({progress:Number(document.getElementById('tab-progress').value), current:document.getElementById('tab-current-time').textContent,
                    label:document.getElementById('tab-play-label').textContent, pressed:document.getElementById('tab-play-btn').getAttribute('aria-pressed'),
                    status:document.getElementById('tab-player-status').textContent})"""
            )
            assert tab_paused_a["label"] == "播放谱面" and tab_paused_a["pressed"] == "false" and "已暂停" in tab_paused_a["status"]
            assert tab_paused_a["progress"] > 0
            # Seek with the overlaid native range input to the middle of the first score note while paused.
            # The custom progress bar and the "currently playing note" readout must identify that exact note.
            score_a = requests.get(f"{base_url}/api/jobs/{job_a_id}/artifacts/score_json", timeout=20).json()
            first_note_a, first_bar_a = next(
                (event, bar) for bar in score_a["bars"] for event in bar["events"]
                if event["kind"] == "note" and not event.get("tie_from_prev")
            )
            note_a_value = round((first_note_a["start_tick"] + first_note_a["duration_ticks"] * 0.5) / score_a["total_ticks"] * 1000)
            page.evaluate(
                """(value) => { const p=document.getElementById('tab-progress'); p.value=String(value); p.dispatchEvent(new Event('input',{bubbles:true})); }""",
                note_a_value,
            )
            page.wait_for_timeout(300)
            tab_seek_a = page.evaluate(
                """() => ({current:document.getElementById('tab-current-time').textContent, status:document.getElementById('tab-player-status').textContent,
                    aria:document.getElementById('tab-progress-bar').getAttribute('aria-valuenow'), fillWidth:document.getElementById('tab-progress-fill').style.width,
                    noteTag:document.getElementById('tab-current-note-tag').textContent, note:document.getElementById('tab-current-note').textContent,
                    noteDetail:document.getElementById('tab-current-note-detail').textContent})"""
            )
            expected_note_a = _midi_note_name(first_note_a["midi"])
            assert tab_seek_a["noteTag"] == "已暂停" and tab_seek_a["note"] == expected_note_a, (tab_seek_a, expected_note_a)
            assert f"第 {first_bar_a['number']} 小节" in tab_seek_a["noteDetail"], tab_seek_a
            assert f"第 {first_note_a['start_beat'] + 1:g} 拍" in tab_seek_a["noteDetail"], tab_seek_a
            assert f"{first_note_a['string_name']} 弦" in tab_seek_a["noteDetail"] and f"{first_note_a['fret']} 品" in tab_seek_a["noteDetail"], tab_seek_a
            assert abs(float(tab_seek_a["aria"]) - note_a_value / 10) <= 1.0 and tab_seek_a["fillWidth"] == f"{tab_seek_a['aria']}%", tab_seek_a
            page.locator(".score-card").screenshot(path=str(workspace_root / "test-results" / "e2e_01_mode_a_score.png"))
            page.locator("#tab-stop-btn").click()
            page.wait_for_timeout(220)
            tab_stopped_a = page.evaluate(
                """() => ({current:document.getElementById('tab-current-time').textContent, progress:Number(document.getElementById('tab-progress').value),
                    label:document.getElementById('tab-play-label').textContent, status:document.getElementById('tab-player-status').textContent,
                    aria:document.getElementById('tab-progress-bar').getAttribute('aria-valuenow'), fillWidth:document.getElementById('tab-progress-fill').style.width,
                    noteTag:document.getElementById('tab-current-note-tag').textContent, note:document.getElementById('tab-current-note').textContent})"""
            )
            assert tab_stopped_a["current"] == "0:00" and tab_stopped_a["progress"] == 0 and tab_stopped_a["label"] == "播放谱面"
            assert "停止" in tab_stopped_a["status"]
            assert tab_stopped_a["aria"] == "0" and tab_stopped_a["fillWidth"] == "0%" and tab_stopped_a["noteTag"] == "待播放" and tab_stopped_a["note"] == "准备就绪"
            stems_text = page.locator("#download-groups").inner_text()
            for label in ("demo_band_stems.zip", "demo_band_bass.gp", "demo_band_vocals.wav", "demo_band_drums.wav", "demo_band_bass.wav", "demo_band_guitar.wav", "demo_band_piano.wav", "demo_band_other.wav"):
                assert label in page.locator("#download-groups").inner_html() or label in stems_text, label

            # Real downloads via <a download> (headless Chromium). Decode the bytes to prove they are not placeholders.
            downloaded = {}
            for filename, expected_prefix in (("demo_band_stems.zip", b"PK"), ("demo_band_bass.gp", b"PK")):
                with page.expect_download(timeout=30000) as download_info:
                    page.locator(f'a.format-chip[download="{filename}"]').click()
                download = download_info.value
                assert download.suggested_filename == filename
                target = downloads_dir / f"a_{filename}"
                download.save_as(str(target))
                data = target.read_bytes()
                assert data.startswith(expected_prefix) and len(data) > 500
                downloaded[filename] = len(data)
            with zipfile.ZipFile(downloads_dir / "a_demo_band_stems.zip") as archive:
                assert sorted(archive.namelist()) == sorted(f"stems/{name}.wav" for name in ("vocals", "drums", "bass", "guitar", "piano", "other"))
            with zipfile.ZipFile(downloads_dir / "a_demo_band_bass.gp") as archive:
                assert "Content/score.gpif" in archive.namelist()
                xml = ET.fromstring(archive.read("Content/score.gpif"))
                assert xml.tag == "GPIF" and xml.findtext("GPVersion").startswith("8.")
                assert xml.findtext(".//Property[@name='Tuning']/Pitches") == "28 33 38 43"
            page.locator("#result-section").scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            page.screenshot(path=str(workspace_root / "test-results" / "e2e_02_mode_a_result.png"))
            job_a = requests.get(f"{base_url}/api/jobs/{job_a_id}", timeout=15).json()
            result_a = requests.get(f"{base_url}/api/jobs/{job_a_id}/result", timeout=15).json()
            report["mode_a"] = {
                "job_id": job_a_id,
                "timings_sec": timings["mode_a_upload_to_rendered_sec"],
                "stage_history": [h["stage"] for h in job_a["stage_history"]],
                "note_count": result_a["note_count"],
                "audio_elements": audio_a_count,
                "native_play": play_result,
                "score_svg_elements": svg_a,
                "tab_playback": {
                    "idle": tab_idle_a,
                    "playing": tab_playing_a,
                    "paused": tab_paused_a,
                    "seeked": tab_seek_a,
                    "stopped": tab_stopped_a,
                    "ui": "alphaTab built-in synthesizer, local sonivox.sf2, custom progress bar + native range seek, real-time current-note readout",
                },
                "downloads": downloaded,
                "warnings": [w["code"] for w in result_a["warnings"]],
            }

            # ================= MODE B through real browser mode selection + upload =================
            page.evaluate("window.scrollTo(0, 0)")
            page.locator('.mode-option[data-mode="bass_remix"]').click()
            assert page.locator('input[name="mode"][value="bass_remix"]').is_checked()
            assert "Bass Version" in page.locator("#submit-label").inner_text()
            assert "is-selected" in page.locator('.mode-option[data-mode="bass_remix"]').get_attribute("class")
            t0 = time.perf_counter()
            page.locator("#file-input").set_input_files(str(sample))
            page.locator("#submit-btn").click()
            page.wait_for_function(
                f"new URL(window.location.href).searchParams.get('job') && new URL(window.location.href).searchParams.get('job') !== '{job_a_id}'",
                timeout=30000,
            )
            job_b_id = page.evaluate("new URL(window.location.href).searchParams.get('job')")
            assert "模式 B" in page.locator("#job-mode-kicker").inner_text() or "任务" in page.locator("#job-mode-kicker").inner_text()
            page.wait_for_function(
                "() => !document.getElementById('result-section').hidden && document.getElementById('result-mode-badge').textContent.includes('MODE B')",
                timeout=180000,
            )
            page.wait_for_function("document.querySelectorAll('#audio-container audio').length >= 4", timeout=30000)
            timings["mode_b_upload_to_rendered_sec"] = round(time.perf_counter() - t0, 2)
            assert "MODE B" in page.locator("#result-mode-badge").inner_text()
            assert "Bass Version" in page.locator("#result-mode-badge").inner_text()
            notice = page.locator("#result-notice").inner_text()
            assert "自动编配初稿，可试听后下载" in notice
            assert "不是原曲贝斯转录" in notice
            stats_text = page.locator("#result-stats").inner_text()
            assert "C major" in stats_text and "E1 A1 D2 G2" in stats_text and "100" in stats_text
            audio_b_count = page.locator("#audio-container audio").count()
            assert audio_b_count == 4, audio_b_count  # A/B original+bass version, generated_bass, accompaniment
            for audio in page.locator("#audio-container audio").all():
                assert audio.get_attribute("controls") is not None
                assert audio.get_attribute("src").startswith(f"/api/jobs/{job_b_id}/artifacts/")
            page.locator(".ab-card").scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            page.wait_for_function(
                "() => { const a=document.getElementById('ab-audio-a'), b=document.getElementById('ab-audio-b'); return a && b && a.readyState >= 1 && b.readyState >= 1; }",
                timeout=30000,
            )
            # Clear A/B native controls: A is original, B is Bass Version; C and D are separate entries.
            ab_src_a = page.locator("#ab-audio-a").get_attribute("src")
            ab_src_b = page.locator("#ab-audio-b").get_attribute("src")
            assert ab_src_a != ab_src_b and ab_src_a.endswith("/artifacts/original") and ab_src_b.endswith("/artifacts/bass_version")
            assert page.locator(".ab-button[data-ab='a']").get_attribute("aria-pressed") == "true"
            assert page.locator("[data-ab-panel='a']").is_visible() and page.locator("[data-ab-panel='b']").is_hidden()

            # A -> B while PLAYING: position and play state must carry over.
            before_play = page.evaluate(
                """async () => {
                    const a = document.getElementById('ab-audio-a');
                    a.pause(); a.currentTime = 3.0;
                    await a.play();
                    await new Promise(r => setTimeout(r, 420));
                    return {time: a.currentTime, paused: a.paused};
                }"""
            )
            assert before_play["paused"] is False and before_play["time"] >= 3.3
            page.locator(".ab-button[data-ab='b']").click()
            page.wait_for_timeout(320)
            after_play = page.evaluate(
                """() => { const a=document.getElementById('ab-audio-a'), b=document.getElementById('ab-audio-b');
                    return {aTime:a.currentTime, aPaused:a.paused, bTime:b.currentTime, bPaused:b.paused, bEnded:b.ended,
                            status:document.getElementById('ab-status-text').textContent,
                            pressedA:document.querySelector('.ab-button[data-ab=a]').getAttribute('aria-pressed'),
                            pressedB:document.querySelector('.ab-button[data-ab=b]').getAttribute('aria-pressed'),
                            panelA:document.querySelector('[data-ab-panel=a]').hidden, panelB:document.querySelector('[data-ab-panel=b]').hidden}; }"""
            )
            assert after_play["aPaused"] is True and after_play["bPaused"] is False and after_play["bEnded"] is False
            assert after_play["bTime"] >= before_play["time"] - 0.06
            assert after_play["bTime"] - before_play["time"] < 0.7
            assert after_play["pressedA"] == "false" and after_play["pressedB"] == "true"
            assert after_play["panelA"] is True and after_play["panelB"] is False
            assert "切换" in after_play["status"] and "继续播放" in after_play["status"]
            # B -> A while paused: position carries back and it stays paused.
            page.evaluate(
                """() => { const b=document.getElementById('ab-audio-b'); b.pause(); b.currentTime = 6.25; }"""
            )
            page.wait_for_timeout(120)
            page.locator(".ab-button[data-ab='a']").click()
            page.wait_for_timeout(220)
            after_pause = page.evaluate(
                """() => { const a=document.getElementById('ab-audio-a'), b=document.getElementById('ab-audio-b');
                    return {aTime:a.currentTime, aPaused:a.paused, bTime:b.currentTime, bPaused:b.paused,
                            status:document.getElementById('ab-status-text').textContent}; }"""
            )
            assert after_pause["aPaused"] is True and after_pause["bPaused"] is True
            assert abs(after_pause["aTime"] - 6.25) < 0.15, after_pause
            assert "暂停于" in after_pause["status"]
            page.locator(".ab-card").screenshot(path=str(workspace_root / "test-results" / "e2e_03_mode_b_ab.png"))

            # Real alphaTab rendering for the generated-bassline GP (mode B).
            page.locator(".score-card").scroll_into_view_if_needed()
            page.wait_for_function("document.getElementById('score-render-status').textContent.includes('四线谱已渲染')", timeout=30000)
            page.wait_for_function("document.querySelectorAll('#score-viewer svg').length > 0", timeout=20000)
            svg_b = page.locator("#score-viewer svg").count()
            assert svg_b >= 2 and page.locator("#score-error").is_hidden()
            assert "四线谱已渲染" in page.locator("#score-render-status").inner_text()
            page.wait_for_function(
                "!document.getElementById('tab-play-btn').disabled && document.getElementById('tab-player-status').textContent.includes('本地音色已就绪')",
                timeout=30000,
            )
            page.locator("#tab-play-btn").click()
            page.wait_for_function("document.getElementById('tab-play-btn').classList.contains('is-playing')", timeout=10000)
            page.wait_for_timeout(1500)
            tab_playing_b = page.evaluate(
                """() => ({progress:Number(document.getElementById('tab-progress').value), current:document.getElementById('tab-current-time').textContent,
                    total:document.getElementById('tab-total-time').textContent, label:document.getElementById('tab-play-label').textContent,
                    pressed:document.getElementById('tab-play-btn').getAttribute('aria-pressed'), status:document.getElementById('tab-player-status').textContent,
                    hasCursor:!!document.querySelector('#score-viewer .at-cursor-bar, #score-viewer .at-cursor-beat, #score-viewer .at-cursors'),
                    barAria:document.getElementById('tab-progress-bar').getAttribute('aria-valuenow'), fillWidth:document.getElementById('tab-progress-fill').style.width,
                    thumbLeft:document.getElementById('tab-progress-thumb').style.left, barMarkers:document.querySelectorAll('#tab-progress-markers .tab-progress-marker').length,
                    noteTag:document.getElementById('tab-current-note-tag').textContent, note:document.getElementById('tab-current-note').textContent,
                    noteDetail:document.getElementById('tab-current-note-detail').textContent})"""
            )
            assert tab_playing_b["progress"] > 0 and tab_playing_b["current"] != "0:00", tab_playing_b
            assert tab_playing_b["label"] == "暂停演奏" and tab_playing_b["pressed"] == "true" and "正在演奏" in tab_playing_b["status"]
            assert 0 < float(tab_playing_b["barAria"]) <= 100 and float(tab_playing_b["fillWidth"].rstrip("%")) > 0, tab_playing_b
            assert tab_playing_b["thumbLeft"] == tab_playing_b["fillWidth"] and tab_playing_b["barMarkers"] >= 1
            assert tab_playing_b["noteTag"] in ("正在演奏", "延音", "休止"), tab_playing_b
            assert "小节" in tab_playing_b["noteDetail"] and "拍" in tab_playing_b["noteDetail"], tab_playing_b
            page.locator(".score-card").screenshot(path=str(workspace_root / "test-results" / "e2e_04_mode_b_score.png"))
            page.locator("#tab-play-btn").click()
            page.wait_for_function("!document.getElementById('tab-play-btn').classList.contains('is-playing')", timeout=8000)
            tab_paused_b = page.evaluate(
                """() => ({current:document.getElementById('tab-current-time').textContent, label:document.getElementById('tab-play-label').textContent,
                    pressed:document.getElementById('tab-play-btn').getAttribute('aria-pressed'), status:document.getElementById('tab-player-status').textContent})"""
            )
            assert tab_paused_b["label"] == "播放谱面" and tab_paused_b["pressed"] == "false" and "已暂停" in tab_paused_b["status"]
            score_b = requests.get(f"{base_url}/api/jobs/{job_b_id}/artifacts/score_json", timeout=20).json()
            first_note_b, first_bar_b = next(
                (event, bar) for bar in score_b["bars"] for event in bar["events"]
                if event["kind"] == "note" and not event.get("tie_from_prev")
            )
            note_b_value = round((first_note_b["start_tick"] + first_note_b["duration_ticks"] * 0.5) / score_b["total_ticks"] * 1000)
            page.evaluate(
                """(value) => { const p=document.getElementById('tab-progress'); p.value=String(value); p.dispatchEvent(new Event('input',{bubbles:true})); }""",
                note_b_value,
            )
            page.wait_for_timeout(300)
            tab_seek_b = page.evaluate(
                """() => ({current:document.getElementById('tab-current-time').textContent, aria:document.getElementById('tab-progress-bar').getAttribute('aria-valuenow'),
                    fillWidth:document.getElementById('tab-progress-fill').style.width, noteTag:document.getElementById('tab-current-note-tag').textContent,
                    note:document.getElementById('tab-current-note').textContent, noteDetail:document.getElementById('tab-current-note-detail').textContent})"""
            )
            expected_note_b = _midi_note_name(first_note_b["midi"])
            assert tab_seek_b["noteTag"] == "已暂停" and tab_seek_b["note"] == expected_note_b, (tab_seek_b, expected_note_b)
            assert f"第 {first_bar_b['number']} 小节" in tab_seek_b["noteDetail"], tab_seek_b
            assert f"第 {first_note_b['start_beat'] + 1:g} 拍" in tab_seek_b["noteDetail"], tab_seek_b
            assert f"{first_note_b['string_name']} 弦" in tab_seek_b["noteDetail"] and f"{first_note_b['fret']} 品" in tab_seek_b["noteDetail"], tab_seek_b
            assert f"{first_note_b['chord_symbol']} 和弦" in tab_seek_b["noteDetail"], tab_seek_b
            assert abs(float(tab_seek_b["aria"]) - note_b_value / 10) <= 1.0 and tab_seek_b["fillWidth"] == f"{tab_seek_b['aria']}%", tab_seek_b

            # Mode B downloads: all required entries + direct PCM checks of downloaded WAV bytes.
            downloaded_b = {}
            mode_b_downloads = ("demo_band_bass_version.wav", "demo_band_bass.wav", "demo_band_accompaniment.wav")
            download_groups_text = page.locator("#download-groups").inner_text()
            for filename in mode_b_downloads:
                assert filename in download_groups_text, filename
                with page.expect_download(timeout=30000) as download_info:
                    page.locator(f'a.format-chip[download="{filename}"]').click()
                download = download_info.value
                assert download.suggested_filename == filename
                target = downloads_dir / f"b_{filename}"
                download.save_as(str(target))
                info = sf.info(str(target))
                audio, sr = sf.read(str(target), dtype="float32", always_2d=True)
                assert info.subtype == "PCM_16" and info.samplerate == 44100 and info.channels == 2
                assert info.frames > 44100 * 19 and float(abs(audio).max()) < 0.999
                downloaded_b[filename] = {"bytes": target.stat().st_size, "frames": info.frames, "peak": round(float(abs(audio).max()), 6)}

            # ---------- Browser rescore: change BPM/time signature/max fret, GP updates, audio DOM stays untouched ----------
            page.locator(".rescore-card").scroll_into_view_if_needed()
            page.evaluate(
                """() => { const a=document.getElementById('ab-audio-a'), b=document.getElementById('ab-audio-b');
                    a.pause(); b.pause(); a.currentTime = 4.0; b.currentTime = 4.0;
                    a.dataset.e2eMarker = 'untouched'; b.dataset.e2eMarker = 'untouched'; }"""
            )
            page.locator("#rescore-bpm").fill("120")
            page.locator("#rescore-ts").select_option("3/4")
            page.locator("#rescore-fret").fill("24")
            page.locator("#rescore-btn").click()
            page.wait_for_function(
                "() => !document.getElementById('rescore-btn').disabled && document.getElementById('result-revision-note').textContent.includes('r2')",
                timeout=30000,
            )
            page.wait_for_function("document.getElementById('score-render-status').textContent.includes('四线谱已渲染')", timeout=30000)
            page.wait_for_function("document.querySelectorAll('#score-viewer svg').length > 0", timeout=15000)
            page.wait_for_function(
                "!document.getElementById('tab-play-btn').disabled && document.getElementById('tab-player-status').textContent.includes('本地音色已就绪')",
                timeout=30000,
            )
            rescore_stats = page.locator("#result-stats").inner_text()
            assert "120" in rescore_stats and "3/4" in rescore_stats
            assert "r2" in page.locator("#result-revision-note").inner_text()
            assert page.locator("#rescore-error").is_hidden()
            audio_untouched = page.evaluate(
                """() => { const a=document.getElementById('ab-audio-a'), b=document.getElementById('ab-audio-b');
                    return {aMarker:a.dataset.e2eMarker, bMarker:b.dataset.e2eMarker, aTime:a.currentTime, bTime:b.currentTime, aPaused:a.paused, bPaused:b.paused, count:document.querySelectorAll('#audio-container audio').length}; }"""
            )
            assert audio_untouched["aMarker"] == "untouched" and audio_untouched["bMarker"] == "untouched"
            assert abs(audio_untouched["aTime"] - 4.0) < 0.1 and abs(audio_untouched["bTime"] - 4.0) < 0.1
            assert audio_untouched["aPaused"] is True and audio_untouched["bPaused"] is True and audio_untouched["count"] == 4
            with page.expect_download(timeout=30000) as download_info:
                page.locator('a.format-chip[download="demo_band_bass.gp"]').click()
            download = download_info.value
            gp_rescored = downloads_dir / "b_rescored_demo_band_bass.gp"
            download.save_as(str(gp_rescored))
            assert download.suggested_filename == "demo_band_bass.gp"
            with zipfile.ZipFile(gp_rescored) as archive:
                assert archive.testzip() is None
                xml_text = archive.read("Content/score.gpif").decode("utf-8")
                xml = ET.fromstring(xml_text)
                assert xml.findtext("GPVersion").startswith("8.")
                assert "<Time>3/4</Time>" in xml_text
                assert "<Value>120 2</Value>" in xml_text
                assert xml.findtext(".//Property[@name='Tuning']/Pitches") == "28 33 38 43"
                assert len(xml.findall("./Tracks/Track")) == 1
            downloaded_b["demo_band_bass.gp_rescored"] = {"bytes": gp_rescored.stat().st_size, "tempo": 120, "time_signature": "3/4"}

            result_b_final = requests.get(f"{base_url}/api/jobs/{job_b_id}/result", timeout=15).json()
            job_b_final = requests.get(f"{base_url}/api/jobs/{job_b_id}", timeout=15).json()
            assert result_b_final["score_revision"] == 2 and result_b_final["bpm"] == 120 and result_b_final["time_signature"] == "3/4"
            assert "仅重排谱面" in page.locator(".rescore-note").inner_text()
            assert "不改变已生成音频" in page.locator(".rescore-note").inner_text()
            page.locator("#result-section").scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            page.screenshot(path=str(workspace_root / "test-results" / "e2e_05_mode_b_result.png"))

            # ---------- Refresh URL query state in a brand-new page: task + result + AB + score restore ----------
            restored = context.new_page()
            restored_errors: list[str] = []
            restored.on("pageerror", lambda exc: restored_errors.append(str(exc)[:300]))
            restored.goto(f"{base_url}/?job={job_b_id}", wait_until="domcontentloaded")
            restored.wait_for_function("!document.getElementById('result-section').hidden", timeout=30000)
            restored.locator(".score-card").scroll_into_view_if_needed()
            restored.wait_for_function("document.getElementById('score-render-status').textContent.includes('四线谱已渲染') && document.querySelectorAll('#score-viewer svg').length > 0", timeout=30000)
            restored.wait_for_function("!document.getElementById('tab-play-btn').disabled", timeout=30000)
            restored_tab_ready = restored.locator("#tab-play-btn").is_enabled()
            assert restored_tab_ready is True
            assert "MODE B" in restored.locator("#result-mode-badge").inner_text()
            assert "r2" in restored.locator("#result-revision-note").inner_text()
            assert "120" in restored.locator("#result-stats").inner_text() and "3/4" in restored.locator("#result-stats").inner_text()
            assert restored.locator("#audio-container audio").count() == 4
            assert restored.locator(".ab-button[data-ab='b']").count() == 1
            assert not restored_errors
            restored.close()

            report["mode_b"] = {
                "job_id": job_b_id,
                "timings_sec": timings["mode_b_upload_to_rendered_sec"],
                "stage_history": [h["stage"] for h in job_b_final["stage_history"]],
                "note_count": result_b_final["note_count"],
                "audio_elements": audio_b_count,
                "score_svg_elements": svg_b,
                "score_status": page.locator("#score-render-status").inner_text(),
                "tab_playback": {
                    "playing": tab_playing_b,
                    "paused": tab_paused_b,
                    "seeked_to_note": tab_seek_b,
                    "rescored_score_player_ready": page.locator("#tab-play-btn").is_enabled(),
                    "restored_page_player_ready": restored_tab_ready,
                },
                "ab_play_switch": {"before": before_play, "after": after_play},
                "ab_pause_switch": after_pause,
                "downloads": downloaded_b,
                "rescore": {
                    "bpm": result_b_final["bpm"], "time_signature": result_b_final["time_signature"],
                    "score_revision": result_b_final["score_revision"], "note_count": result_b_final["note_count"],
                    "audio_dom_untouched": audio_untouched,
                    "rescored_gp_has_tempo_120_and_time_3_4": True,
                },
                "restored_after_new_page": True,
                "warnings": [w["code"] for w in result_b_final["warnings"]],
            }
            report["external_requests"] = external_requests
            report["console_errors"] = console_errors
            report["page_errors"] = page_errors
            assert external_requests == [], external_requests
            assert page_errors == [], page_errors
            assert console_errors == [], console_errors
            browser.close()
    finally:
        _terminate(api)
        _terminate(worker)
        api_log.close()
        worker_log.close()
        try:
            report["api_log_tail"] = (logs_dir / "api.log").read_text(encoding="utf-8", errors="replace")[-1500:]
            report["worker_log_tail"] = (logs_dir / "worker.log").read_text(encoding="utf-8", errors="replace")[-2500:]
        except Exception:
            pass
    report["total_wall_sec"] = round(time.perf_counter() - started_all, 2)
    report["frontend_framework_or_build"] = "none; backend-served frontend/index.html + styles.css + app.js + vendored alphaTab"
    out = workspace_root / "test-results" / "browser_e2e_report.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
