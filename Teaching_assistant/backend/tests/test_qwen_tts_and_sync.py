"""验证 Qwen3-TTS 自然人声适配器、语速同步板书与极简无装饰 UI。"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import httpx
import pytest

from app.core.config import Settings
from app.providers import get_providers
from app.providers.qwen_tts_provider import QwenTTSProvider, build_punctuation_timings
from app.services.teaching.actions import action, enrich

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"


def _make_streaming_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    """构造带 0xFFFFFFFF 流式长度占位的 WAV（复现 DashScope 实时合成输出）。"""
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        0xFFFFFFFF,
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        1,  # mono
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        0xFFFFFFFF,
    )
    return header + pcm_bytes


@pytest.mark.asyncio
async def test_qwen_tts_repairs_wav_header_preserves_punctuation_and_caches(
    tmp_path: Path,
) -> None:
    """Qwen3-TTS 应修复流式 WAV 头部、精确计算时长、保留标点并命中本地缓存。"""
    # 1.5 秒 24kHz 16-bit mono PCM = 72000 字节
    pcm_1_5s = b"\x00\x00" * (24000 * 3 // 2)
    fake_wav = _make_streaming_wav(pcm_1_5s, sample_rate=24000)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.method == "POST":
            return httpx.Response(
                200,
                json={"output": {"audio": {"url": "https://cdn.example.invalid/tts.wav"}}},
            )
        return httpx.Response(200, content=fake_wav, headers={"content-type": "audio/x-wav"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = QwenTTSProvider(
            api_key="test-key-only",
            voice="Ethan",
            model="qwen3-tts-flash",
            client=client,
        )
        out_dir = tmp_path / "tts"
        out_dir.mkdir(parents=True, exist_ok=True)
        text = "注意看这里：先把积分下限退到 t，再取极限。"
        speech = await provider.synthesize(text, out_dir / "first.wav")

        audio_path = speech["audio_path"]
        assert audio_path is not None and audio_path.is_file()
        assert audio_path.suffix == ".wav"
        assert speech["duration_ms"] == 1500

        # 修复后的 WAV 必须能被标准库 wave 正确读取真实帧数
        with wave.open(str(audio_path), "rb") as wf:
            assert wf.getframerate() == 24000
            assert wf.getnframes() == 36000

        # 词级时间轴必须完整保留所有标点符号，不丢冒号/逗号/句号
        reconstructed = "".join(item.text for item in speech["word_timings"])
        assert reconstructed == text.replace(" ", "")
        assert speech["word_timings"][-1].offset_ms + speech["word_timings"][-1].duration_ms == 1500
        assert len(calls) == 2

        # 第二次合成相同文本应直接命中缓存，不再发起网络请求
        cached = await provider.synthesize(text, out_dir / "second.wav")
        assert cached["audio_path"] == audio_path
        assert cached["duration_ms"] == 1500
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_actions_enrich_supports_qwen_tts_wav_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """actions.enrich 应按 TTSProvider.file_extension 生成 .wav URL。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        tts_provider="qwen_tts",
        tts_api_key="dummy-key-for-unit-test",
        tts_voice="Ethan",
    )
    providers = get_providers(settings)
    assert isinstance(providers.tts, QwenTTSProvider)
    assert providers.resolved_types["tts"] == "qwen_tts"

    # 替换底层 _synthesize_chunk 避免外网调用
    pcm_1s = b"\x00\x00" * 24000
    fake_wav = _make_streaming_wav(pcm_1s, sample_rate=24000)

    async def fake_chunk(_text: str) -> bytes:
        return fake_wav

    monkeypatch.setattr(providers.tts, "_synthesize_chunk", fake_chunk)
    try:
        items = [action("node-1", "speak", {"text": "这一步很关键，我们先写出定义。"})]
        await enrich(items, providers.tts, tmp_path / "storage")
        payload = items[0].root.payload
        assert payload.audio_url is not None
        assert payload.audio_url.endswith(".wav")
        assert payload.duration_ms == 1000
        assert "，" in "".join(t.text for t in payload.word_timings)
    finally:
        await providers.close()


