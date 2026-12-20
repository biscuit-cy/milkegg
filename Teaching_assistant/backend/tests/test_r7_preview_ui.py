"""验证 /preview 交互课堂界面、静态资源挂载与前端脚本语法合规。"""

import json
import shutil
import subprocess
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"


class _TagCollector(HTMLParser):
    """收集页面元素 ID 与属性以便契约校验。"""

    def __init__(self) -> None:
        super().__init__()
        self.by_id: dict[str, dict[str, str | None]] = {}
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        self.tags.append((tag, attr_map))
        if elem_id := attr_map.get("id"):
            self.by_id[elem_id] = attr_map


@pytest.fixture
def preview_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """创建隔离配置的测试客户端。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    settings = Settings(_env_file=None, storage_dir=tmp_path / "storage")
    with TestClient(create_app(settings)) as client:
        yield client


def test_preview_and_assets_served(preview_client: TestClient) -> None:
    """/preview 与 /preview-assets/* 正常返回 200 及所需静态资源。"""
    resp = preview_client.get("/preview")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    html = resp.text
    assert "/preview-assets/preview.css" in html
    assert "/preview-assets/preview_canvas.js" in html
    assert "/preview-assets/preview_app.js" in html

    for asset in ("preview.css", "preview_canvas.js", "preview_app.js"):
        asset_resp = preview_client.get(f"/preview-assets/{asset}")
        assert asset_resp.status_code == 200
        assert len(asset_resp.text.strip()) > 100


def test_preview_dom_contracts_and_no_avatar(preview_client: TestClient) -> None:
    """校验 R1–R4 所需 DOM 控件存在且不包含虚拟老师头像元素。"""
    html = preview_client.get("/preview").text
    parser = _TagCollector()
    parser.feed(html)

    required_ids = {
        "classroom-stage",
        "view-mode-paged",
        "view-mode-scroll",
        "ppt-mode-btn",
        "ppt-paged-view",
        "ppt-scroll-view",
        "ppt-text-sheet",
        "board-viewport",
        "board-world",
        "board-canvas",
        "board-formula-layer",
        "lock-ai-toggle",
        "tool-pen",
        "tool-eraser",
        "tool-line",
        "tool-arrow",
        "tool-rect",
        "tool-circle",
        "tool-axes",
        "undo-draw-btn",
        "clear-draw-btn",
        "custom-color-input",
        "voice-toggle",
        "subtitle-text",
        "audio-ref-badge",
        "interrupt-input",
        "send-interrupt-btn",
        "voice-interrupt-btn",
        "resume-mainline-btn",
        "pause-btn",
        "stop-btn",
    }
    assert required_ids <= set(parser.by_id.keys())

    # 防误擦保护开关默认开启，语音播报默认开启
    assert parser.by_id["lock-ai-toggle"].get("aria-pressed") == "true"
    assert parser.by_id["voice-toggle"].get("aria-pressed") == "true"
    assert parser.by_id["tool-pen"].get("aria-pressed") == "true"
    assert "禁止擦除 AI 板书" in html

    # 学生默认颜色为 #f6b94c（与 AI 白/浅蓝区分）
    color_dots = [
        attrs for _tag, attrs in parser.tags if "color-dot" in (attrs.get("class") or "")
    ]
    default_dot = next(d for d in color_dots if d.get("data-color") == "#f6b94c")
    assert default_dot.get("aria-pressed") == "true"

    # 不存在虚拟老师头像/人像
    lowered = html.lower()
    assert "avatar" not in lowered
    assert "portrait" not in lowered or 'data-orientation="portrait"' in lowered


def test_preview_css_responsive_rules_and_security(preview_client: TestClient) -> None:
    """校验横竖版自适应 CSS 规则与静态代码安全/匿名边界。"""
    css = preview_client.get("/preview-assets/preview.css").text
    assert '.stage[data-orientation="portrait"]' in css
    assert '.stage[data-orientation="landscape"]' in css
    assert "minmax(320px, 0.78fr) minmax(0, 1.22fr)" in css
    assert "minmax(0, 1.08fr) minmax(0, 0.92fr)" in css
    assert "@media (max-width: 900px)" in css
    assert ".board-card" not in css
    assert "avatar" not in css.lower()

    for fname in (
        "static_classroom_preview.html",
        "preview.css",
        "preview_canvas.js",
        "preview_app.js",
    ):
        text = (STATIC_DIR / fname).read_text(encoding="utf-8")
        assert "eval(" not in text


def test_preview_js_syntax_with_node() -> None:
    """若环境存在 node，校验前端 JS 语法无误并验证画布保护与导出逻辑。"""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("当前环境未安装 node")

    for script in ("preview_canvas.js", "preview_app.js"):
        proc = subprocess.run(
            [node_bin, "--check", str(STATIC_DIR / script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        assert proc.returncode == 0, f"{script} 语法检查失败: {proc.stderr}"

    # 在无头 Node 环境中验证统一笔迹、防误擦保护、box 擦除与导出清洗
    harness = """
    const fs = require("fs");
    const vm = require("vm");
    const stubEl = () => ({
      style: { setProperty() {} },
      dataset: {},
      classList: { toggle() {}, add() {}, remove() {} },
      addEventListener() {},
      querySelector() { return null; },
      appendChild() {},
      getBoundingClientRect() { return { left: 0, top: 0, width: 640, height: 480 }; },
      getContext() {
        return {
          setTransform() {}, clearRect() {}, save() {}, restore() {},
          beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
          ellipse() {}, arc() {}, fill() {}, fillText() {},
          measureText(t) { return { width: (t || "").length * 10 }; },
        };
      },
      width: 640, height: 480, hidden: false, textContent: "",
    });
    const ctx = {
      window: null,
      addEventListener() {},
      CSS: { escape: (s) => s },
      document: { createElement: () => stubEl() },
      requestAnimationFrame: () => 1,
      cancelAnimationFrame: () => {},
      performance: { now: () => 0 },
    };
    ctx.window = ctx;
    vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
    const board = new ctx.InteractiveBoard({
      viewport: stubEl(),
      world: stubEl(),
      canvas: stubEl(),
      formulaLayer: stubEl(),
      headersLayer: stubEl(),
      emptyOverlay: stubEl(),
    });
    board.applyWhiteboardDraw("node_0", "节点1", {
      op: "append_latex",
      group_id: "g1",
      latex: "x^2",
      strokes: [
        {
          stroke_id: "ai_tex_1",
          author: "ai_teacher",
          tool: "latex",
          color: "#f4f6f0",
          width: 2.4,
          points: [],
          box: { x: 0.1, y: 0.1, w: 0.4, h: 0.2 },
          latex: "x^2",
          duration_ms: 400,
          group_id: "g1",
          locked: true,
        },
      ],
    }, { instant: true });
    // 学生绘制矩形并越界测试导出清洗
    board.strokes.push({
      stroke_id: "stu_rect_1",
      author: "student",
      tool: "rect",
      color: "#f6b94c",
      width: 2.6,
      points: [{ x: 1.5, y: -0.2 }],
      box: { x: 0.2, y: 0.5, w: 0.0, h: 0.2 },
      duration_ms: 250,
      group_id: "student_ink",
      locked: false,
      _sheetKey: "node_0",
      _sheetIndex: 0,
      _progress: 1,
    });
    // 开启保护时擦除 AI 区域与学生矩形区域：AI 笔迹必须保留，学生矩形应被擦除
    board.setProtectAiStrokes(true);
    const aiPx = board._toWorldPx(0, 0.2, 0.2);
    const stuPx = board._toWorldPx(0, 0.2, 0.55);
    board._eraseAt(aiPx.x, aiPx.y);
    board._eraseAt(stuPx.x, stuPx.y);
    const afterProtectedErase = board.strokes.map((s) => s.stroke_id);
    // 关闭保护后再次擦除 AI latex 框，应可擦除
    board.setProtectAiStrokes(false);
    board._eraseAt(aiPx.x, aiPx.y);
    const afterUnlockedErase = board.strokes.map((s) => s.stroke_id);
    // 重新添加学生笔迹验证导出清洗
    board.strokes.push({
      stroke_id: "stu_2",
      author: "student",
      tool: "pen",
      color: "#f6b94c",
      width: 2.6,
      points: Array.from({ length: 5000 }, (_, i) => ({ x: i / 4000, y: -0.1 })),
      box: { x: 0.1, y: 0.1, w: 0.0, h: 1.5 },
      _sheetKey: "node_0",
      _sheetIndex: 0,
    });
    const exported = board.exportStudentStrokes();
    console.log(JSON.stringify({
      afterProtectedErase,
      afterUnlockedErase,
      exportedCount: exported.length,
      ptsLen: exported[0].points.length,
      maxX: Math.max(...exported[0].points.map((p) => p.x)),
      minY: Math.min(...exported[0].points.map((p) => p.y)),
      boxW: exported[0].box.w,
      boxH: exported[0].box.h,
      hasInternal: "_sheetKey" in exported[0],
    }));
    """
    run = subprocess.run(
        [node_bin, "-e", harness, str(STATIC_DIR / "preview_canvas.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout.strip())
    assert result["afterProtectedErase"] == ["ai_tex_1"]
    assert result["afterUnlockedErase"] == []
    assert result["exportedCount"] == 1
    assert result["ptsLen"] <= 4096
    assert 0.0 <= result["maxX"] <= 1.0
    assert 0.0 <= result["minY"] <= 1.0
    assert 0.001 <= result["boxW"] <= 1.0
    assert 0.001 <= result["boxH"] <= 1.0
    assert result["hasInternal"] is False


def test_preview_app_session_and_voice_regressions() -> None:
    """验证节点跳转/恢复不破坏 sessionId，以及语音识别错误回退 WAV 不误提交草稿。"""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("当前环境未安装 node")

    harness = r"""
    const fs = require("fs");
    const vm = require("vm");

    function makeEl(id = "") {
      const attrs = {};
      const listeners = {};
      const children = [];
      return {
        id,
        children,
        style: { setProperty() {} },
        dataset: {},
        value: "",
        hidden: false,
        disabled: false,
        textContent: "",
        src: "",
        currentTime: 0,
        width: 640,
        height: 480,
        classList: { toggle() {}, add() {}, remove() {} },
        setAttribute(k, v) { attrs[k] = String(v); },
        getAttribute(k) { return attrs[k] ?? null; },
        addEventListener(evt, fn) {
          (listeners[evt] ||= []).push(fn);
        },
        click() {
          for (const fn of listeners.click || []) fn({ preventDefault() {} });
        },
        appendChild(child) { children.push(child); return child; },
        append(...nodes) { children.push(...nodes); },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        scrollIntoView() {},
        pause() {},
        play() { return Promise.resolve(); },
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

    const nodesData = [0, 1, 2, 3].map((i) => ({
      id: `node_${i}`,
      node_index: i,
      title: `第${i + 1}段`,
      source_type: "teacher_original",
      slide_page_index: 1,
      actions_json: [
        {
          action_id: `wb_${i}`,
          node_id: `node_${i}`,
          sequence: 0,
          type: "whiteboard_draw",
          source_type: "teacher_original",
          teacher_audio_ref: { start_ms: 0, end_ms: 1000 },
          payload: { op: "append_text", group_id: `g_${i}`, text: `板书${i}` },
        },
        {
          action_id: `spk_${i}`,
          node_id: `node_${i}`,
          sequence: 1,
          type: "speak",
          source_type: "teacher_original",
          teacher_audio_ref: { start_ms: 0, end_ms: 1000 },
          payload: { text: `讲解${i}`, audio_url: null, duration_ms: 1500, word_timings: [] },
        },
      ],
    }));

    const fetchCalls = [];
    let sessSeq = 0;
    let lastRec = null;

    class FakeSpeechRecognition {
      start() {
        lastRec = this;
      }
      stop() {}
    }

    class FakeAudioContext {
      constructor() { this.sampleRate = 48000; this.destination = {}; }
      createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
      createScriptProcessor() { return { connect() {}, disconnect() {}, onaudioprocess: null }; }
      close() { return Promise.resolve(); }
    }

    const ctx = {
      window: null,
      console,
      CSS: { escape: (s) => s },
      location: { search: "" },
      URLSearchParams,
      FormData: class { append() {} },
      Blob: class {},
      Float32Array,
      Int16Array,
      ArrayBuffer,
      DataView,
      setTimeout,
      clearTimeout,
      requestAnimationFrame: () => 1,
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
      navigator: {
        mediaDevices: {
          getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }),
        },
      },
      SpeechRecognition: FakeSpeechRecognition,
      AudioContext: FakeAudioContext,
      fetch: async (url, opts = {}) => {
        const method = opts.method || "GET";
        const body = opts.body ? JSON.parse(opts.body) : null;
        fetchCalls.push({ url, method, body });
        if (url === "/api/v1/lessons/lesson-1") {
          return {
            ok: true,
            json: async () => ({
              id: "lesson-1",
              title: "示例高数课",
              status: "ready",
              slides: [],
              audio_path: null,
            }),
          };
        }
        if (url === "/api/v1/lessons/lesson-1/script") {
          return { ok: true, json: async () => nodesData };
        }
        if (url === "/api/v1/lessons/lesson-1/sessions" && method === "POST") {
          sessSeq += 1;
          const sid = `sess_n${body.start_node_index}_${sessSeq}`;
          return { ok: true, json: async () => ({ id: sid }) };
        }
        const nextMatch = url.match(/^\/api\/v1\/sessions\/([^/]+)\/next$/);
        if (nextMatch && method === "POST") {
          const sid = nextMatch[1];
          const nMatch = sid.match(/^sess_n(\d+)_/);
          const idx = nMatch ? Number(nMatch[1]) : 0;
          return { ok: true, json: async () => ({ actions: nodesData[idx].actions_json }) };
        }
        if (url.endsWith("/resume") && method === "POST") {
          return {
            ok: true,
            json: async () => ({
              actions: [
                {
                  type: "branch_resume",
                  payload: {
                    from_node_index: 3,
                    from_action_index: 1,
                    transition_text: "OK，我们继续",
                  },
                },
              ],
            }),
          };
        }
        return { ok: true, json: async () => ({}) };
      },
    };
    ctx.window = ctx;
    vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
    vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), ctx);

    (async () => {
      const app = ctx.__previewApp;
      await app.loadLesson("lesson-1");
      const initialSess = app.state.sessionId;
      fetchCalls.length = 0;

      // 1) 通过 #node-rail 跳转到节点 3（第4个按钮）
      const rail = getEl("node-rail");
      rail.children[3].click();
      await new Promise((r) => setTimeout(r, 25));

      const afterJumpSess = app.state.sessionId;
      const afterJumpCalls = [...fetchCalls];
      fetchCalls.length = 0;

      // 2) 模拟处于支线答疑后调用 resumeMainline()
      app.state.inBranchQa = true;
      await app.resumeMainline();
      await new Promise((r) => setTimeout(r, 25));

      const afterResumeSess = app.state.sessionId;
      const afterResumeCalls = [...fetchCalls];
      fetchCalls.length = 0;

      // 3) 预置草稿文本后触发 SpeechRecognition onerror -> onend 竞态
      getEl("interrupt-input").value = "未发送的草稿";
      await app.toggleVoiceInterrupt();
      lastRec.onerror({ error: "network" });
      await new Promise((r) => setTimeout(r, 15));
      lastRec.onend();
      await new Promise((r) => setTimeout(r, 15));

      console.log(JSON.stringify({
        initialSess,
        afterJumpSess,
        afterJumpCalls,
        afterResumeSess,
        afterResumeCalls,
        isRecordingWav: app.state.isRecordingWav,
        interruptCalls: fetchCalls.filter((c) => c.url.endsWith("/interrupt")),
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
    result = json.loads(run.stdout.strip())

    # (a) 跳转到节点 3 时，sessionId 锚定在节点 3，不回退创建节点 0 会话也不对节点 0 调 /next
    assert result["afterJumpSess"].startswith("sess_n3_")
    assert result["afterJumpSess"] != result["initialSess"]
    assert all(
        c["body"] != {"mode": "continuous", "start_node_index": 0}
        for c in result["afterJumpCalls"]
        if c["url"].endswith("/sessions")
    )
    assert [c["url"] for c in result["afterJumpCalls"]] == [
        "/api/v1/lessons/lesson-1/sessions",
        f"/api/v1/sessions/{result['afterJumpSess']}/next",
    ]

    # (b) resumeMainline() 保留当前 sessionId，只调用 /resume，不对历史节点调 /next
    assert result["afterResumeSess"] == result["afterJumpSess"]
    assert [c["url"] for c in result["afterResumeCalls"]] == [
        f"/api/v1/sessions/{result['afterJumpSess']}/resume",
    ]

    # (c) SpeechRecognition onerror -> onend 不取消 WAV 录音，也不误提交草稿文本
    assert result["isRecordingWav"] is True
    assert result["interruptCalls"] == []
