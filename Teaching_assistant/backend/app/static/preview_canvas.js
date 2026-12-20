(function (global) {
  "use strict";

  const clamp01 = (v) => Math.min(1, Math.max(0, Number.isFinite(v) ? v : 0));
  const clampRange = (v, min, max) => Math.min(max, Math.max(min, Number.isFinite(v) ? v : min));

  function makeId(prefix) {
    if (global.crypto && typeof global.crypto.randomUUID === "function") {
      return `${prefix}_${global.crypto.randomUUID()}`;
    }
    return `${prefix}_${Date.now()}_${Math.random().toString(16).slice(2, 10)}`;
  }

  function pointToSegmentDist(px, py, ax, ay, bx, by) {
    const dx = bx - ax;
    const dy = by - ay;
    const lenSq = dx * dx + dy * dy;
    if (lenSq <= 1e-10) {
      return Math.hypot(px - ax, py - ay);
    }
    const t = clamp01(((px - ax) * dx + (py - ay) * dy) / lenSq);
    return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
  }

  function hitTestStroke(stroke, px, py, toPx, hitRadiusPx) {
    const radius = Math.max(hitRadiusPx, (stroke.width || 2.4) * 2.5);
    const pts = stroke.points || [];

    if (pts.length === 1) {
      const p0 = toPx(stroke._sheetIndex, pts[0].x, pts[0].y);
      if (Math.hypot(px - p0.x, py - p0.y) <= radius) return true;
    } else if (pts.length > 1) {
      for (let i = 1; i < pts.length; i += 1) {
        const a = toPx(stroke._sheetIndex, pts[i - 1].x, pts[i - 1].y);
        const b = toPx(stroke._sheetIndex, pts[i].x, pts[i].y);
        if (pointToSegmentDist(px, py, a.x, a.y, b.x, b.y) <= radius) {
          return true;
        }
      }
    }

    if (stroke.box) {
      const tl = toPx(stroke._sheetIndex, stroke.box.x, stroke.box.y);
      const br = toPx(
        stroke._sheetIndex,
        clamp01(stroke.box.x + stroke.box.w),
        clamp01(stroke.box.y + stroke.box.h)
      );
      const left = Math.min(tl.x, br.x);
      const right = Math.max(tl.x, br.x);
      const top = Math.min(tl.y, br.y);
      const bottom = Math.max(tl.y, br.y);
      const pad = radius * 0.75;

      if (stroke.tool === "text" || stroke.tool === "latex") {
        if (px >= left - pad && px <= right + pad && py >= top - pad && py <= bottom + pad) {
          return true;
        }
      } else if (stroke.tool === "rect") {
        if (
          pointToSegmentDist(px, py, left, top, right, top) <= radius ||
          pointToSegmentDist(px, py, right, top, right, bottom) <= radius ||
          pointToSegmentDist(px, py, right, bottom, left, bottom) <= radius ||
          pointToSegmentDist(px, py, left, bottom, left, top) <= radius ||
          (px >= left && px <= right && py >= top && py <= bottom)
        ) {
          return true;
        }
      } else if (stroke.tool === "circle") {
        const cx = (left + right) / 2;
        const cy = (top + bottom) / 2;
        const rx = Math.max(8, (right - left) / 2);
        const ry = Math.max(8, (bottom - top) / 2);
        const normDist = Math.hypot((px - cx) / rx, (py - cy) / ry);
        if (normDist <= 1.15) return true;
      } else if (stroke.tool === "axes") {
        const cx = (left + right) / 2;
        const cy = (top + bottom) / 2;
        if (
          pointToSegmentDist(px, py, left, cy, right, cy) <= radius ||
          pointToSegmentDist(px, py, cx, bottom, cx, top) <= radius ||
          (px >= left && px <= right && py >= top && py <= bottom)
        ) {
          return true;
        }
      }
    }
    return false;
  }

  function synthesizeLegacyStrokes(payload, opts) {
    const isTeacher = opts && opts.isTeacher;
    const isBranch = opts && opts.isBranch;
    const slot = (opts && opts.slotIndex) || 0;
    const color = isBranch ? "#a5d4ff" : isTeacher ? "#f4f6f0" : "#7cc4fa";
    const groupId = payload.group_id || "legacy";
    const yBase = clampRange(0.08 + (slot % 4) * 0.21, 0.06, 0.78);
    const out = [];

    if (payload.caption) {
      out.push({
        stroke_id: makeId("legacy_cap"),
        author: "ai_teacher",
        tool: "text",
        color: "#b7cad8",
        width: 2.0,
        points: [],
        box: { x: 0.06, y: yBase, w: 0.86, h: 0.06 },
        text: String(payload.caption),
        latex: null,
        duration_ms: 420,
        group_id: groupId,
        locked: true,
      });
    }

    const contentY = clampRange(yBase + (payload.caption ? 0.065 : 0), 0.06, 0.82);
    if (payload.latex) {
      out.push({
        stroke_id: makeId("legacy_tex"),
        author: "ai_teacher",
        tool: "latex",
        color,
        width: 2.4,
        points: [],
        box: { x: 0.08, y: contentY, w: 0.84, h: 0.11 },
        text: null,
        latex: String(payload.latex),
        duration_ms: 720,
        group_id: groupId,
        locked: true,
      });
      const ulY = clampRange(contentY + 0.115, 0.08, 0.96);
      out.push({
        stroke_id: makeId("legacy_ul"),
        author: "ai_teacher",
        tool: "line",
        color,
        width: 2.0,
        points: [
          { x: 0.09, y: ulY },
          { x: 0.76, y: ulY },
        ],
        box: null,
        text: null,
        latex: null,
        duration_ms: 380,
        group_id: groupId,
        locked: true,
      });
    } else if (payload.text) {
      const hintText = `${payload.caption || ""} ${payload.text || ""}`;
      if (payload.op === "draw_callout") {
        const shapeTool = /坐标系|图像|曲线/.test(hintText)
          ? "axes"
          : /圆|区间/.test(hintText)
            ? "circle"
            : "rect";
        out.push({
          stroke_id: makeId("legacy_shape"),
          author: "ai_teacher",
          tool: shapeTool,
          color,
          width: 2.4,
          points: [],
          box: { x: 0.08, y: contentY, w: 0.34, h: 0.14 },
          text: null,
          latex: null,
          duration_ms: 680,
          group_id: groupId,
          locked: true,
        });
        out.push({
          stroke_id: makeId("legacy_txt"),
          author: "ai_teacher",
          tool: "text",
          color,
          width: 2.2,
          points: [],
          box: { x: 0.45, y: contentY + 0.01, w: 0.48, h: 0.12 },
          text: String(payload.text),
          latex: null,
          duration_ms: 560,
          group_id: groupId,
          locked: true,
        });
      } else {
        out.push({
          stroke_id: makeId("legacy_txt"),
          author: "ai_teacher",
          tool: "text",
          color,
          width: 2.2,
          points: [],
          box: { x: 0.08, y: contentY, w: 0.84, h: 0.11 },
          text: String(payload.text),
          latex: null,
          duration_ms: 580,
          group_id: groupId,
          locked: true,
        });
      }
    }
    return out;
  }

  class InteractiveBoard {
    constructor(elements, options = {}) {
      this.viewport = elements.viewport;
      this.world = elements.world;
      this.canvas = elements.canvas;
      this.formulaLayer = elements.formulaLayer;
      this.headersLayer = elements.headersLayer;
      this.emptyOverlay = elements.emptyOverlay;
      this.ctx = this.canvas.getContext("2d");

      this.onChange = typeof options.onChange === "function" ? options.onChange : () => {};
      this.renderLatex =
        typeof options.renderLatex === "function" ? options.renderLatex : (el, tex) => {
          el.textContent = tex;
        };

      this.sheets = [];
      this.sheetMap = new Map();
      this.strokes = [];
      this.undoStack = [];
      this.aiQueue = [];
      this.animatingStroke = null;
      this.rafId = null;
      this._pendingSpeechStrokes = [];
      this.speechSyncEntries = [];
      this.speechSyncActive = false;

      this.activeTool = "pen";
      this.studentColor = "#f6b94c";
      this.studentWidth = 2.6;
      this.protectAiStrokes = true;

      this.pointerDrawing = false;
      this.activePointerStroke = null;
      this.dragStartNorm = null;
      this.eraserRemovedBatch = [];
      this.eraserTouchedIds = new Set();

      this.sheetHeaderPx = 28;
      this.sheetHeightPx = 780;
      this.worldWidthPx = 640;

      this._bindEvents();
      this.ensureSheet("sheet_0", "板书推导区", { isBranch: false });
      this.resize();
    }

    _prefersReducedMotion() {
      return Boolean(
        global.matchMedia && global.matchMedia("(prefers-reduced-motion: reduce)").matches
      );
    }

    _bindEvents() {
      if (typeof global.ResizeObserver === "function") {
        this._ro = new global.ResizeObserver(() => this.resize());
        this._ro.observe(this.viewport);
      } else {
        global.addEventListener("resize", () => this.resize());
      }

      this.canvas.addEventListener("pointerdown", (evt) => this._onPointerDown(evt));
      this.canvas.addEventListener("pointermove", (evt) => this._onPointerMove(evt));
      const finish = (evt) => this._onPointerUp(evt);
      this.canvas.addEventListener("pointerup", finish);
      this.canvas.addEventListener("pointercancel", finish);
    }

    setTool(tool) {
      this.activeTool = tool;
      this.canvas.dataset.tool = tool;
    }

    setColor(color) {
      this.studentColor = color || "#f6b94c";
    }

    setProtectAiStrokes(locked) {
      this.protectAiStrokes = Boolean(locked);
    }

    ensureSheet(sheetKey, title, opts = {}) {
      if (this.sheetMap.has(sheetKey)) {
        const existing = this.sheetMap.get(sheetKey);
        if (title) existing.title = title;
        if (opts.verifySummary) existing.verifySummary = opts.verifySummary;
        this._syncWorldMetrics();
        this._renderSheetHeaders();
        return existing;
      }
      if (
        this.sheets.length === 1 &&
        this.sheets[0].key === "sheet_0" &&
        !this.strokes.some((s) => s._sheetKey === "sheet_0")
      ) {
        this.sheets = [];
        this.sheetMap.clear();
      }
      const sheet = {
        key: sheetKey,
        index: this.sheets.length,
        title: title || `板书段落 ${this.sheets.length + 1}`,
        isBranch: Boolean(opts.isBranch),
        verifySummary: opts.verifySummary || "",
      };
      this.sheets.push(sheet);
      this.sheetMap.set(sheetKey, sheet);
      this._syncWorldMetrics();
      this._renderSheetHeaders();
      return sheet;
    }

    scrollToSheet(sheetKey) {
      const sheet = this.sheetMap.get(sheetKey);
      if (!sheet) return;
      const targetTop = Math.max(0, sheet.index * this.sheetHeightPx - 8);
      if (typeof this.viewport.scrollTo === "function") {
        this.viewport.scrollTo({ top: targetTop, behavior: "smooth" });
      } else {
        this.viewport.scrollTop = targetTop;
      }
    }

    resize() {
      const vpRect = this.viewport.getBoundingClientRect();
      this.worldWidthPx = Math.max(320, Math.floor(vpRect.width || 640));
      const baseH = Math.max(760, Math.floor((vpRect.height || 520) * 1.45));
      this.sheetHeightPx = Math.max(760, Math.min(920, baseH));
      this._syncWorldMetrics();
      this._renderSheetHeaders();
      this.syncFormulaLayer();
      this.redraw();
    }

    _syncWorldMetrics() {
      const vpH = Math.max(320, Math.floor(this.viewport.getBoundingClientRect().height || 460));
      const sheetCount = Math.max(1, this.sheets.length);
      const totalH = Math.max(vpH, sheetCount * this.sheetHeightPx);
      this.world.style.blockSize = `${totalH}px`;
      const dpr = global.devicePixelRatio || 1;
      const targetW = Math.max(1, Math.floor(this.worldWidthPx * dpr));
      const targetH = Math.max(1, Math.floor(totalH * dpr));
      if (this.canvas.width !== targetW || this.canvas.height !== targetH) {
        this.canvas.width = targetW;
        this.canvas.height = targetH;
      }
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.ctx.lineCap = "round";
      this.ctx.lineJoin = "round";
    }

    _toWorldPx(sheetIndex, nx, ny) {
      const bodyH = Math.max(120, this.sheetHeightPx - this.sheetHeaderPx);
      return {
        x: clamp01(nx) * this.worldWidthPx,
        y: sheetIndex * this.sheetHeightPx + this.sheetHeaderPx + clamp01(ny) * bodyH,
      };
    }

    _fromClientEvent(evt) {
      const rect = this.world.getBoundingClientRect();
      const wx = evt.clientX - rect.left;
      const wy = evt.clientY - rect.top;
      const maxIdx = Math.max(0, this.sheets.length - 1);
      const sheetIndex = clampRange(Math.floor(wy / this.sheetHeightPx), 0, maxIdx);
      const bodyH = Math.max(120, this.sheetHeightPx - this.sheetHeaderPx);
      const localY = wy - sheetIndex * this.sheetHeightPx - this.sheetHeaderPx;
      return {
        sheetIndex,
        sheetKey: this.sheets[sheetIndex] ? this.sheets[sheetIndex].key : "sheet_0",
        nx: clamp01(wx / Math.max(1, this.worldWidthPx)),
        ny: clamp01(localY / bodyH),
        wx,
        wy,
      };
    }

    _renderSheetHeaders() {
      if (!this.headersLayer) return;
      this.headersLayer.textContent = "";
      this.sheets.forEach((sheet, idx) => {
        const header = document.createElement("div");
        header.className =
          "board-sheet-header" +
          (idx === 0 ? " first" : "") +
          (sheet.isBranch ? " branch" : "");
        header.style.top = `${idx * this.sheetHeightPx + 4}px`;

        const titleSpan = document.createElement("span");
        titleSpan.textContent = sheet.title;
        header.appendChild(titleSpan);

        if (sheet.verifySummary) {
          const vSpan = document.createElement("span");
          vSpan.className = "board-sheet-verify";
          vSpan.textContent = `✓ ${sheet.verifySummary}`;
          header.appendChild(vSpan);
        }
        this.headersLayer.appendChild(header);
      });
    }

    syncFormulaLayer() {
      if (!this.formulaLayer) return;
      this.formulaLayer.textContent = "";
      const bodyH = Math.max(120, this.sheetHeightPx - this.sheetHeaderPx);
      for (const stroke of this.strokes) {
        if (stroke.tool !== "latex" || !stroke.latex || !stroke.box) continue;
        const item = document.createElement("div");
        item.className = "board-formula-item";
        item.dataset.strokeId = stroke.stroke_id;
        item.style.left = `${stroke.box.x * this.worldWidthPx}px`;
        item.style.top = `${stroke._sheetIndex * this.sheetHeightPx + this.sheetHeaderPx + stroke.box.y * bodyH}px`;
        item.style.width = `${Math.max(40, stroke.box.w * this.worldWidthPx)}px`;
        item.style.minHeight = `${Math.max(24, stroke.box.h * bodyH)}px`;
        item.style.color = stroke.color || "#f4f6f0";
        const rev = stroke._progress !== undefined ? stroke._progress : 1;
        item.style.setProperty("--reveal", String(clamp01(rev)));
        this.renderLatex(item, stroke.latex);
        this.formulaLayer.appendChild(item);
      }
      this._updateEmptyOverlay();
    }

    _updateFormulaReveal(stroke) {
      if (!this.formulaLayer) return;
      const node = this.formulaLayer.querySelector(`[data-stroke-id="${CSS.escape(stroke.stroke_id)}"]`);
      if (node) {
        node.style.setProperty("--reveal", String(clamp01(stroke._progress)));
      }
    }

    _updateEmptyOverlay() {
      if (!this.emptyOverlay) return;
      this.emptyOverlay.hidden = this.strokes.length > 0 || this.aiQueue.length > 0;
    }

    resetAll(keepStudent = true) {
      this.haltAiAnimation(true);
      this._pendingSpeechStrokes = [];
      this.speechSyncEntries = [];
      this.speechSyncActive = false;
      if (keepStudent) {
        this.strokes = this.strokes.filter((s) => s.author === "student");
      } else {
        this.strokes = [];
        this.undoStack = [];
      }
      this.sheets = [];
      this.sheetMap.clear();
      this.ensureSheet("sheet_0", "板书推导区", { isBranch: false });
      if (keepStudent) {
        for (const s of this.strokes) {
          s._sheetKey = "sheet_0";
          s._sheetIndex = 0;
        }
      }
      this.syncFormulaLayer();
      this.redraw();
    }

    clearAiForTimeline() {
      this.haltAiAnimation(true);
      this._pendingSpeechStrokes = [];
      this.speechSyncEntries = [];
      this.speechSyncActive = false;
      this.strokes = this.strokes.filter((s) => s.author === "student");
      this.sheets = [];
      this.sheetMap.clear();
    }

    finalizeTimelineSync() {
      const studentOnly = this.strokes.filter((s) => s.author === "student");
      if (this.sheets.length === 0) {
        this.ensureSheet("sheet_0", "板书推导区", { isBranch: false });
      }
      for (const s of studentOnly) {
        const mapped = this.sheetMap.get(s._sheetKey);
        if (mapped) {
          s._sheetIndex = mapped.index;
        } else {
          s._sheetKey = this.sheets[0].key;
          s._sheetIndex = this.sheets[0].index;
        }
      }
      this.syncFormulaLayer();
      this.redraw();
    }

    applyWhiteboardDraw(sheetKey, sheetTitle, payload, opts = {}) {
      const sheet = this.ensureSheet(sheetKey, sheetTitle, {
        isBranch: Boolean(opts.isBranch),
        verifySummary: opts.verifySummary || "",
      });

      if (payload.op === "clear") {
        this.strokes = this.strokes.filter(
          (s) => !(s.author === "ai_teacher" && s._sheetKey === sheet.key)
        );
        this.aiQueue = this.aiQueue.filter((s) => s._sheetKey !== sheet.key);
        this.syncFormulaLayer();
        this.redraw();
        return;
      }

      const rawStrokes =
        Array.isArray(payload.strokes) && payload.strokes.length > 0
          ? payload.strokes
          : synthesizeLegacyStrokes(payload, {
              isTeacher: opts.isTeacher,
              isBranch: opts.isBranch,
              slotIndex: opts.slotIndex || 0,
            });

      const instant = Boolean(opts.instant) || this._prefersReducedMotion();
      const syncToSpeech = Boolean(opts.syncToSpeech) && !instant;
      let addedFormula = false;

      for (const raw of rawStrokes) {
        if (this.strokes.some((s) => s.stroke_id === raw.stroke_id)) continue;
        if (this.aiQueue.some((s) => s.stroke_id === raw.stroke_id)) continue;

        const cloned = {
          stroke_id: raw.stroke_id || makeId("ai"),
          author: "ai_teacher",
          tool: raw.tool || "text",
          color: raw.color || "#f4f6f0",
          width: raw.width || 2.4,
          points: Array.isArray(raw.points) ? raw.points.map((p) => ({ x: clamp01(p.x), y: clamp01(p.y) })) : [],
          box: raw.box
            ? {
                x: clamp01(raw.box.x),
                y: clamp01(raw.box.y),
                w: clampRange(raw.box.w, 0.001, 1),
                h: clampRange(raw.box.h, 0.001, 1),
              }
            : null,
          text: raw.text || null,
          latex: raw.latex || null,
          duration_ms: Number.isFinite(raw.duration_ms) ? raw.duration_ms : 600,
          group_id: raw.group_id || payload.group_id || "default",
          locked: true,
          _sheetKey: sheet.key,
          _sheetIndex: sheet.index,
          _progress: instant ? 1 : 0,
        };

        if (instant) {
          this.strokes.push(cloned);
          if (cloned.tool === "latex") addedFormula = true;
        } else if (syncToSpeech) {
          this.strokes.push(cloned);
          this._pendingSpeechStrokes.push(cloned);
          if (cloned.tool === "latex") addedFormula = true;
        } else {
          this.aiQueue.push(cloned);
        }
      }

      if (addedFormula) {
        this.syncFormulaLayer();
      } else {
        this._updateEmptyOverlay();
      }
      this.redraw();

      if (!instant && !syncToSpeech && this.aiQueue.length > 0 && !this.animatingStroke) {
        this._startAnimationLoop();
      }
      if (!opts.suppressScroll) {
        this.scrollToSheet(sheet.key);
      }
    }

    _strokeSyncWeight(stroke) {
      if (stroke.tool === "latex") {
        return clampRange(((stroke.latex || "").length || 12) * 0.09, 1.8, 4.6);
      }
      if (stroke.tool === "text") {
        return clampRange(((stroke.text || "").length || 10) * 0.12, 1.2, 3.8);
      }
      if (stroke.tool === "axes" || stroke.tool === "circle" || stroke.tool === "rect") {
        return 1.8;
      }
      if (stroke.tool === "pen") {
        return clampRange(((stroke.points || []).length || 8) * 0.16, 1.3, 3.2);
      }
      return 0.9;
    }

    commitSpeechSyncBatch() {
      const batch = this._pendingSpeechStrokes;
      this._pendingSpeechStrokes = [];
      if (!batch || batch.length === 0) {
        this.speechSyncEntries = [];
        this.speechSyncActive = false;
        return 0;
      }

      const startSpan = 0.04;
      const endSpan = 0.94;
      const totalSpan = endSpan - startSpan;
      const gap = batch.length > 1 ? Math.min(0.018, (totalSpan * 0.12) / (batch.length - 1)) : 0;
      const drawSpan = Math.max(0.2, totalSpan - gap * Math.max(0, batch.length - 1));
      const weights = batch.map((s) => this._strokeSyncWeight(s));
      const totalWeight = weights.reduce((acc, w) => acc + w, 0) || 1;

      const entries = [];
      let cursor = startSpan;
      batch.forEach((stroke, idx) => {
        const seg = (weights[idx] / totalWeight) * drawSpan;
        const startRatio = cursor;
        const endRatio = idx === batch.length - 1 ? endSpan : Math.min(endSpan, cursor + seg);
        stroke._progress = 0;
        if (stroke.tool === "latex") {
          this._updateFormulaReveal(stroke);
        }
        entries.push({ stroke, startRatio, endRatio });
        cursor = endRatio + gap;
      });

      this.speechSyncEntries = entries;
      this.speechSyncActive = true;
      this.redraw();
      return entries.length;
    }

    setSpeechSyncProgress(ratio) {
      if (!this.speechSyncEntries || this.speechSyncEntries.length === 0) return;
      const r = clamp01(ratio);
      for (const entry of this.speechSyncEntries) {
        const { stroke, startRatio, endRatio } = entry;
        let p = 0;
        if (r <= startRatio) {
          p = 0;
        } else if (r >= endRatio) {
          p = 1;
        } else {
          p = (r - startRatio) / Math.max(0.0001, endRatio - startRatio);
        }
        stroke._progress = clamp01(p);
        if (stroke.tool === "latex") {
          this._updateFormulaReveal(stroke);
        }
      }
      this.redraw();
    }

    finalizeSpeechSync() {
      if (this._pendingSpeechStrokes.length > 0) {
        for (const s of this._pendingSpeechStrokes) {
          s._progress = 1;
          if (s.tool === "latex") this._updateFormulaReveal(s);
        }
        this._pendingSpeechStrokes = [];
      }
      if (this.speechSyncEntries.length > 0) {
        for (const entry of this.speechSyncEntries) {
          entry.stroke._progress = 1;
          if (entry.stroke.tool === "latex") {
            this._updateFormulaReveal(entry.stroke);
          }
        }
        this.speechSyncEntries = [];
      }
      this.speechSyncActive = false;
      this.redraw();
    }

    setSheetVerify(sheetKey, verifySummary) {
      const sheet = this.sheetMap.get(sheetKey);
      if (!sheet) return;
      sheet.verifySummary = verifySummary;
      this._renderSheetHeaders();
    }

    haltAiAnimation(completeQueued = false) {
      if (this.rafId !== null) {
        global.cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
      if (completeQueued) {
        if (this.animatingStroke) {
          this.animatingStroke._progress = 1;
          this.animatingStroke = null;
        }
        if (this.aiQueue.length > 0) {
          for (const s of this.aiQueue) {
            s._progress = 1;
            this.strokes.push(s);
          }
        }
        this.aiQueue = [];
        this.finalizeSpeechSync();
        this.syncFormulaLayer();
        this.redraw();
        return;
      }
      // 暂停或打断时原位定格当前笔迹与语音同步进度，不提前补完未讲到的板书。
      this.redraw();
    }

    _startAnimationLoop() {
      const stepFrame = (now) => {
        if (!this.animatingStroke) {
          if (this.aiQueue.length === 0) {
            this.rafId = null;
            this.redraw();
            return;
          }
          this.animatingStroke = this.aiQueue.shift();
          this.animatingStroke._progress = 0;
          this.animatingStroke._animStart = now;
          this.strokes.push(this.animatingStroke);
          if (this.animatingStroke.tool === "latex") {
            this.syncFormulaLayer();
          }
        }

        const current = this.animatingStroke;
        const duration = Math.max(120, current.duration_ms || 600);
        const elapsed = now - current._animStart;
        current._progress = clamp01(elapsed / duration);
        if (current.tool === "latex") {
          this._updateFormulaReveal(current);
        }
        this.redraw();

        if (current._progress >= 1) {
          this.animatingStroke = null;
        }
        this.rafId = global.requestAnimationFrame(stepFrame);
      };
      this.rafId = global.requestAnimationFrame(stepFrame);
    }

    _onPointerDown(evt) {
      if (evt.button !== 0 && evt.pointerType === "mouse") return;
      if (this.sheets.length === 0) {
        this.ensureSheet("sheet_0", "自由板书区");
      }
      const pos = this._fromClientEvent(evt);
      this.pointerDrawing = true;
      if (typeof this.canvas.setPointerCapture === "function") {
        try {
          this.canvas.setPointerCapture(evt.pointerId);
        } catch (_e) {
          // ignore capture failure in synthetic events
        }
      }

      if (this.activeTool === "eraser") {
        this.eraserRemovedBatch = [];
        this.eraserTouchedIds = new Set();
        this._eraseAt(pos.wx, pos.wy);
        return;
      }

      this.dragStartNorm = pos;
      const baseStroke = {
        stroke_id: makeId("stu"),
        author: "student",
        tool: this.activeTool,
        color: this.studentColor,
        width: this.studentWidth,
        points: this.activeTool === "pen" ? [{ x: pos.nx, y: pos.ny }] : [],
        box: null,
        text: null,
        latex: null,
        duration_ms: 250,
        group_id: "student_ink",
        locked: false,
        _sheetKey: pos.sheetKey,
        _sheetIndex: pos.sheetIndex,
        _progress: 1,
      };
      if (this.activeTool === "line" || this.activeTool === "arrow") {
        baseStroke.points = [
          { x: pos.nx, y: pos.ny },
          { x: pos.nx, y: pos.ny },
        ];
      } else if (["rect", "circle", "axes"].includes(this.activeTool)) {
        baseStroke.box = { x: pos.nx, y: pos.ny, w: 0.005, h: 0.005 };
      }
      this.activePointerStroke = baseStroke;
      this.redraw();
    }

    _onPointerMove(evt) {
      if (!this.pointerDrawing) return;
      const pos = this._fromClientEvent(evt);
      if (this.activeTool === "eraser") {
        this._eraseAt(pos.wx, pos.wy);
        return;
      }
      const s = this.activePointerStroke;
      if (!s || !this.dragStartNorm) return;
      const bodyH = Math.max(120, this.sheetHeightPx - this.sheetHeaderPx);
      const clampedY = clamp01(
        (pos.wy - s._sheetIndex * this.sheetHeightPx - this.sheetHeaderPx) / bodyH
      );

      if (s.tool === "pen") {
        const last = s.points[s.points.length - 1];
        if (!last || Math.hypot(pos.nx - last.x, clampedY - last.y) >= 0.002) {
          s.points.push({ x: pos.nx, y: clampedY });
        }
      } else if (s.tool === "line" || s.tool === "arrow") {
        s.points = [
          { x: this.dragStartNorm.nx, y: this.dragStartNorm.ny },
          { x: pos.nx, y: clampedY },
        ];
      } else if (s.box) {
        const x0 = Math.min(this.dragStartNorm.nx, pos.nx);
        const y0 = Math.min(this.dragStartNorm.ny, clampedY);
        const w = Math.max(0.005, Math.abs(pos.nx - this.dragStartNorm.nx));
        const h = Math.max(0.005, Math.abs(clampedY - this.dragStartNorm.ny));
        s.box = { x: x0, y: y0, w: Math.min(1, w), h: Math.min(1, h) };
      }
      this.redraw();
    }

    _onPointerUp() {
      if (!this.pointerDrawing) return;
      this.pointerDrawing = false;

      if (this.activeTool === "eraser") {
        if (this.eraserRemovedBatch.length > 0) {
          this.undoStack.push({ type: "erase", removed: this.eraserRemovedBatch });
          this.onChange();
        }
        this.eraserRemovedBatch = [];
        this.eraserTouchedIds = new Set();
        return;
      }

      const s = this.activePointerStroke;
      this.activePointerStroke = null;
      this.dragStartNorm = null;
      if (!s) return;

      if (s.tool === "pen" && s.points.length === 1) {
        s.points.push({
          x: clamp01(s.points[0].x + 0.002),
          y: clamp01(s.points[0].y + 0.002),
        });
      }
      this.strokes.push(s);
      this.undoStack.push({ type: "add", strokeId: s.stroke_id });
      this._updateEmptyOverlay();
      this.redraw();
      this.onChange();
    }

    _eraseAt(wx, wy) {
      const toPx = (sheetIdx, nx, ny) => this._toWorldPx(sheetIdx, nx, ny);
      const remaining = [];
      let changed = false;

      this.strokes.forEach((stroke, idx) => {
        const isProtectedAi =
          this.protectAiStrokes && (stroke.author === "ai_teacher" || stroke.locked === true);
        if (isProtectedAi) {
          remaining.push(stroke);
          return;
        }
        if (hitTestStroke(stroke, wx, wy, toPx, 14)) {
          if (!this.eraserTouchedIds.has(stroke.stroke_id)) {
            this.eraserTouchedIds.add(stroke.stroke_id);
            this.eraserRemovedBatch.push({ index: idx, stroke });
          }
          changed = true;
        } else {
          remaining.push(stroke);
        }
      });

      if (changed) {
        this.strokes = remaining;
        this.syncFormulaLayer();
        this.redraw();
      }
    }

    undo() {
      const cmd = this.undoStack.pop();
      if (!cmd) return false;
      if (cmd.type === "add") {
        this.strokes = this.strokes.filter((s) => s.stroke_id !== cmd.strokeId);
      } else if (cmd.type === "erase" || cmd.type === "clear") {
        const sorted = [...cmd.removed].sort((a, b) => a.index - b.index);
        for (const entry of sorted) {
          if (!this.strokes.some((s) => s.stroke_id === entry.stroke.stroke_id)) {
            const insertIdx = Math.min(entry.index, this.strokes.length);
            this.strokes.splice(insertIdx, 0, entry.stroke);
          }
        }
      }
      this.syncFormulaLayer();
      this.redraw();
      this.onChange();
      return true;
    }

    clearBoard() {
      const removed = [];
      const kept = [];
      this.strokes.forEach((stroke, index) => {
        const isProtectedAi =
          this.protectAiStrokes && (stroke.author === "ai_teacher" || stroke.locked === true);
        if (isProtectedAi) {
          kept.push(stroke);
        } else {
          removed.push({ index, stroke });
        }
      });
      if (removed.length === 0) return false;
      this.strokes = kept;
      this.undoStack.push({ type: "clear", removed });
      this.syncFormulaLayer();
      this.redraw();
      this.onChange();
      return true;
    }

    redraw() {
      const totalH = Math.max(
        this.sheetHeightPx,
        Math.max(1, this.sheets.length) * this.sheetHeightPx
      );
      this.ctx.clearRect(0, 0, this.worldWidthPx, totalH);

      for (const stroke of this.strokes) {
        this._drawStroke(stroke, stroke._progress !== undefined ? stroke._progress : 1);
      }
      if (this.activePointerStroke) {
        this._drawStroke(this.activePointerStroke, 1);
      }
    }

    _drawStroke(stroke, progress) {
      const p = clamp01(progress);
      if (p <= 0) return;
      const ctx = this.ctx;
      const idx = stroke._sheetIndex || 0;
      const color = stroke.color || "#f4f6f0";
      const lineWidth = stroke.width || 2.4;

      ctx.save();
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = lineWidth;

      let nibPos = null;

      if (stroke.tool === "pen" && stroke.points.length > 0) {
        const pts = stroke.points;
        const maxSeg = Math.max(1, pts.length - 1);
        const exact = p * maxSeg;
        const whole = Math.floor(exact);
        const frac = exact - whole;

        ctx.beginPath();
        const start = this._toWorldPx(idx, pts[0].x, pts[0].y);
        ctx.moveTo(start.x, start.y);
        nibPos = start;

        for (let i = 1; i <= Math.min(whole, pts.length - 1); i += 1) {
          const pt = this._toWorldPx(idx, pts[i].x, pts[i].y);
          ctx.lineTo(pt.x, pt.y);
          nibPos = pt;
        }
        if (whole < pts.length - 1 && frac > 0) {
          const a = this._toWorldPx(idx, pts[whole].x, pts[whole].y);
          const b = this._toWorldPx(idx, pts[whole + 1].x, pts[whole + 1].y);
          const interp = { x: a.x + (b.x - a.x) * frac, y: a.y + (b.y - a.y) * frac };
          ctx.lineTo(interp.x, interp.y);
          nibPos = interp;
        }
        ctx.stroke();
      } else if ((stroke.tool === "line" || stroke.tool === "arrow") && stroke.points.length >= 2) {
        const a = this._toWorldPx(idx, stroke.points[0].x, stroke.points[0].y);
        const b = this._toWorldPx(
          idx,
          stroke.points[stroke.points.length - 1].x,
          stroke.points[stroke.points.length - 1].y
        );
        const tip = { x: a.x + (b.x - a.x) * p, y: a.y + (b.y - a.y) * p };
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(tip.x, tip.y);
        ctx.stroke();
        nibPos = tip;

        if (stroke.tool === "arrow" && p > 0.72) {
          const angle = Math.atan2(b.y - a.y, b.x - a.x);
          const headLen = 10;
          ctx.beginPath();
          ctx.moveTo(tip.x, tip.y);
          ctx.lineTo(
            tip.x - headLen * Math.cos(angle - Math.PI / 6),
            tip.y - headLen * Math.sin(angle - Math.PI / 6)
          );
          ctx.moveTo(tip.x, tip.y);
          ctx.lineTo(
            tip.x - headLen * Math.cos(angle + Math.PI / 6),
            tip.y - headLen * Math.sin(angle + Math.PI / 6)
          );
          ctx.stroke();
        }
      } else if (stroke.tool === "rect" && stroke.box) {
        const tl = this._toWorldPx(idx, stroke.box.x, stroke.box.y);
        const br = this._toWorldPx(
          idx,
          clamp01(stroke.box.x + stroke.box.w),
          clamp01(stroke.box.y + stroke.box.h)
        );
        const corners = [
          tl,
          { x: br.x, y: tl.y },
          br,
          { x: tl.x, y: br.y },
          tl,
        ];
        const segFloat = p * 4;
        const segIdx = Math.floor(segFloat);
        const segFrac = segFloat - segIdx;
        ctx.beginPath();
        ctx.moveTo(corners[0].x, corners[0].y);
        for (let i = 1; i <= Math.min(segIdx, 4); i += 1) {
          ctx.lineTo(corners[i].x, corners[i].y);
          nibPos = corners[i];
        }
        if (segIdx < 4 && segFrac > 0) {
          const c0 = corners[segIdx];
          const c1 = corners[segIdx + 1];
          nibPos = { x: c0.x + (c1.x - c0.x) * segFrac, y: c0.y + (c1.y - c0.y) * segFrac };
          ctx.lineTo(nibPos.x, nibPos.y);
        }
        ctx.stroke();
      } else if (stroke.tool === "circle" && stroke.box) {
        const tl = this._toWorldPx(idx, stroke.box.x, stroke.box.y);
        const br = this._toWorldPx(
          idx,
          clamp01(stroke.box.x + stroke.box.w),
          clamp01(stroke.box.y + stroke.box.h)
        );
        const cx = (tl.x + br.x) / 2;
        const cy = (tl.y + br.y) / 2;
        const rx = Math.max(6, (br.x - tl.x) / 2);
        const ry = Math.max(6, (br.y - tl.y) / 2);
        const endAngle = -Math.PI / 2 + Math.PI * 2 * p;
        ctx.beginPath();
        ctx.ellipse(cx, cy, rx, ry, 0, -Math.PI / 2, endAngle);
        ctx.stroke();
        nibPos = { x: cx + rx * Math.cos(endAngle), y: cy + ry * Math.sin(endAngle) };
      } else if (stroke.tool === "axes" && stroke.box) {
        const tl = this._toWorldPx(idx, stroke.box.x, stroke.box.y);
        const br = this._toWorldPx(
          idx,
          clamp01(stroke.box.x + stroke.box.w),
          clamp01(stroke.box.y + stroke.box.h)
        );
        const cx = (tl.x + br.x) / 2;
        const cy = (tl.y + br.y) / 2;
        const xProg = clamp01(p * 2);
        const yProg = clamp01((p - 0.45) * 2);

        const xEnd = tl.x + (br.x - tl.x) * xProg;
        ctx.beginPath();
        ctx.moveTo(tl.x, cy);
        ctx.lineTo(xEnd, cy);
        if (xProg > 0.85) {
          ctx.moveTo(xEnd, cy);
          ctx.lineTo(xEnd - 8, cy - 5);
          ctx.moveTo(xEnd, cy);
          ctx.lineTo(xEnd - 8, cy + 5);
        }
        ctx.stroke();
        nibPos = { x: xEnd, y: cy };

        if (yProg > 0) {
          const yEnd = br.y + (tl.y - br.y) * yProg;
          ctx.beginPath();
          ctx.moveTo(cx, br.y);
          ctx.lineTo(cx, yEnd);
          if (yProg > 0.85) {
            ctx.moveTo(cx, yEnd);
            ctx.lineTo(cx - 5, yEnd + 8);
            ctx.moveTo(cx, yEnd);
            ctx.lineTo(cx + 5, yEnd + 8);
          }
          ctx.stroke();
          nibPos = { x: cx, y: yEnd };
        }
      } else if (stroke.tool === "text" && stroke.text) {
        const box = stroke.box || {
          x: stroke.points[0] ? stroke.points[0].x : 0.08,
          y: stroke.points[0] ? stroke.points[0].y : 0.1,
          w: 0.84,
          h: 0.12,
        };
        const tl = this._toWorldPx(idx, box.x, box.y);
        const maxW = Math.max(80, box.w * this.worldWidthPx);
        const full = String(stroke.text);
        const shownCount = Math.max(1, Math.round(full.length * p));
        const shown = full.slice(0, shownCount);

        ctx.font = `500 ${Math.round(clampRange(this.worldWidthPx * 0.023, 14, 18))}px "Segoe UI", "PingFang SC", sans-serif`;
        ctx.textBaseline = "top";
        const lineHeight = 22;
        let line = "";
        let offsetY = 0;
        let lastX = tl.x;
        for (const ch of shown) {
          if (ch === "\n") {
            ctx.fillText(line, tl.x, tl.y + offsetY);
            offsetY += lineHeight;
            line = "";
            continue;
          }
          const testLine = line + ch;
          if (ctx.measureText(testLine).width > maxW && line.length > 0) {
            ctx.fillText(line, tl.x, tl.y + offsetY);
            offsetY += lineHeight;
            line = ch;
          } else {
            line = testLine;
          }
          lastX = tl.x + ctx.measureText(line).width;
        }
        if (line) {
          ctx.fillText(line, tl.x, tl.y + offsetY);
        }
        nibPos = { x: lastX + 4, y: tl.y + offsetY + 9 };
      } else if (stroke.tool === "latex" && stroke.box && p < 1) {
        const tl = this._toWorldPx(idx, stroke.box.x, stroke.box.y);
        const br = this._toWorldPx(
          idx,
          clamp01(stroke.box.x + stroke.box.w),
          clamp01(stroke.box.y + stroke.box.h)
        );
        nibPos = {
          x: tl.x + (br.x - tl.x) * p,
          y: (tl.y + br.y) / 2,
        };
      }

      if (nibPos && p < 0.99 && stroke.author === "ai_teacher") {
        ctx.beginPath();
        ctx.fillStyle = "#fff8dc";
        ctx.arc(nibPos.x, nibPos.y, 4, 0, Math.PI * 2);
        ctx.fill();
      }

      ctx.restore();
    }

    exportStudentStrokes() {
      const studentOnly = this.strokes.filter((s) => s.author === "student");
      const capped = studentOnly.slice(-256);

      return capped.map((s) => {
        let pts = Array.isArray(s.points) ? s.points : [];
        if (pts.length > 4096) {
          const step = (pts.length - 1) / 4095;
          const sampled = [];
          for (let i = 0; i < 4096; i += 1) {
            const pt = pts[Math.min(pts.length - 1, Math.round(i * step))];
            sampled.push({ x: clamp01(pt.x), y: clamp01(pt.y) });
          }
          pts = sampled;
        } else {
          pts = pts.map((pt) => ({ x: clamp01(pt.x), y: clamp01(pt.y) }));
        }

        const box = s.box
          ? {
              x: clamp01(s.box.x),
              y: clamp01(s.box.y),
              w: clampRange(s.box.w, 0.001, 1),
              h: clampRange(s.box.h, 0.001, 1),
            }
          : null;

        return {
          stroke_id: String(s.stroke_id || makeId("stu")).slice(0, 128),
          author: "student",
          tool: s.tool || "pen",
          color: String(s.color || "#f6b94c").slice(0, 32),
          width: clampRange(s.width || 2.4, 0.1, 24),
          points: pts,
          box,
          text: s.text ? String(s.text) : null,
          latex: s.latex ? String(s.latex) : null,
          duration_ms: Math.max(0, Math.round(s.duration_ms || 250)),
          group_id: String(s.group_id || "student_ink"),
          locked: false,
        };
      });
    }

    summarizeStudentCanvas() {
      const exported = this.exportStudentStrokes();
      if (exported.length === 0) return "";
      const tools = [...new Set(exported.map((s) => s.tool))];
      return `学生在互动黑板上绘制了 ${exported.length} 条笔迹（工具：${tools.join("、")}）`;
    }
  }

  global.InteractiveBoard = InteractiveBoard;
})(window);