def test_punctuation_timings_weight_periods_longer() -> None:
    """句号等强标点应获得比单字更长的停顿权重。"""
    timings = build_punctuation_timings("甲。乙", 3000)
    assert [t.text for t in timings] == ["甲", "。", "乙"]
    assert timings[1].duration_ms > timings[0].duration_ms


def test_minimal_wireframe_css_and_pause_button_present() -> None:
    """/preview 应包含明显无语音暂停按钮，并去掉渐变/阴影/毛玻璃等干扰材质。"""
    html = (STATIC_DIR / "static_classroom_preview.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "preview.css").read_text(encoding="utf-8")

    assert 'id="pause-btn"' in html
    assert 'id="subtitle-pause-btn"' in html
    assert "暂停讲课" in html

    for forbidden in ("radial-gradient", "linear-gradient", "backdrop-filter", "box-shadow"):
        assert forbidden not in css, f"preview.css 仍包含干扰性视觉材质: {forbidden}"


def test_speech_sync_and_pause_freeze_in_node() -> None:
    """验证板书笔迹严格随语音进度推进，且暂停时原位冻结而非提前补完。"""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("当前环境未安装 node")

    harness = r"""
    const fs = require("fs");
    const vm = require("vm");

    function makeEl(id = "") {
      const attrs = {};
      const listeners = {};
      return {
        id,
        children: [],
        style: { setProperty() {} },
        dataset: {},
        value: "",
        hidden: false,
        disabled: false,
        textContent: "",
        src: "",
        currentTime: 0,
        duration: 10,
        readyState: 4,
        pausedCalls: 0,
        playCalls: 0,
        classList: { toggle() {}, add() {}, remove() {} },
        setAttribute(k, v) { attrs[k] = String(v); },
        getAttribute(k) { return attrs[k] ?? null; },
        addEventListener(evt, fn) { (listeners[evt] ||= []).push(fn); },
        appendChild(c) { this.children.push(c); return c; },
        append(...ns) { this.children.push(...ns); },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        scrollIntoView() {},
        pause() { this.pausedCalls += 1; },
        play() { this.playCalls += 1; return Promise.resolve(); },
        getBoundingClientRect() { return { left: 0, top: 0, width: 640, height: 480 }; },
        getContext() {
          return {
            setTransform() {}, clearRect() {}, save() {}, restore() {},
            beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
            ellipse() {}, arc() {}, fill() {}, fillText() {},
            measureText(t) { return { width: (t || "").length * 10 }; },
          };
        },
      };
    }

    const els = new Map();
    const getEl = (id) => {
      if (!els.has(id)) els.set(id, makeEl(id));
      return els.get(id);
    };

    const rafCallbacks = [];
    const ctx = {
      window: null,
      console,
      CSS: { escape: (s) => s },
      location: { search: "" },
      URLSearchParams,
      setTimeout,
      clearTimeout,
      requestAnimationFrame: (fn) => { rafCallbacks.push(fn); return rafCallbacks.length; },
      cancelAnimationFrame: () => {},
      performance: { now: () => 0 },
      addEventListener() {},
      document: {
        title: "",
        getElementById: getEl,
        createElement: (tag) => makeEl(tag),
        querySelectorAll: () => [],
        addEventListener() {},
      },
      fetch: async (url) => {
        if (url === "/api/v1/lessons/l1") {
          return {
            ok: true,
            json: async () => ({ id: "l1", title: "测试课", status: "ready", slides: [] }),
          };
        }
        if (url === "/api/v1/lessons/l1/script") {
          return {
            ok: true,
            json: async () => [{
              id: "n0",
              node_index: 0,
              title: "极限定义",
              source_type: "teacher_original",
              slide_page_index: 1,
              actions_json: [
                {
                  action_id: "wb0",
                  node_id: "n0",
                  sequence: 0,
                  type: "whiteboard_draw",
                  source_type: "teacher_original",
                  payload: {
                    op: "append_latex",
                    group_id: "g0",
                    caption: "核心定义",
                    latex: "x^2",
                    strokes: [
                      {
                        stroke_id: "s1",
                        author: "ai_teacher",
                        tool: "text",
                        color: "#f4f6f0",
                        width: 2,
                        points: [],
                        box: { x: 0.06, y: 0.06, w: 0.8, h: 0.05 },
                        text: "核心定义",
                        duration_ms: 400,
                        group_id: "g0",
                        locked: true,
                      },
                      {
                        stroke_id: "s2",
                        author: "ai_teacher",
                        tool: "line",
                        color: "#f4f6f0",
                        width: 2,
                        points: [{ x: 0.1, y: 0.2 }, { x: 0.8, y: 0.2 }],
                        duration_ms: 400,
                        group_id: "g0",
                        locked: true,
                      },
                    ],
                  },
                },
                {
                  action_id: "sp0",
                  node_id: "n0",
                  sequence: 1,
                  type: "speak",
                  source_type: "teacher_original",
                  payload: {
                    text: "这是一段十秒钟的讲解。",
                    audio_url: "/api/v1/files/tts/demo.wav",
                    duration_ms: 10000,
                    word_timings: [],
                  },
                },
              ],
            }],
          };
        }
        if (url.endsWith("/sessions")) {
          return { ok: true, json: async () => ({ id: "sess1" }) };
        }
        if (url.endsWith("/next")) {
          return { ok: false, json: async () => ({}) };
        }
        return { ok: true, json: async () => ({}) };
      },
    };
    ctx.window = ctx;
    vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
    vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), ctx);

    (async () => {
      const app = ctx.__previewApp;
      await app.loadLesson("l1");
      const audio = getEl("tts-audio");

      // t = 0s 时，笔迹尚未提前画完
      const p0 = app.board.strokes.map((s) => s._progress);

      // 推进音频时钟到 3.0s / 10.0s，运行一帧同步
      audio.currentTime = 3.0;
      const tick = rafCallbacks[rafCallbacks.length - 1];
      if (tick) tick();
      const pMid = app.board.strokes.map((s) => s._progress);

      // 点击暂停：应暂停 audio 且原位冻结笔迹进度，不跳到 1
      app.togglePause();
      const pPaused = app.board.strokes.map((s) => s._progress);
      const pauseLabel = getEl("subtitle-pause-btn").textContent;
      const audioPausedCount = audio.pausedCalls;

      // 再次点击继续：从 3.0s 原位继续播放
      app.togglePause();
      const resumeLabel = getEl("subtitle-pause-btn").textContent;
      const resumedTime = audio.currentTime;

      // 音频播完触发 onended：全部笔迹收尾到 1
      audio.onended();
      const pEnd = app.board.strokes.map((s) => s._progress);

      console.log(JSON.stringify({
        p0, pMid, pPaused, pEnd, pauseLabel, resumeLabel, audioPausedCount, resumedTime
      }));
    })().catch((err) => {
      console.error(err);
      process.exit(1);
    });
    """
    run = subprocess.run(
        [
            node_bin,
            "-e",
            harness,
            str(STATIC_DIR / "preview_canvas.js"),
            str(STATIC_DIR / "preview_app.js"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    assert run.returncode == 0, run.stderr
    res = json.loads(run.stdout.strip())
    assert res["p0"] == [0, 0]
    assert 0 < res["pMid"][0] < 1 and res["pMid"][1] == 0
    assert res["pPaused"] == res["pMid"]
    assert res["pauseLabel"] == "继续讲课"
    assert res["resumeLabel"] == "暂停讲课"
    assert res["audioPausedCount"] >= 1
    assert abs(res["resumedTime"] - 3.0) < 0.01
    assert res["pEnd"] == [1, 1]
