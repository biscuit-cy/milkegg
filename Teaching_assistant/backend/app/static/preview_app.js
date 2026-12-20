(function (global) {
  "use strict";

  const state = {
    lessons: [],
    lessonDetail: null,
    slidesByIndex: new Map(),
    slidesList: [],
    nodes: [],
    sessionId: null,
    nodeCache: new Map(),
    highestFetchedNodeIdx: -1,
    nodeIdx: 0,
    stepIdx: 0,
    lastBoardCursor: null,
    viewMode: "paged",
    orientation: "landscape",
    userOverrodeViewMode: false,
    showSlideText: false,
    activeSlidePage: null,
    activeHighlightBbox: null,
    voiceEnabled: true,
    autoplay: false,
    paused: false,
    inBranchQa: false,
    branchTurn: 0,
    autoTimer: null,
    wordAnimId: null,
    speechFallbackUnsupported: false,
    isRecordingSpeech: false,
    isRecordingWav: false,
    recognition: null,
    wavRecorder: null,
    playback: {
      mode: "none",
      active: false,
      paused: false,
      finished: false,
      isBranch: false,
      durationMs: 0,
      elapsedMs: 0,
      startedAtPerf: 0,
      tokens: [],
      step: null,
    },
  };

  const el = {
    stage: document.getElementById("classroom-stage"),
    title: document.getElementById("lesson-title"),
    trackBadge: document.getElementById("track-badge"),
    verifyPill: document.getElementById("verify-pill"),
    branchPill: document.getElementById("branch-pill"),
    lessonSelect: document.getElementById("lesson-select"),
    prevBtn: document.getElementById("prev-btn"),
    nextBtn: document.getElementById("next-btn"),
    autoplayBtn: document.getElementById("autoplay-btn"),
    pauseBtn: document.getElementById("pause-btn"),
    subtitlePauseBtn: document.getElementById("subtitle-pause-btn"),
    stopBtn: document.getElementById("stop-btn"),
    voiceToggle: document.getElementById("voice-toggle"),
    progress: document.getElementById("progress-readout"),
    slideBadge: document.getElementById("slide-page-badge"),
    viewModePaged: document.getElementById("view-mode-paged"),
    viewModeScroll: document.getElementById("view-mode-scroll"),
    pptModeBtn: document.getElementById("ppt-mode-btn"),
    pptPagedView: document.getElementById("ppt-paged-view"),
    pptPagedFrame: document.getElementById("ppt-paged-frame"),
    pptImg: document.getElementById("ppt-image"),
    pptPagedHighlight: document.getElementById("ppt-paged-highlight"),
    slidePrevBtn: document.getElementById("slide-prev-btn"),
    slideNextBtn: document.getElementById("slide-next-btn"),
    slidePagedCounter: document.getElementById("slide-paged-counter"),
    pptScrollView: document.getElementById("ppt-scroll-view"),
    pptText: document.getElementById("ppt-text-sheet"),
    pptEmpty: document.getElementById("ppt-empty"),
    boardMeta: document.getElementById("board-meta"),
    boardSheetBadge: document.getElementById("board-sheet-badge"),
    lockAiToggle: document.getElementById("lock-ai-toggle"),
    boardViewport: document.getElementById("board-viewport"),
    boardWorld: document.getElementById("board-world"),
    boardHeaders: document.getElementById("board-sheet-headers"),
    boardCanvas: document.getElementById("board-canvas"),
    boardFormulaLayer: document.getElementById("board-formula-layer"),
    boardEmpty: document.getElementById("board-empty"),
    undoDrawBtn: document.getElementById("undo-draw-btn"),
    clearDrawBtn: document.getElementById("clear-draw-btn"),
    customColorInput: document.getElementById("custom-color-input"),
    nodeRail: document.getElementById("node-rail"),
    audioRefBadge: document.getElementById("audio-ref-badge"),
    stepDots: document.getElementById("step-dots"),
    subtitle: document.getElementById("subtitle-text"),
    interruptInput: document.getElementById("interrupt-input"),
    sendInterruptBtn: document.getElementById("send-interrupt-btn"),
    voiceInterruptBtn: document.getElementById("voice-interrupt-btn"),
    voiceStatusBadge: document.getElementById("voice-status-badge"),
    resumeMainlineBtn: document.getElementById("resume-mainline-btn"),
    statusBanner: document.getElementById("status-banner"),
    ttsAudio: document.getElementById("tts-audio"),
    teacherAudio: document.getElementById("teacher-audio"),
  };

  function renderLatexInto(container, latex) {
    const cleaned = (latex || "").trim();
    if (!cleaned) return;
    if (global.katex && typeof global.katex.render === "function") {
      try {
        global.katex.render(cleaned, container, {
          displayMode: true,
          throwOnError: false,
          trust: false,
        });
        return;
      } catch (_err) {
        // 回退到纯文本公式显示
      }
    }
    container.textContent = cleaned;
  }

  const board = new global.InteractiveBoard(
    {
      viewport: el.boardViewport,
      world: el.boardWorld,
      canvas: el.boardCanvas,
      formulaLayer: el.boardFormulaLayer,
      headersLayer: el.boardHeaders,
      emptyOverlay: el.boardEmpty,
    },
    {
      renderLatex: renderLatexInto,
      onChange: () => {},
    }
  );

  function setStatus(message, isError = false) {
    if (!message) {
      el.statusBanner.hidden = true;
      el.statusBanner.textContent = "";
      el.statusBanner.classList.remove("error");
      return;
    }
    el.statusBanner.hidden = false;
    el.statusBanner.textContent = message;
    el.statusBanner.classList.toggle("error", Boolean(isError));
  }

  function formatMs(ms) {
    const totalSec = Math.max(0, Math.floor((ms || 0) / 1000));
    const min = String(Math.floor(totalSec / 60)).padStart(2, "0");
    const sec = String(totalSec % 60).padStart(2, "0");
    return `${min}:${sec}`;
  }

  function syncPauseButtonsUi() {
    const label = state.paused ? "继续讲课" : "暂停讲课";
    if (el.pauseBtn) {
      el.pauseBtn.setAttribute("aria-pressed", String(state.paused));
      el.pauseBtn.textContent = label;
    }
    if (el.subtitlePauseBtn) {
      el.subtitlePauseBtn.setAttribute("aria-pressed", String(state.paused));
      el.subtitlePauseBtn.textContent = label;
    }
  }

  function clearTimersAndAudio(resetPlayback = true) {
    if (state.autoTimer !== null) {
      clearTimeout(state.autoTimer);
      state.autoTimer = null;
    }
    if (state.wordAnimId !== null) {
      cancelAnimationFrame(state.wordAnimId);
      state.wordAnimId = null;
    }
    if (el.ttsAudio) {
      el.ttsAudio.pause();
      if (resetPlayback) {
        el.ttsAudio.onended = null;
        el.ttsAudio.onerror = null;
        el.ttsAudio.onloadedmetadata = null;
      }
    }
    if (el.teacherAudio) {
      el.teacherAudio.pause();
    }
    if (global.speechSynthesis) {
      try {
        global.speechSynthesis.cancel();
      } catch (_e) {
        // ignore
      }
    }
    if (resetPlayback) {
      state.playback.mode = "none";
      state.playback.active = false;
      state.playback.paused = false;
      state.playback.finished = false;
      state.playback.elapsedMs = 0;
      state.playback.tokens = [];
      state.playback.step = null;
    }
  }

  function inferCoursewareLayout(slides) {
    if (!Array.isArray(slides) || slides.length === 0) {
      return { orientation: "landscape", viewMode: "paged" };
    }
    let portraitCount = 0;
    let scrollCount = 0;
    for (const s of slides) {
      if (s.orientation === "portrait" || (s.height_px && s.width_px && s.height_px > s.width_px)) {
        portraitCount += 1;
      }
      if (s.recommended_view_mode === "scroll" || s.source_format === "pdf") {
        scrollCount += 1;
      }
    }
    const orientation = portraitCount > slides.length / 2 ? "portrait" : "landscape";
    const viewMode = scrollCount > 0 ? "scroll" : "paged";
    return { orientation, viewMode };
  }

  function applyStageOrientation(orientation) {
    state.orientation = orientation === "portrait" ? "portrait" : "landscape";
    el.stage.dataset.orientation = state.orientation;
  }

  function applyViewMode(mode, userTriggered = false) {
    state.viewMode = mode === "scroll" ? "scroll" : "paged";
    if (userTriggered) {
      state.userOverrodeViewMode = true;
    }
    el.viewModePaged.setAttribute("aria-pressed", String(state.viewMode === "paged"));
    el.viewModeScroll.setAttribute("aria-pressed", String(state.viewMode === "scroll"));
    renderSlidePane();
  }

  function positionHighlightBox(boxEl, bbox) {
    if (!bbox || bbox.length !== 4) {
      boxEl.hidden = true;
      return;
    }
    const [x, y, w, h] = bbox;
    boxEl.hidden = false;
    boxEl.style.left = `${Math.max(0, Math.min(1, x)) * 100}%`;
    boxEl.style.top = `${Math.max(0, Math.min(1, y)) * 100}%`;
    boxEl.style.width = `${Math.max(0.02, Math.min(1, w)) * 100}%`;
    boxEl.style.height = `${Math.max(0.02, Math.min(1, h)) * 100}%`;
  }

  function buildScrollGallery() {
    el.pptScrollView.textContent = "";
    for (const slide of state.slidesList) {
      const item = document.createElement("article");
      item.className = "ppt-scroll-item";
      item.dataset.pageIndex = String(slide.page_index);

      const label = document.createElement("div");
      label.className = "ppt-scroll-label";
      const leftSpan = document.createElement("span");
      leftSpan.textContent = `P${slide.page_index}`;
      const rightSpan = document.createElement("span");
      rightSpan.textContent = slide.source_format === "pdf" ? "讲义页" : "幻灯片";
      label.append(leftSpan, rightSpan);

      const frame = document.createElement("div");
      frame.className = "ppt-page-frame";
      if (slide.width_px && slide.height_px) {
        frame.style.aspectRatio = `${slide.width_px} / ${slide.height_px}`;
      }

      const img = document.createElement("img");
      img.className = "ppt-image";
      img.loading = "lazy";
      img.alt = `第 ${slide.page_index} 页讲义内容`;
      img.src = slide.image_url || `/api/v1/files/${slide.image_path}`;
      img.addEventListener("load", () => {
        if (!slide.width_px || !slide.height_px) {
          const inferred = img.naturalHeight > img.naturalWidth ? "portrait" : "landscape";
          frame.style.aspectRatio = `${img.naturalWidth} / ${img.naturalHeight}`;
          applyStageOrientation(inferred);
          if (!state.userOverrodeViewMode && slide.source_format === "unknown" && inferred === "portrait") {
            applyViewMode("scroll", false);
          }
        }
      });
      img.addEventListener("click", () => {
        state.activeSlidePage = slide.page_index;
        renderSlidePane();
      });

      const hl = document.createElement("div");
      hl.className = "ppt-highlight-box";
      hl.hidden = true;

      frame.append(img, hl);
      item.append(label, frame);
      el.pptScrollView.appendChild(item);
    }
  }

  function renderSlidePane() {
    const totalSlides = state.slidesList.length;
    const activePage = state.activeSlidePage || (totalSlides > 0 ? state.slidesList[0].page_index : null);
    const slide = activePage ? state.slidesByIndex.get(activePage) : null;

    if (!slide && totalSlides === 0) {
      el.slideBadge.textContent = "无匹配课件页";
      el.pptPagedView.hidden = true;
      el.pptScrollView.hidden = true;
      el.pptText.hidden = true;
      el.pptEmpty.hidden = false;
      el.pptEmpty.textContent = "当前片段以板书与口述为主，无对应课件页。";
      return;
    }

    el.pptEmpty.hidden = true;
    const activeNum = slide ? slide.page_index : state.slidesList[0].page_index;
    el.slideBadge.textContent = `课件 P${activeNum} / ${totalSlides}`;

    if (state.showSlideText) {
      el.pptPagedView.hidden = true;
      el.pptScrollView.hidden = true;
      el.pptText.hidden = false;
      if (state.viewMode === "scroll") {
        el.pptText.textContent = state.slidesList
          .map((s) => `【第 ${s.page_index} 页】\n${s.extracted_text || "（本页暂无提取文本）"}`)
          .join("\n\n──────────\n\n");
      } else {
        el.pptText.textContent = (slide && slide.extracted_text) || "（本页暂无提取文本）";
      }
      return;
    }

    el.pptText.hidden = true;
    if (state.viewMode === "scroll") {
      el.pptPagedView.hidden = true;
      el.pptScrollView.hidden = false;
      const items = el.pptScrollView.querySelectorAll(".ppt-scroll-item");
      items.forEach((item) => {
        const pageIdx = Number(item.dataset.pageIndex);
        const isCurrent = pageIdx === activeNum;
        item.classList.toggle("active", isCurrent);
        const hl = item.querySelector(".ppt-highlight-box");
        if (hl) {
          positionHighlightBox(hl, isCurrent ? state.activeHighlightBbox : null);
        }
        if (isCurrent && typeof item.scrollIntoView === "function") {
          item.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      });
    } else {
      el.pptScrollView.hidden = true;
      el.pptPagedView.hidden = false;
      const currentSlide = slide || state.slidesList[0];
      const imgUrl = currentSlide.image_url || `/api/v1/files/${currentSlide.image_path}`;
      if (el.pptImg.getAttribute("src") !== imgUrl) {
        el.pptImg.src = imgUrl;
      }
      el.pptImg.hidden = false;
      el.pptImg.alt = `第 ${currentSlide.page_index} 页讲义内容`;
      if (currentSlide.width_px && currentSlide.height_px) {
        el.pptPagedFrame.style.aspectRatio = `${currentSlide.width_px} / ${currentSlide.height_px}`;
      } else {
        el.pptPagedFrame.style.aspectRatio = "";
      }
      positionHighlightBox(el.pptPagedHighlight, state.activeHighlightBbox);

      const posIdx = state.slidesList.findIndex((s) => s.page_index === currentSlide.page_index);
      el.slidePagedCounter.textContent = `P${currentSlide.page_index} / ${totalSlides}`;
      el.slidePrevBtn.disabled = posIdx <= 0;
      el.slideNextBtn.disabled = posIdx < 0 || posIdx >= totalSlides - 1;
    }
  }

  function extractSteps(node, actionsList) {
    const rawActions = (actionsList || node.actions_json || []).filter(
      (a) => a.type !== "checkpoint_pause"
    );
    const ordered = [...rawActions].sort((a, b) => a.sequence - b.sequence);
    const steps = [];

    let currentSlidePage = node.slide_page_index;
    let currentHighlight = null;
    let pendingDraws = [];
    let pendingVerifies = [];

    ordered.forEach((act, idx) => {
      if (act.type === "ppt_focus") {
        currentSlidePage = act.payload.page_index || currentSlidePage;
        currentHighlight = act.payload.highlight_bbox || null;
      } else if (act.type === "whiteboard_draw") {
        pendingDraws.push({ payload: act.payload, sourceType: act.source_type });
      } else if (act.type === "verify_badge") {
        pendingVerifies.push(act.payload);
      } else if (act.type === "speak") {
        steps.push({
          actionIndex: idx,
          text: act.payload.text || "",
          audioUrl: act.payload.audio_url || null,
          durationMs: act.payload.duration_ms || 0,
          wordTimings: act.payload.word_timings || [],
          sourceType: act.source_type || node.source_type,
          teacherAudioRef: act.teacher_audio_ref || null,
          slidePage: currentSlidePage,
          highlightBbox: currentHighlight,
          drawActions: [...pendingDraws],
          verifyItems: [...pendingVerifies],
        });
        pendingDraws = [];
        pendingVerifies = [];
      }
    });

    if (steps.length === 0) {
      steps.push({
        actionIndex: 0,
        text: node.title || "",
        audioUrl: null,
        durationMs: 2500,
        wordTimings: [],
        sourceType: node.source_type,
        teacherAudioRef:
          node.teacher_audio_start_ms != null && node.teacher_audio_end_ms != null
            ? { start_ms: node.teacher_audio_start_ms, end_ms: node.teacher_audio_end_ms }
            : null,
        slidePage: currentSlidePage,
        highlightBbox: currentHighlight,
        drawActions: pendingDraws,
        verifyItems: pendingVerifies,
      });
    } else if (pendingDraws.length > 0 || pendingVerifies.length > 0) {
      const last = steps[steps.length - 1];
      last.drawActions.push(...pendingDraws);
      last.verifyItems.push(...pendingVerifies);
    }

    return steps;
  }

  async function ensureSessionAt(startNodeIndex) {
    if (!state.lessonDetail || state.lessonDetail.status !== "ready" || state.nodes.length === 0) {
      return null;
    }
    const resp = await fetch(`/api/v1/lessons/${state.lessonDetail.id}/sessions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: "continuous", start_node_index: startNodeIndex }),
    });
    if (!resp.ok) return null;
    const session = await resp.json();
    state.sessionId = session.id;
    state.highestFetchedNodeIdx = startNodeIndex - 1;
    return session.id;
  }

  async function getNodeActions(nodeIdx) {
    if (state.nodeCache.has(nodeIdx)) {
      return state.nodeCache.get(nodeIdx);
    }
    const node = state.nodes[nodeIdx];
    if (!node) return [];

    try {
      if (!state.sessionId || nodeIdx !== state.highestFetchedNodeIdx + 1) {
        state.nodeCache.clear();
        await ensureSessionAt(nodeIdx);
      }
      if (state.sessionId && nodeIdx === state.highestFetchedNodeIdx + 1) {
        const resp = await fetch(`/api/v1/sessions/${state.sessionId}/next`, { method: "POST" });
        if (resp.ok) {
          const data = await resp.json();
          const actions = Array.isArray(data.actions) ? data.actions : node.actions_json || [];
          state.nodeCache.set(nodeIdx, actions);
          state.highestFetchedNodeIdx = nodeIdx;
          return actions;
        }
      }
    } catch (_err) {
      // 回退到脚本静态动作
    }
    const fallback = node.actions_json || [];
    state.nodeCache.set(nodeIdx, fallback);
    return fallback;
  }

  function buildAlignedSubtitleTokens(text, wordTimings, fallbackDurationMs) {
    const rawText = String(text || "");
    if (!rawText) return [];

    if (Array.isArray(wordTimings) && wordTimings.length > 0) {
      const joined = wordTimings.map((w) => String(w.text || "")).join("");
      // 若词边界本身已保留标点，直接使用；否则映射回原文以保留完整标点符号。
      if (joined === rawText) {
        return wordTimings.map((wt) => ({
          text: wt.text,
          start: wt.offset_ms || 0,
          end: (wt.offset_ms || 0) + Math.max(40, wt.duration_ms || 120),
        }));
      }

      const aligned = [];
      let cursor = 0;
      let prevEnd = 0;
      for (const wt of wordTimings) {
        const piece = String(wt.text || "");
        if (!piece) continue;
        const found = rawText.indexOf(piece, cursor);
        const start = wt.offset_ms || prevEnd;
        const end = start + Math.max(40, wt.duration_ms || 120);
        if (found > cursor) {
          aligned.push({
            text: rawText.slice(cursor, found),
            start: prevEnd,
            end: Math.max(prevEnd + 20, start),
          });
        }
        if (found >= 0) {
          aligned.push({ text: piece, start, end });
          cursor = found + piece.length;
        } else {
          aligned.push({ text: piece, start, end });
        }
        prevEnd = Math.max(prevEnd, end);
      }
      if (cursor < rawText.length) {
        aligned.push({
          text: rawText.slice(cursor),
          start: prevEnd,
          end: Math.max(prevEnd + 80, fallbackDurationMs || prevEnd + 120),
        });
      }
      if (aligned.length > 0) return aligned;
    }

    const totalMs = Math.max(1800, fallbackDurationMs || rawText.length * 210);
    const parts = rawText.match(/[A-Za-z0-9_./+-]+|[\u4e00-\u9fff]{1,2}|[^\s]/g) || [rawText];
    const per = totalMs / Math.max(1, parts.length);
    return parts.map((tok, idx) => ({
      text: tok,
      start: Math.round(idx * per),
      end: Math.round((idx + 1) * per),
    }));
  }

  function renderSubtitleTokens(text, wordTimings, fallbackDurationMs) {
    el.subtitle.textContent = "";
    const items = buildAlignedSubtitleTokens(text, wordTimings, fallbackDurationMs);
    if (items.length === 0) {
      el.subtitle.textContent = text || "";
      return [];
    }
    const spans = [];
    items.forEach((it) => {
      const span = document.createElement("span");
      span.className = "word-token";
      span.textContent = it.text;
      el.subtitle.appendChild(span);
      spans.push({ span, start: it.start, end: it.end });
    });
    return spans;
  }

  function scheduleAutoplayAdvance(delayMs, isBranch) {
    if (!state.autoplay || state.paused || state.inBranchQa || isBranch) return;
    if (state.autoTimer !== null) clearTimeout(state.autoTimer);
    state.autoTimer = setTimeout(() => {
      state.autoTimer = null;
      if (state.autoplay && !state.paused && !state.inBranchQa) {
        stepForward();
      }
    }, delayMs);
  }

  function finishCurrentPlayback() {
    const pb = state.playback;
    if (pb.finished) return;
    pb.finished = true;
    pb.active = false;
    pb.elapsedMs = pb.durationMs;
    if (state.wordAnimId !== null) {
      cancelAnimationFrame(state.wordAnimId);
      state.wordAnimId = null;
    }
    pb.tokens.forEach((t) => {
      t.span.classList.add("spoken");
      t.span.classList.remove("active");
    });
    board.setSpeechSyncProgress(1);
    board.finalizeSpeechSync();
    scheduleAutoplayAdvance(350, pb.isBranch);
  }

  function startPlaybackClockLoop() {
    if (state.wordAnimId !== null) {
      cancelAnimationFrame(state.wordAnimId);
      state.wordAnimId = null;
    }

    const tick = () => {
      const pb = state.playback;
      if (!pb.active || pb.paused || pb.finished) {
        state.wordAnimId = null;
        return;
      }

      let elapsed = pb.elapsedMs;
      if (pb.mode === "audio" && el.ttsAudio) {
        if (Number.isFinite(el.ttsAudio.duration) && el.ttsAudio.duration > 0) {
          pb.durationMs = Math.max(400, Math.round(el.ttsAudio.duration * 1000));
        }
        elapsed = Math.max(0, (el.ttsAudio.currentTime || 0) * 1000);
        pb.elapsedMs = elapsed;
      } else {
        elapsed = pb.elapsedMs + Math.max(0, performance.now() - pb.startedAtPerf);
      }

      const ratio = Math.min(1, Math.max(0, elapsed / Math.max(400, pb.durationMs)));
      pb.tokens.forEach((tok) => {
        tok.span.classList.toggle("spoken", elapsed >= tok.end);
        tok.span.classList.toggle("active", elapsed >= tok.start && elapsed < tok.end);
      });
      board.setSpeechSyncProgress(ratio);

      if (pb.mode === "virtual" && elapsed >= pb.durationMs) {
        finishCurrentPlayback();
        return;
      }
      state.wordAnimId = requestAnimationFrame(tick);
    };

    state.wordAnimId = requestAnimationFrame(tick);
  }

  function switchPlaybackToVirtual(elapsedMs) {
    const pb = state.playback;
    pb.mode = "virtual";
    pb.elapsedMs = Math.max(0, elapsedMs || 0);
    pb.startedAtPerf = performance.now();
    if (pb.active && !pb.paused && !pb.finished) {
      startPlaybackClockLoop();
    }
  }

  function playStepVoiceAndSchedule(step, isBranch = false) {
    clearTimersAndAudio(true);
    state.paused = false;
    syncPauseButtonsUi();

    const estDuration = Math.max(2200, step.durationMs || (step.text || "").length * 210);
    const tokens = renderSubtitleTokens(step.text, step.wordTimings, estDuration);

    const pb = state.playback;
    pb.step = step;
    pb.tokens = tokens;
    pb.durationMs = estDuration;
    pb.elapsedMs = 0;
    pb.startedAtPerf = performance.now();
    pb.isBranch = Boolean(isBranch);
    pb.active = true;
    pb.paused = false;
    pb.finished = false;

    board.setSpeechSyncProgress(0);

    if (state.voiceEnabled && step.audioUrl && el.ttsAudio) {
      pb.mode = "audio";
      el.ttsAudio.src = step.audioUrl;
      el.ttsAudio.currentTime = 0;
      el.ttsAudio.onloadedmetadata = () => {
        if (Number.isFinite(el.ttsAudio.duration) && el.ttsAudio.duration > 0) {
          pb.durationMs = Math.max(400, Math.round(el.ttsAudio.duration * 1000));
        }
      };
      el.ttsAudio.onended = () => {
        finishCurrentPlayback();
      };
      el.ttsAudio.onerror = () => {
        switchPlaybackToVirtual(pb.elapsedMs);
      };
      startPlaybackClockLoop();
      const p = el.ttsAudio.play();
      if (p && typeof p.catch === "function") {
        p.catch(() => {
          setStatus("浏览器拦截了首次自动发声，已按语速同步字幕与板书；点击页面任意按键即可恢复发声。", false);
          switchPlaybackToVirtual(pb.elapsedMs);
        });
      }
      return;
    }

    if (
      state.voiceEnabled &&
      !step.audioUrl &&
      global.speechSynthesis &&
      typeof global.SpeechSynthesisUtterance === "function" &&
      step.text
    ) {
      pb.mode = "virtual";
      pb.startedAtPerf = performance.now();
      const utter = new global.SpeechSynthesisUtterance(step.text);
      utter.lang = "zh-CN";
      utter.onend = () => {
        finishCurrentPlayback();
      };
      utter.onerror = () => {
        // 保持虚拟时钟继续完成同步
      };
      startPlaybackClockLoop();
      try {
        global.speechSynthesis.speak(utter);
        return;
      } catch (_err) {
        // fallback to virtual clock
      }
    }

    pb.mode = "virtual";
    pb.startedAtPerf = performance.now();
    startPlaybackClockLoop();
  }

  async function syncBoardToCurrentStep(currentActions) {
    const prev = state.lastBoardCursor;
    const isSequentialNext =
      prev &&
      ((state.nodeIdx === prev.nodeIdx && state.stepIdx === prev.stepIdx + 1) ||
        (state.nodeIdx === prev.nodeIdx + 1 && state.stepIdx === 0));

    if (isSequentialNext) {
      board.finalizeSpeechSync();
      const node = state.nodes[state.nodeIdx];
      const actions =
        currentActions || state.nodeCache.get(state.nodeIdx) || (node && node.actions_json) || [];
      const steps = extractSteps(node, actions);
      const step = steps[state.stepIdx];
      const sheetKey = `node_${node.node_index}`;
      const isTeacher = node.source_type === "teacher_original";
      const verifySummary = (step.verifyItems || [])
        .map((v) => `${v.tool.toUpperCase()}: ${v.summary}`)
        .join("；");

      if (step.drawActions.length > 0) {
        step.drawActions.forEach((d, idx) => {
          board.applyWhiteboardDraw(sheetKey, `${node.node_index + 1}. ${node.title}`, d.payload, {
            isTeacher,
            isBranch: false,
            slotIndex: state.stepIdx + idx,
            instant: false,
            syncToSpeech: true,
            verifySummary,
          });
        });
        board.commitSpeechSyncBatch();
      } else {
        board.ensureSheet(sheetKey, `${node.node_index + 1}. ${node.title}`, {
          isBranch: false,
          verifySummary,
        });
        board.scrollToSheet(sheetKey);
      }
      if (verifySummary) board.setSheetVerify(sheetKey, verifySummary);
    } else {
      board.clearAiForTimeline();
      for (let nIdx = 0; nIdx <= state.nodeIdx; nIdx += 1) {
        const node = state.nodes[nIdx];
        // 历史节点仅做只读回放，绝不触发 getNodeActions() 覆盖当前 sessionId
        const actions =
          nIdx === state.nodeIdx
            ? currentActions || state.nodeCache.get(nIdx) || (node && node.actions_json) || []
            : state.nodeCache.get(nIdx) || (node && node.actions_json) || [];
        const steps = extractSteps(node, actions);
        const maxStep = nIdx === state.nodeIdx ? state.stepIdx : steps.length - 1;
        const sheetKey = `node_${node.node_index}`;
        const isTeacher = node.source_type === "teacher_original";

        let nodeVerify = [];
        for (let sIdx = 0; sIdx <= maxStep; sIdx += 1) {
          const st = steps[sIdx];
          nodeVerify = nodeVerify.concat(st.verifyItems || []);
          const isTargetCurrent = nIdx === state.nodeIdx && sIdx === state.stepIdx;
          if (st.drawActions.length > 0) {
            st.drawActions.forEach((d, dIdx) => {
              board.applyWhiteboardDraw(sheetKey, `${node.node_index + 1}. ${node.title}`, d.payload, {
                isTeacher,
                isBranch: false,
                slotIndex: sIdx + dIdx,
                instant: !isTargetCurrent,
                syncToSpeech: isTargetCurrent,
                suppressScroll: !isTargetCurrent,
              });
            });
          }
        }
        const vSummary = nodeVerify.map((v) => `${v.tool.toUpperCase()}: ${v.summary}`).join("；");
        board.ensureSheet(sheetKey, `${node.node_index + 1}. ${node.title}`, {
          isBranch: false,
          verifySummary: vSummary,
        });
        if (nIdx === state.nodeIdx) {
          board.scrollToSheet(sheetKey);
        }
      }
      board.commitSpeechSyncBatch();
      board.finalizeTimelineSync();
    }

    state.lastBoardCursor = { nodeIdx: state.nodeIdx, stepIdx: state.stepIdx };
    el.boardSheetBadge.textContent = `板书区 ${board.sheets.length}`;
  }

  function renderNodeRail() {
    el.nodeRail.textContent = "";
    state.nodes.forEach((node, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "node-chip" + (idx === state.nodeIdx ? " active" : "");
      const tag = node.source_type === "teacher_original" ? "原讲" : "延续";
      btn.textContent = `${idx + 1}. ${tag}`;
      btn.title = node.title;
      btn.addEventListener("click", () => {
        if (state.inBranchQa) return;
        stopAutoplay();
        state.nodeIdx = idx;
        state.stepIdx = 0;
        renderCurrent();
      });
      el.nodeRail.appendChild(btn);
    });
  }

  async function renderCurrent() {
    const node = state.nodes[state.nodeIdx];
    if (!node) {
      el.subtitle.textContent = "当前课堂尚无已重建的教学脚本。";
      return;
    }
    const actions = await getNodeActions(state.nodeIdx);
    const steps = extractSteps(node, actions);
    if (state.stepIdx >= steps.length) state.stepIdx = steps.length - 1;
    const step = steps[state.stepIdx];
    const isTeacher = step.sourceType === "teacher_original";

    el.trackBadge.textContent = isTeacher ? "老师原讲" : "AI 助教延续";
    el.trackBadge.className = "pill-badge " + (isTeacher ? "teacher" : "expansion");
    el.progress.textContent = `第 ${state.nodeIdx + 1}/${state.nodes.length} 节 · 步 ${state.stepIdx + 1}/${steps.length}`;
    el.boardMeta.textContent = isTeacher ? "白粉笔 · 原课堂板书" : "浅蓝粉笔 · AI 推导板书";

    const hasVerified = (step.verifyItems || []).some(
      (v) => v.status === "verified" || v.status === "corrected"
    );
    el.verifyPill.hidden = !hasVerified;

    if (step.teacherAudioRef) {
      el.audioRefBadge.hidden = false;
      el.audioRefBadge.textContent = `原声区间 ${formatMs(step.teacherAudioRef.start_ms)}–${formatMs(step.teacherAudioRef.end_ms)}`;
      el.audioRefBadge.dataset.startMs = String(step.teacherAudioRef.start_ms);
      el.audioRefBadge.dataset.endMs = String(step.teacherAudioRef.end_ms);
    } else {
      el.audioRefBadge.hidden = true;
    }

    state.activeSlidePage = step.slidePage || node.slide_page_index || null;
    state.activeHighlightBbox = step.highlightBbox || null;
    renderSlidePane();

    await syncBoardToCurrentStep(actions);
    playStepVoiceAndSchedule(step, false);

    el.stepDots.textContent = "";
    steps.forEach((_s, idx) => {
      const dot = document.createElement("button");
      dot.type = "button";
      dot.className = "step-dot";
      dot.setAttribute("aria-label", `跳至本节第 ${idx + 1} 步`);
      if (idx === state.stepIdx) dot.setAttribute("aria-current", "step");
      dot.addEventListener("click", () => {
        if (state.inBranchQa) return;
        stopAutoplay();
        state.stepIdx = idx;
        renderCurrent();
      });
      el.stepDots.appendChild(dot);
    });

    const atStart = state.nodeIdx === 0 && state.stepIdx === 0;
    const atEnd = state.nodeIdx === state.nodes.length - 1 && state.stepIdx === steps.length - 1;
    el.prevBtn.disabled = atStart || state.inBranchQa;
    el.nextBtn.disabled = atEnd || state.inBranchQa;
    renderNodeRail();
  }

  async function stepForward() {
    if (state.inBranchQa) return false;
    const node = state.nodes[state.nodeIdx];
    if (!node) return false;
    const actions = await getNodeActions(state.nodeIdx);
    const steps = extractSteps(node, actions);
    if (state.stepIdx + 1 < steps.length) {
      state.stepIdx += 1;
      await renderCurrent();
      return true;
    }
    if (state.nodeIdx + 1 < state.nodes.length) {
      state.nodeIdx += 1;
      state.stepIdx = 0;
      await renderCurrent();
      return true;
    }
    stopAutoplay();
    return false;
  }

  async function stepBackward() {
    if (state.inBranchQa) return;
    if (state.stepIdx > 0) {
      state.stepIdx -= 1;
      await renderCurrent();
      return;
    }
    if (state.nodeIdx > 0) {
      state.nodeIdx -= 1;
      const actions = await getNodeActions(state.nodeIdx);
      const prevSteps = extractSteps(state.nodes[state.nodeIdx], actions);
      state.stepIdx = Math.max(0, prevSteps.length - 1);
      await renderCurrent();
    }
  }

  function stopAutoplay() {
    state.autoplay = false;
    state.paused = false;
    clearTimersAndAudio(true);
    el.autoplayBtn.setAttribute("aria-pressed", "false");
    el.autoplayBtn.textContent = "自动授课";
    syncPauseButtonsUi();
  }

  function toggleAutoplay() {
    if (state.inBranchQa) return;
    if (state.autoplay) {
      stopAutoplay();
      return;
    }
    state.autoplay = true;
    state.paused = false;
    el.autoplayBtn.setAttribute("aria-pressed", "true");
    el.autoplayBtn.textContent = "授课中...";
    syncPauseButtonsUi();
    if (state.playback.active && !state.playback.finished) {
      if (state.playback.paused) {
        togglePause();
      }
      return;
    }
    renderCurrent();
  }

  function togglePause() {
    const pb = state.playback;
    if (!state.paused) {
      state.paused = true;
      pb.paused = true;
      if (state.autoTimer !== null) {
        clearTimeout(state.autoTimer);
        state.autoTimer = null;
      }
      if (state.wordAnimId !== null) {
        cancelAnimationFrame(state.wordAnimId);
        state.wordAnimId = null;
      }
      if (pb.mode === "audio" && el.ttsAudio) {
        pb.elapsedMs = Math.max(0, (el.ttsAudio.currentTime || 0) * 1000);
        el.ttsAudio.pause();
      } else if (pb.active && !pb.finished) {
        pb.elapsedMs = Math.min(
          pb.durationMs,
          pb.elapsedMs + Math.max(0, performance.now() - pb.startedAtPerf)
        );
      }
      if (global.speechSynthesis && typeof global.speechSynthesis.pause === "function") {
        try {
          global.speechSynthesis.pause();
        } catch (_e) {
          // ignore
        }
      }
      board.haltAiAnimation(false);
      syncPauseButtonsUi();
      setStatus("已暂停老师讲话与板书书写，可自由思考/画图，随时点击「继续讲课」。", false);
      return;
    }

    state.paused = false;
    pb.paused = false;
    syncPauseButtonsUi();
    setStatus("");

    if (pb.active && !pb.finished) {
      if (state.voiceEnabled && pb.step && pb.step.audioUrl && el.ttsAudio) {
        pb.mode = "audio";
        if (el.ttsAudio.getAttribute("src") !== pb.step.audioUrl) {
          el.ttsAudio.src = pb.step.audioUrl;
        }
        try {
          el.ttsAudio.currentTime = Math.max(0, pb.elapsedMs / 1000);
        } catch (_e) {
          // ignore seek failure before metadata
        }
        el.ttsAudio.onended = () => finishCurrentPlayback();
        startPlaybackClockLoop();
        const p = el.ttsAudio.play();
        if (p && typeof p.catch === "function") {
          p.catch(() => switchPlaybackToVirtual(pb.elapsedMs));
        }
      } else {
        if (global.speechSynthesis && typeof global.speechSynthesis.resume === "function") {
          try {
            global.speechSynthesis.resume();
          } catch (_e) {
            // ignore
          }
        }
        switchPlaybackToVirtual(pb.elapsedMs);
      }
      return;
    }

    if (pb.finished && state.autoplay && !state.inBranchQa) {
      stepForward();
    } else if (!state.inBranchQa && !pb.active) {
      renderCurrent();
    }
  }

  async function getCurrentContextPayload() {
    const node = state.nodes[state.nodeIdx];
    const actions = node ? await getNodeActions(state.nodeIdx) : [];
    const steps = node ? extractSteps(node, actions) : [];
    const step = steps[state.stepIdx] || { actionIndex: 0, slidePage: node ? node.slide_page_index : null };
    const studentSummary = board.summarizeStudentCanvas();
    const wbContext = [node ? `当前主线：${node.title}` : "", studentSummary].filter(Boolean).join("；");

    return {
      current_slide_page: state.activeSlidePage || step.slidePage || null,
      action_index: step.actionIndex || 0,
      whiteboard_context: wbContext || null,
    };
  }

  async function haltForInterrupt() {
    stopAutoplay();
    board.haltAiAnimation(false);
    setStatus("");

    if (!state.inBranchQa && state.nodeIdx !== state.highestFetchedNodeIdx) {
      await ensureSessionAt(state.nodeIdx);
      if (state.sessionId) {
        try {
          const resp = await fetch(`/api/v1/sessions/${state.sessionId}/next`, { method: "POST" });
          if (resp.ok) {
            const data = await resp.json();
            state.nodeCache.set(state.nodeIdx, data.actions || []);
            state.highestFetchedNodeIdx = state.nodeIdx;
          }
        } catch (_err) {
          // ignore sync failure
        }
      }
    }
  }

  async function handleBranchResponse(data) {
    state.inBranchQa = true;
    state.branchTurn += 1;
    el.branchPill.hidden = false;
    el.resumeMainlineBtn.hidden = false;
    el.prevBtn.disabled = true;
    el.nextBtn.disabled = true;

    const actions = Array.isArray(data.actions) ? data.actions : [];
    const sheetKey = `branch_${state.branchTurn}`;
    let speakStep = null;
    let drawSlot = 0;

    for (const act of actions) {
      if (act.type === "speak") {
        speakStep = {
          text: act.payload.text || data.answer_text || "",
          audioUrl: act.payload.audio_url || null,
          durationMs: act.payload.duration_ms || 3000,
          wordTimings: act.payload.word_timings || [],
        };
      } else if (act.type === "whiteboard_draw") {
        board.applyWhiteboardDraw(sheetKey, `支线答疑 #${state.branchTurn}`, act.payload, {
          isTeacher: false,
          isBranch: true,
          slotIndex: drawSlot,
          instant: false,
          syncToSpeech: true,
        });
        drawSlot += 1;
      }
    }

    board.commitSpeechSyncBatch();
    if (speakStep) {
      playStepVoiceAndSchedule(speakStep, true);
    } else if (data.answer_text) {
      playStepVoiceAndSchedule({ text: data.answer_text, wordTimings: [], durationMs: 3000 }, true);
    }
    el.boardSheetBadge.textContent = `板书区 ${board.sheets.length}`;
  }

  async function submitTextInterrupt(rawQuestion) {
    const question = (rawQuestion || "").trim();
    if (!question) return;
    if (!state.sessionId) {
      await ensureSessionAt(state.nodeIdx);
    }
    if (!state.sessionId) {
      setStatus("请先加载已就绪的课堂脚本再提问。", true);
      return;
    }

    await haltForInterrupt();
    const ctx = await getCurrentContextPayload();
    const payload = {
      question,
      current_slide_page: ctx.current_slide_page,
      whiteboard_context: ctx.whiteboard_context,
      action_index: ctx.action_index,
      allow_board_draw: true,
      student_strokes: board.exportStudentStrokes(),
    };

    try {
      el.sendInterruptBtn.disabled = true;
      setStatus("AI 助教正在结合黑板笔迹思考回答...", false);
      const resp = await fetch(`/api/v1/sessions/${state.sessionId}/interrupt`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!resp.ok) {
        const errBody = await resp.json().catch(() => ({}));
        setStatus(errBody.detail || `答疑请求失败 (HTTP ${resp.status})`, true);
        return;
      }
      const data = await resp.json();
      el.interruptInput.value = "";
      setStatus("已进入支线答疑，点击「继续主线」可回到原课堂进度。", false);
      await handleBranchResponse(data);
    } catch (_err) {
      setStatus("网络请求失败，请检查服务是否运行。", true);
    } finally {
      el.sendInterruptBtn.disabled = false;
    }
  }

  function encodeWav16kMono(samples, sampleRate) {
    const targetRate = 16000;
    const ratio = sampleRate / targetRate;
    const outLen = Math.max(1, Math.round(samples.length / ratio));
    const resampled = new Int16Array(outLen);
    for (let i = 0; i < outLen; i += 1) {
      const srcIdx = Math.min(samples.length - 1, Math.floor(i * ratio));
      const s = Math.max(-1, Math.min(1, samples[srcIdx]));
      resampled[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }

    const buffer = new ArrayBuffer(44 + resampled.length * 2);
    const view = new DataView(buffer);
    const writeStr = (offset, str) => {
      for (let i = 0; i < str.length; i += 1) {
        view.setUint8(offset + i, str.charCodeAt(i));
      }
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + resampled.length * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, targetRate, true);
    view.setUint32(28, targetRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, resampled.length * 2, true);
    for (let i = 0; i < resampled.length; i += 1) {
      view.setInt16(44 + i * 2, resampled[i], true);
    }
    return new Blob([buffer], { type: "audio/wav" });
  }

  function resetVoiceUi() {
    state.isRecordingSpeech = false;
    state.isRecordingWav = false;
    el.voiceInterruptBtn.setAttribute("aria-pressed", "false");
    el.voiceInterruptBtn.textContent = "语音打断";
    el.voiceStatusBadge.hidden = true;
  }

  async function startWavRecording() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setStatus("当前浏览器不支持麦克风录音，请使用文字提问。", true);
      resetVoiceUi();
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const AudioCtx = global.AudioContext || global.webkitAudioContext;
      const audioCtx = new AudioCtx();
      const source = audioCtx.createMediaStreamSource(stream);
      const processor = audioCtx.createScriptProcessor(4096, 1, 1);
      const chunks = [];
      processor.onaudioprocess = (e) => {
        chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
      };
      source.connect(processor);
      processor.connect(audioCtx.destination);

      state.wavRecorder = { stream, audioCtx, source, processor, chunks };
      state.isRecordingWav = true;
      el.voiceInterruptBtn.setAttribute("aria-pressed", "true");
      el.voiceInterruptBtn.textContent = "完成语音提问";
      el.voiceStatusBadge.hidden = false;
      el.voiceStatusBadge.textContent = "正在录音（16kHz WAV）...";
      setStatus("请直接说出你的问题，说完后再次点击「完成语音提问」。", false);
    } catch (err) {
      resetVoiceUi();
      if (err && err.name === "NotAllowedError") {
        setStatus("麦克风权限被拒绝，请在浏览器地址栏允许麦克风权限或改用文字提问。", true);
      } else {
        setStatus("无法启动麦克风录音，请改用文字输入提问。", true);
      }
    }
  }

  async function stopAndUploadWavRecording() {
    const rec = state.wavRecorder;
    state.wavRecorder = null;
    resetVoiceUi();
    if (!rec) return;

    try {
      rec.processor.disconnect();
      rec.source.disconnect();
      rec.stream.getTracks().forEach((t) => t.stop());
      const sampleRate = rec.audioCtx.sampleRate || 16000;
      await rec.audioCtx.close();

      const totalLen = rec.chunks.reduce((acc, c) => acc + c.length, 0);
      const merged = new Float32Array(totalLen);
      let offset = 0;
      for (const c of rec.chunks) {
        merged.set(c, offset);
        offset += c.length;
      }
      const wavBlob = encodeWav16kMono(merged, sampleRate);

      if (!state.sessionId) await ensureSessionAt(state.nodeIdx);
      if (!state.sessionId) {
        setStatus("当前会话未就绪，无法提交语音提问。", true);
        return;
      }

      const ctx = await getCurrentContextPayload();
      const form = new FormData();
      form.append("file", wavBlob, "voice_interrupt.wav");
      if (ctx.current_slide_page != null) form.append("current_slide_page", String(ctx.current_slide_page));
      if (ctx.action_index != null) form.append("action_index", String(ctx.action_index));
      if (ctx.whiteboard_context) form.append("whiteboard_context", ctx.whiteboard_context);
      form.append("allow_board_draw", "true");
      form.append("student_strokes_json", JSON.stringify(board.exportStudentStrokes()));

      setStatus("正在识别你的语音提问并生成回答...", false);
      const resp = await fetch(`/api/v1/sessions/${state.sessionId}/interrupt-voice`, {
        method: "POST",
        body: form,
      });
      if (!resp.ok) {
        const errBody = await resp.json().catch(() => ({}));
        if (resp.status === 413) {
          setStatus("录音文件过大，请简短提问后重试。", true);
        } else if (resp.status === 415 || resp.status === 422) {
          setStatus(errBody.detail || "未识别到清晰语音内容，请靠近麦克风重试。", true);
        } else if (resp.status === 502) {
          setStatus(errBody.detail || "语音识别服务暂不可用，请改用文字提问。", true);
        } else {
          setStatus(errBody.detail || `语音打断失败 (HTTP ${resp.status})`, true);
        }
        return;
      }
      const data = await resp.json();
      setStatus("语音提问已作答，点击「继续主线」可回到原课堂进度。", false);
      await handleBranchResponse(data);
    } catch (_err) {
      setStatus("上传语音提问失败，请重试或改用文字提问。", true);
    }
  }

  async function toggleVoiceInterrupt() {
    if (state.isRecordingWav) {
      await stopAndUploadWavRecording();
      return;
    }
    if (state.isRecordingSpeech && state.recognition) {
      state.recognition.stop();
      resetVoiceUi();
      return;
    }

    await haltForInterrupt();

    const SpeechRec = global.SpeechRecognition || global.webkitSpeechRecognition;
    if (SpeechRec && !state.speechFallbackUnsupported) {
      try {
        const rec = new SpeechRec();
        rec.lang = "zh-CN";
        rec.interimResults = true;
        rec.maxAlternatives = 1;
        state.recognition = rec;
        state.isRecordingSpeech = true;
        el.voiceInterruptBtn.setAttribute("aria-pressed", "true");
        el.voiceInterruptBtn.textContent = "停止识别";
        el.voiceStatusBadge.hidden = false;
        el.voiceStatusBadge.textContent = "正在聆听语音...";

        let finalTranscript = "";
        let errored = false;
        rec.onresult = (event) => {
          let interim = "";
          for (let i = event.resultIndex; i < event.results.length; i += 1) {
            const res = event.results[i];
            if (res.isFinal) {
              finalTranscript += res[0].transcript;
            } else {
              interim += res[0].transcript;
            }
          }
          el.interruptInput.value = (finalTranscript || interim).trim();
        };
        rec.onerror = (evt) => {
          errored = true;
          const code = evt && evt.error;
          resetVoiceUi();
          if (code === "not-allowed") {
            setStatus("麦克风权限被拒绝，请允许权限或直接输入文字提问。", true);
            return;
          }
          state.speechFallbackUnsupported = true;
          startWavRecording();
        };
        rec.onend = () => {
          if (errored) return;
          const text = finalTranscript.trim();
          resetVoiceUi();
          if (text) {
            submitTextInterrupt(text);
          }
        };
        rec.start();
        return;
      } catch (_err) {
        state.speechFallbackUnsupported = true;
      }
    }

    await startWavRecording();
  }

  async function resumeMainline() {
    if (!state.sessionId) return;
    clearTimersAndAudio();
    try {
      const resp = await fetch(`/api/v1/sessions/${state.sessionId}/resume`, { method: "POST" });
      if (!resp.ok) {
        const errBody = await resp.json().catch(() => ({}));
        setStatus(errBody.detail || `恢复主线失败 (HTTP ${resp.status})`, true);
        return;
      }
      const data = await resp.json();
      state.inBranchQa = false;
      el.branchPill.hidden = true;
      el.resumeMainlineBtn.hidden = true;

      let resumeNodeIdx = state.nodeIdx;
      let resumeActionIdx = null;
      let resumePage = state.activeSlidePage;
      let transitionText = "OK，我们继续回到主线。";

      for (const act of data.actions || []) {
        if (act.type === "branch_resume") {
          resumeNodeIdx = act.payload.from_node_index ?? resumeNodeIdx;
          resumeActionIdx = act.payload.from_action_index ?? resumeActionIdx;
          transitionText = act.payload.transition_text || transitionText;
        } else if (act.type === "ppt_focus") {
          resumePage = act.payload.page_index || resumePage;
        }
      }

      state.nodeIdx = Math.max(0, Math.min(state.nodes.length - 1, resumeNodeIdx));
      state.highestFetchedNodeIdx = Math.max(state.highestFetchedNodeIdx, state.nodeIdx);
      if (resumeActionIdx !== null && state.nodes[state.nodeIdx]) {
        const nodeActions = state.nodeCache.has(state.nodeIdx)
          ? state.nodeCache.get(state.nodeIdx)
          : await getNodeActions(state.nodeIdx);
        const steps = extractSteps(state.nodes[state.nodeIdx], nodeActions);
        const exactStep = steps.findIndex((s) => s.actionIndex >= resumeActionIdx);
        if (exactStep >= 0) state.stepIdx = exactStep;
      }
      if (resumePage) state.activeSlidePage = resumePage;
      state.lastBoardCursor = null;
      setStatus(transitionText, false);
      await renderCurrent();
    } catch (_err) {
      setStatus("恢复主线时发生网络错误。", true);
    }
  }

  async function loadLesson(lessonId) {
    stopAutoplay();
    state.inBranchQa = false;
    state.branchTurn = 0;
    state.sessionId = null;
    state.nodeCache.clear();
    state.highestFetchedNodeIdx = -1;
    state.lastBoardCursor = null;
    state.userOverrodeViewMode = false;
    el.branchPill.hidden = true;
    el.resumeMainlineBtn.hidden = true;
    setStatus("");

    const [detailResp, scriptResp] = await Promise.all([
      fetch(`/api/v1/lessons/${lessonId}`),
      fetch(`/api/v1/lessons/${lessonId}/script`),
    ]);
    if (!detailResp.ok || !scriptResp.ok) {
      el.subtitle.textContent = "加载课堂数据失败，请确认该课堂已完成对齐和脚本重建。";
      return;
    }

    state.lessonDetail = await detailResp.json();
    state.nodes = await scriptResp.json();
    state.slidesList = [...(state.lessonDetail.slides || [])].sort(
      (a, b) => a.page_index - b.page_index
    );
    state.slidesByIndex = new Map();
    for (const s of state.slidesList) {
      state.slidesByIndex.set(s.page_index, s);
    }

    const layout = inferCoursewareLayout(state.slidesList);
    applyStageOrientation(layout.orientation);
    applyViewMode(layout.viewMode, false);
    buildScrollGallery();

    board.resetAll(false);
    state.nodeIdx = 0;
    state.stepIdx = 0;
    el.title.textContent = state.lessonDetail.title;
    document.title = `${state.lessonDetail.title} · 交互式课堂`;

    if (state.lessonDetail.status === "ready" && state.nodes.length > 0) {
      await ensureSessionAt(0);
    }
    await renderCurrent();
  }

  async function bootstrap() {
    const coursesResp = await fetch("/api/v1/courses");
    const courses = await coursesResp.json();
    const allLessons = [];
    for (const course of courses) {
      const lResp = await fetch(`/api/v1/courses/${course.id}/lessons`);
      const list = await lResp.json();
      for (const item of list) {
        allLessons.push({ ...item, courseTitle: course.title });
      }
    }
    state.lessons = allLessons;
    el.lessonSelect.textContent = "";
    for (const item of allLessons) {
      const opt = document.createElement("option");
      opt.value = item.id;
      opt.textContent = `${item.courseTitle} · ${item.title}`;
      el.lessonSelect.appendChild(opt);
    }

    const params = new URLSearchParams(global.location.search);
    const requestedId = params.get("lesson_id");
    const ready = allLessons.filter((item) => item.status === "ready");
    const chosen =
      allLessons.find((item) => item.id === requestedId) ||
      ready[ready.length - 1] ||
      allLessons[allLessons.length - 1];

    if (!chosen) {
      el.title.textContent = "暂无已导入课堂";
      el.subtitle.textContent = "请先上传课件、照片与课堂录音并完成脚本重建。";
      return;
    }
    el.lessonSelect.value = chosen.id;
    await loadLesson(chosen.id);
  }

  function setupToolbarAndControls() {
    el.lessonSelect.addEventListener("change", () => loadLesson(el.lessonSelect.value));
    el.prevBtn.addEventListener("click", () => {
      stopAutoplay();
      stepBackward();
    });
    el.nextBtn.addEventListener("click", () => {
      stopAutoplay();
      stepForward();
    });
    el.autoplayBtn.addEventListener("click", toggleAutoplay);
    el.pauseBtn.addEventListener("click", togglePause);
    if (el.subtitlePauseBtn) {
      el.subtitlePauseBtn.addEventListener("click", togglePause);
    }
    el.stopBtn.addEventListener("click", () => {
      stopAutoplay();
      board.haltAiAnimation(false);
    });

    el.voiceToggle.addEventListener("click", () => {
      state.voiceEnabled = !state.voiceEnabled;
      el.voiceToggle.setAttribute("aria-pressed", String(state.voiceEnabled));
      el.voiceToggle.textContent = state.voiceEnabled ? "语音播报: 开" : "语音播报: 关";
      const pb = state.playback;
      if (!state.voiceEnabled) {
        if (el.ttsAudio) {
          pb.elapsedMs = Math.max(pb.elapsedMs, (el.ttsAudio.currentTime || 0) * 1000);
          el.ttsAudio.pause();
        }
        if (global.speechSynthesis) global.speechSynthesis.cancel();
        if (pb.active && !pb.finished && !state.paused) {
          switchPlaybackToVirtual(pb.elapsedMs);
        }
      } else if (pb.active && !pb.finished && !state.paused && pb.step && pb.step.audioUrl && el.ttsAudio) {
        const curMs =
          pb.mode === "virtual"
            ? Math.min(pb.durationMs, pb.elapsedMs + Math.max(0, performance.now() - pb.startedAtPerf))
            : pb.elapsedMs;
        pb.mode = "audio";
        pb.elapsedMs = curMs;
        if (el.ttsAudio.getAttribute("src") !== pb.step.audioUrl) {
          el.ttsAudio.src = pb.step.audioUrl;
        }
        try {
          el.ttsAudio.currentTime = Math.max(0, curMs / 1000);
        } catch (_e) {
          // ignore
        }
        el.ttsAudio.onended = () => finishCurrentPlayback();
        startPlaybackClockLoop();
        const p = el.ttsAudio.play();
        if (p && typeof p.catch === "function") {
          p.catch(() => switchPlaybackToVirtual(curMs));
        }
      } else if (!state.paused && !state.inBranchQa && !pb.active) {
        renderCurrent();
      }
    });

    el.viewModePaged.addEventListener("click", () => applyViewMode("paged", true));
    el.viewModeScroll.addEventListener("click", () => applyViewMode("scroll", true));

    el.pptModeBtn.addEventListener("click", () => {
      state.showSlideText = !state.showSlideText;
      el.pptModeBtn.setAttribute("aria-pressed", String(state.showSlideText));
      el.pptModeBtn.textContent = state.showSlideText ? "返回课件视图" : "查看提取文本";
      renderSlidePane();
    });

    el.slidePrevBtn.addEventListener("click", () => {
      const idx = state.slidesList.findIndex((s) => s.page_index === state.activeSlidePage);
      if (idx > 0) {
        state.activeSlidePage = state.slidesList[idx - 1].page_index;
        renderSlidePane();
      }
    });
    el.slideNextBtn.addEventListener("click", () => {
      const idx = state.slidesList.findIndex((s) => s.page_index === state.activeSlidePage);
      if (idx >= 0 && idx < state.slidesList.length - 1) {
        state.activeSlidePage = state.slidesList[idx + 1].page_index;
        renderSlidePane();
      }
    });

    el.pptImg.addEventListener("load", () => {
      const s = state.slidesByIndex.get(state.activeSlidePage);
      if (!s || !s.width_px || !s.height_px) {
        const inferred = el.pptImg.naturalHeight > el.pptImg.naturalWidth ? "portrait" : "landscape";
        el.pptPagedFrame.style.aspectRatio = `${el.pptImg.naturalWidth} / ${el.pptImg.naturalHeight}`;
        applyStageOrientation(inferred);
        if (!state.userOverrodeViewMode && (!s || s.source_format === "unknown") && inferred === "portrait") {
          applyViewMode("scroll", false);
        }
      }
    });

    // 学生黑板工具栏
    const toolBtns = document.querySelectorAll(".tool-btn[data-tool]");
    toolBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        const tool = btn.dataset.tool || "pen";
        board.setTool(tool);
        toolBtns.forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      });
    });

    const colorDots = document.querySelectorAll(".color-dot");
    colorDots.forEach((dot) => {
      dot.addEventListener("click", () => {
        const color = dot.dataset.color || "#f6b94c";
        board.setColor(color);
        el.customColorInput.value = color;
        colorDots.forEach((d) => d.setAttribute("aria-pressed", String(d === dot)));
      });
    });

    el.customColorInput.addEventListener("input", (evt) => {
      board.setColor(evt.target.value);
      colorDots.forEach((d) => d.setAttribute("aria-pressed", "false"));
    });

    el.undoDrawBtn.addEventListener("click", () => board.undo());
    el.clearDrawBtn.addEventListener("click", () => board.clearBoard());

    el.lockAiToggle.addEventListener("click", () => {
      const next = el.lockAiToggle.getAttribute("aria-pressed") !== "true";
      board.setProtectAiStrokes(next);
      el.lockAiToggle.setAttribute("aria-pressed", String(next));
      el.lockAiToggle.textContent = next ? "禁止擦除 AI 板书" : "允许擦除 AI 板书（已解锁）";
    });

    el.audioRefBadge.addEventListener("click", () => {
      if (!state.lessonDetail || !state.lessonDetail.audio_path) {
        setStatus("当前课堂未提供原始录音文件，仅展示时间区间标记。", false);
        return;
      }
      const startSec = Number(el.audioRefBadge.dataset.startMs || 0) / 1000;
      const endSec = Number(el.audioRefBadge.dataset.endMs || 0) / 1000;
      const url = `/api/v1/files/${state.lessonDetail.audio_path}`;
      if (el.ttsAudio) el.ttsAudio.pause();
      el.teacherAudio.src = `${url}#t=${startSec},${endSec}`;
      el.teacherAudio.play().catch(() => {
        setStatus("原声播放受限，请稍后重试。", true);
      });
    });

    el.sendInterruptBtn.addEventListener("click", () => {
      submitTextInterrupt(el.interruptInput.value);
    });
    el.interruptInput.addEventListener("keydown", (evt) => {
      if (evt.key === "Enter") {
        evt.preventDefault();
        submitTextInterrupt(el.interruptInput.value);
      }
    });
    el.voiceInterruptBtn.addEventListener("click", toggleVoiceInterrupt);
    el.resumeMainlineBtn.addEventListener("click", resumeMainline);

    document.addEventListener("keydown", (evt) => {
      if (evt.target && ["INPUT", "TEXTAREA", "SELECT"].includes(evt.target.tagName)) return;
      if (evt.key === "ArrowRight") {
        evt.preventDefault();
        stopAutoplay();
        stepForward();
      } else if (evt.key === "ArrowLeft") {
        evt.preventDefault();
        stopAutoplay();
        stepBackward();
      } else if (evt.key === "Escape") {
        if (state.inBranchQa) {
          resumeMainline();
        } else {
          stopAutoplay();
        }
      } else if (evt.key === " ") {
        evt.preventDefault();
        togglePause();
      }
    });
  }

  setupToolbarAndControls();
  global.addEventListener("load", () => {
    bootstrap();
  });

  global.__previewApp = {
    state,
    board,
    inferCoursewareLayout,
    extractSteps,
    loadLesson,
    renderCurrent,
    resumeMainline,
    togglePause,
    toggleVoiceInterrupt,
    submitTextInterrupt,
    getNodeActions,
    syncBoardToCurrentStep,
  };
})(window);
