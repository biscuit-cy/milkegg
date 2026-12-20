# 09 后端架构、关键技术难点与实测报告

> 读者：成员 4（系统集成 / 测试报告 / 演示脚本）为主，成员 1、成员 3 可参考。
> 作者：成员 2（后端与系统调试）。配套文档：`docs/08_BACKEND_API_CONTRACT.md`（给成员 1 的接口字段契约）。
> 结论先说：**后端在离线 mock 配置下全链路可跑、全量 pytest 0 失败**；唯一未闭环的环节是本机 Windows 应用控制策略拦截“刚编译出的 C 可执行文件”，属于运行环境限制，已在测试里用显式守卫处理并在第 4 节写明。

---

## 0. 一页速览（可直接抄进报告“实现与测试”章节）

| 项目 | 实测结果（2026-12-21，本机） |
| --- | --- |
| 运行环境 | Windows 11 + Python 3.12.16（仓库内 `.venv`），FastAPI + SQLAlchemy 2 async + SQLite |
| 全量测试 | `pytest backend/tests -q` → **97 passed, 5 skipped, 0 failed in 65.99s**（共收集 102 条） |
| 跳过原因 | 3 条：C 代码沙箱被本机应用控制策略拦截（`test_milestone3_reconstruction.py`）；2 条：未放入成员 3 的真实素材目录（`test_r1_ingest_preprocess.py`、`test_real_materials_e2e.py`） |
| 云端可验证子集（对应 `verify-cloud.sh`） | 起 mock 服务检查 `/api/v1/health`（`pipeline_mode=layered`，六个提供方全 `mock`）、`/preview`、`/preview-assets/preview_app.js`、`/api/v1/courses` 全部 200；`test_r7_preview_ui.py + test_milestone1_ingest.py + test_milestone2_alignment.py` → **10 passed in 3.32s** |
| 端到端里程碑测试 | `test_milestone5_e2e.py` → **7 passed in 11.99s**（含播种演示课 + 纯 HTTP 回放：上传→对齐→重建→授课→支线→恢复） |
| 静态检查 | `ruff check .`（backend）→ **All checks passed!** |
| 演示数据 | `python -m scripts.seed_demo` 幂等：两门演示课（高数 / 编程），重复执行不产生重复课程 |
| 配置模板 | 仓库根 `.env.example` 87 行，覆盖全部提供方开关与沙箱参数；**不含任何真实密钥**（无 `sk-` 字面量） |
| 已知环境限制 | 编译出的 exe 被本机“应用控制策略”拦截 → `CodeResult.status="runner_error"`（徽章归一为 `warning`），见第 4 节 |

---

## 1. 后端架构

### 1.1 分层与目录（`backend/app`）

| 目录 | 职责 |
| --- | --- |
| `api/v1/routes.py` | 健康检查、课程/课堂 CRUD、预演页 `/preview` 与静态资源 |
| `api/v1/ingest.py` | 课件/录音/板书上传、逐字稿、困惑打点（multipart + 原子批量） |
| `api/v1/alignment.py` | 三段式对齐 `/align`、对齐列表与人工纠偏 |
| `api/v1/reconstruction.py` | 双轨脚本重建 `/reconstruct` |
| `api/v1/teaching.py` | 会话（开课/推进/支线/恢复/作答/切换模式）、薄弱点 |
| `schemas/*.py` | Pydantic v2 契约层（`actions.py` 是教学动作协议，全部 `extra="forbid"`） |
| `services/ingest/*` | 文件落盘、图片预处理、录音分轨合并、`lesson_ingest_lock` 串行化 |
| `services/alignment/engine.py` | 对齐引擎（锚点 → 单调 DP → VLM 兜底 → 人工纠偏） |
| `services/reconstruction/builder.py` | 重建引擎（多窗口并发 + 确定性校验 + 重试 + 防照搬守卫） |
| `services/teaching/*` | 状态机、支线快照、动作富化（TTS/字幕时间）、画布笔迹转换 |
| `services/memory/weak_points.py` | 薄弱点记忆（按概念聚合） |
| `verifiers/*` | SymPy 数学验算、受限 C/Python 代码沙箱 |
| `providers/*` | 统一模型提供方（mock / openai_compat / gateway / local）+ TTS（edge / qwen） |
| `models/__init__.py` | ORM 模型（含自动补列迁移） |
| `core/*` | 配置（pydantic-settings）、异步会话、日志 |

### 1.2 一次“上课”的完整链路

```
① 建课、上传素材          ② 对齐                      ③ 重建                        ④ 授课
POST /courses            POST /align                  POST /reconstruct              POST /sessions
POST /upload/slides  →   逐字稿窗口 → 课件页打分    →  逐节点 LLM 起草（4 并发）    →  POST /next
POST /upload/audio       → BoardPhoto 关联             →  确定性校验（SymPy / gcc）   →  POST /interrupt → /resume
POST /upload/board-photo  → method ∈ 4 种               → 失败带错误重试（≤4 次）       →  POST /respond / /mode
POST /confusion-markers                                → lesson.status="ready"        →  GET /weak-points
```

各步骤状态迁移都写在 `lesson.status` 上：上传置 `ingesting`，对齐后 `aligned`，重建后 `ready`；前端以 `status == "ready" && script_node_count > 0` 作为“可以开课”的判据（现有 `preview_app.js` 即按此判断）。

---

## 2. 关键技术点与难点

### 2.1 统一教学动作协议：把“讲什么”变成可校验的数据

- 8 种动作（`speak` / `ppt_focus` / `whiteboard_draw` / `code_action` / `verify_badge` / `checkpoint_pause` / `branch_enter` / `branch_resume`）全部是 Pydantic 严格模型（`extra="forbid"`），坐标归一化 0~1，页码从 1、序列从 0。
- `source_type=teacher_original` 的动作必须带 `teacher_audio_ref{start_ms,end_ms}`，把每一句原讲绑定回逐字稿毫秒区间 —— 这是“严格贴合原教师讲解、可溯源”的落点（对应文档里“教学逻辑双轨”的要求）。
- 重建时后端会**自动插入** `ppt_focus` / `verify_badge` / `checkpoint_pause`，前端看到的动作数 ≠ 模型输出数，但同一条节点内序列仍然连续。
- 兼容性：早期 `whiteboard_draw` 没有 `strokes` 时按需回填（`test_canvas_stroke_and_whiteboard_backward_compatibility`、`test_enrich_node_whiteboard_strokes_and_student_summary`）。

### 2.2 三段式时间轴对齐（`services/alignment/engine.py`）

```text
逐字稿切窗 ──► ① timestamp_anchor（有困惑打点的时间戳直接锚定课件页，置信度 1.0）
              ├► ② monotonic_dp（窗口×课件页打分做单调 DP，页码不允许回退）
              └► ③ vlm_fallback（置信度 < LOW_CONFIDENCE 时用 VLM + 板书照片 + 上一页提示复核）
                        ↓
              相邻窗口合并（同页、间隔小、来源 ∈ {monotonic_dp, vlm_fallback}，置信度取 min）
                        ↓
              PATCH /alignments 人工纠偏 → method=manual_override、confidence=1.0
```

- 难点：课堂录音嘈杂、逐字稿分段粒度不均、幻灯片顺序单调但学生提问会打断 → 用“锚点优先 + 单调约束 + 低置信才调大模型”，既稳又省调用。
- 纯板书课（没有逐字稿只有打点 + 照片）也能对齐（`test_board_only_alignment`）。
- 对齐产出 `AlignmentLink`（时间窗 → 课件页 + 板书照片列表），是重建的输入端。

### 2.3 双轨脚本重建（`services/reconstruction/builder.py`）

1. 先由对齐结果 + 课堂元数据生成**全局教案大纲**（多窗口时先出大纲，避免各窗口风格漂移），再按窗口 **4 并发**（`_REBUILD_CONCURRENCY=4`）让 LLM 产出每个节点的 `teacher_original` / `ai_expansion` 动作草案。
2. **确定性校验回灌**：节点里的 `math_checks` 交 SymPy、`code_action`（若带 `expected_stdout`）交沙箱；失败细节拼进 prompt（`请修正下列确定性校验失败…`）重试，最多 `_MAX_RECONSTRUCT_ATTEMPTS = 4` 轮。
3. **防照搬守卫** `_has_verbatim_asr_overlap`：AI 补充轨如果整段照抄 ASR 原话（片段阈值 `_OVERLAP_SPAN_LEN=18`、原文长度下限 `_OVERLAP_MIN_RAW_LEN=20`），带改写提示重试；多轮仍命中则回退评分最好的 `last_valid`，**不 500**。
4. **徽章归一**：`verify_badge.status` 只保留 `verified / corrected / warning / tool_unavailable`（`runner_error`、`compile_error` 等逐出为 `warning`）；`attempts > 1` 且最终 verified 记 `corrected`。`verification_json = {"checks": [...], "attempts": n}` 落库，前端/报告可直接展示“校验过程”。
5. 重建幂等：重跑替换旧节点（`node_index` 重新从 0 编），被 `test_rebuild` 验证；失败抛 `ReconstructionError` → HTTP 409。

### 2.4 确定性验算：SymPy 白名单 + 受限代码沙箱

| 环节 | 做法 |
| --- | --- |
| 数学 | `math_verifier` 用 SymPy 解析但只允许白名单符号/运算；`__import__('os')` 这类注入直接判不通过；支持 integral / derivative / limit / equivalence，别名 `check_type`/`lhs`/`rhs` 兼容前端 |
| Python 代码 | AST 节点白名单 + 函数白名单（`print, range, len, abs, min, max, sum, int, str`）+ 禁止带下划线的标识符；解释器以 `-I -S -u -X utf8` 启动（隔离模式，忽略用户 site-packages 与环境变量） |
| C 代码 | token 级扫描：非法字符、反斜杠续行、trigraph 直接拒；仅允许 `#include <stdio.h / stddef.h / stdlib.h>`；禁用 `asm/volatile/extern/union/goto/typedef/register/restrict/auto/setjmp/longjmp/system/popen`；除白名单调用外凡 `标识符(` 一律拒绝；`printf` 只允许一个参数且格式串仅含白名单转换（`%n` 被拒）；编译参数 `-std=c11 -O0 -Wall -Werror=format -Werror=implicit-function-declaration` |
| 运行隔离 | 每次在全新 `TemporaryDirectory` 中执行；环境变量只保留 `PATH/SYSTEMROOT/WINDIR`，`TEMP/TMP/TMPDIR` 指向该临时目录；超时杀进程；stdout/stderr 截断；`\r\n` 归一 `\n` |
| 结果状态 | `verified / compile_error / runtime_error / timeout / output_mismatch / rejected / tool_unavailable / runner_error`，启动或清理失败记 `runner_error`，找不到编译器记 `tool_unavailable` |

> 本次接线（`code_verifier.py`）：`ENABLE_CODE_SANDBOX=false` → 直接返回 `tool_unavailable`（“代码沙箱已关闭”）；`C_COMPILER_BIN` 用于查找编译器；`CODE_SANDBOX_TIMEOUT_SECONDS`（上限 3）与 `CODE_SANDBOX_MAX_OUTPUT_CHARS`（上限 4000）真正传入运行器。此前这三项只在 `core/config.py` 声明、运行器里硬编码 3.0 秒 / 4000 字符，属于“配置写了不生效”，现已闭环并有回归用例 `test_code_sandbox_settings_are_honored`。`PYTHON_BIN` 仍保留，但运行 Python 示例统一使用当前解释器 `sys.executable`，保证与虚拟环境一致。

### 2.5 主线—支线状态机（项目卖点所在）

- 5 个状态：`idle → playing_mainline → in_branch_qa / waiting_student_input → completed`，每次响应都回传完整 `session`。
- **快照精确到动作**：打断时记录 `(node_index, action_index, slide_page_index, 板书/代码上下文)`；恢复后 `/next` 只重放 `sequence >= action_index` 的动作。浏览器仍在播上一个已下发节点时，用 `current_slide_page` 反推“实际播放节点”，不依赖服务端游标（`test_interrupt_displayed_node_after_next`）。
- 引导模式在 `checkpoint_pause` 停住等 `/respond`：答错写薄弱点并给提示、答对推进；脚本重建导致游标失效时切模式不 500（`test_switch_mode_after_current_node_removed`）。
- **`speak` 富化**：统一补齐 `audio_url`、`duration_ms`、`word_timings`；TTS 抛错时降级为 `audio_url=None`，但仍给出时长与分句时间轴，前端“只播字幕”也能继续（`test_actions_enrich_backfills_strokes_and_falls_back_on_tts_error`）。
- **Qwen 多模态 TTS**：DashScope 流式 WAV 头长度占位 `0xFFFFFFFF` 需重写 RIFF 头才能被浏览器播放；按标点停顿权重生成 `word_timings`（`build_punctuation_timings`），保证字幕与真实音频等长（`test_qwen_tts_and_sync.py`）。
- SSE `/stream` 只读当前游标、不推进；`done` 事件收尾，前端不要用长度猜结束。

### 2.6 薄弱点记忆（`services/memory/weak_points.py`）

- 按 `(course_id, concept_tag)` 聚合：首次写入 `encounter_count = 1`、`mastery_level = 0.3`；之后支线追问 / 引导错答累加计数并刷新 `summary`、`last_seen_at`。
- 触发源三种：`confusion_marker`（开课时由打点登记）、`barge_in_question`（打断提问）、`guided_mistake`（引导检查点答错）。
- `PATCH /weak-points/{id}` 标 `resolved` 时自动把掌握度抬到 0.95，可与 `mastery_level` 同传覆盖。

### 2.7 多模型统一网关（`providers/`）

- 每个能力（llm/vlm/asr/ocr/omni/tts）独立开关，允许值见 `_ALLOWED_PROVIDERS`；`gateway` 或（`MULTIMODAL_GATEWAY_ENABLED=true` 且未显式指定该能力提供方）走统一网关；`auto` 在网关关闭时回落 `mock`，保证离线可跑。
- 统一网关共享同一个底层 client（`test_unified_gateway_shares_single_client`），可按能力覆盖模型名；ASR 支持 `chat_audio` 与 `data:` URI 两种上传形态。
- 密钥全部走 `SecretStr`，`/api/v1/health` 只回显“能力 → 提供方名称”，不回显密钥（`test_dotenv_astra_config_and_health_no_secret_leak`）；业务服务禁止直接实例化模型客户端（`test_no_direct_model_client_in_business_services`，静态扫描守住分层）。

### 2.8 多文件素材、原子性与并发安全

- 批量上传先完整校验 + 落盘，再一次性写库，失败整体回滚（`test_batch_slides_upload_rolls_back_atomically_on_invalid_file`、`test_batch_board_photos_upload_rolls_back_atomically_on_invalid_file`、`test_audio_batch_rollback_on_invalid_file`）。
- 多分轨录音按轨序号追加、按时间偏移合并成一份逐字稿（`test_sequential_and_batch_multi_audio_preserves_tracks`、`test_transcript_json_append_and_replace_resets_tracks`）。
- 同一课堂并发上传用 `lesson_ingest_lock(lesson_id)`（按事件循环分桶）串行化，避免文件/记录互相踩踏（`test_concurrent_same_lesson_audio_uploads_do_not_collide`）。
- ORM 层对旧 SQLite 库做**增量补列**（`test_sqlite_additive_migration_from_legacy_schema`、`test_legacy_sqlite_migration_and_lazy_backfill`），现场升级不用删库。
- 课件图片预处理：PyMuPDF / Pillow 优先，无 OpenCV 也能跑；保留 16bit 灰度对比度；扫描版/水印 PDF 触发视觉 OCR 且不重复调用 VLM（`test_r1_ingest_preprocess.py`）。
- 并发会话写冲突由全局 `StaleDataError` 处理器转 409（“记录已更新，请重新读取后重试”）。

---

## 3. 实测结果（2026-12-21，本机 Windows 11 + Python 3.12.16）

### 3.1 全量 pytest

```text
> ..\.venv\Scripts\python.exe -m pytest tests -q
........................s..s.....s..............................s....... [ 70%]
.............................s                                           [100%]
97 passed, 5 skipped in 65.99s (0:01:05)
```

| 测试文件 | 用例数 | 通过 | 跳过 | 覆盖内容 |
| --- | --- | --- | --- | --- |
| `test_challenger_regressions.py` | 5 | 5 | 0 | 原子回滚、并发上传、16bit 灰度、网关音频体积上限 |
| `test_milestone0.py` | 8 | 8 | 0 | 健康检查、建表、课程/课堂、404、mock 提供方、动作溯源 |
| `test_milestone1_ingest.py` | 2 | 2 | 0 | 课件 PDF/PPTX 解析与入库 |
| `test_milestone2_alignment.py` | 3 | 3 | 0 | 对齐、人工纠偏、纯板书对齐、同页合并 |
| `test_milestone3_reconstruction.py` | 21 | 18 | 3 | SymPy 验算、双轨重建与重试、C 白名单/超时、沙箱配置开关 |
| `test_milestone4_teaching.py` | 5 | 5 | 0 | `/next`、SSE、打断恢复、引导模式、薄弱点、模式切换回归 |
| `test_milestone5_e2e.py` | 7 | 7 | 0 | 缺密钥报错、真实提供方构造、播种 + 纯 HTTP 回放 |
| `test_qwen_tts_and_sync.py` | 5 | 5 | 0 | Qwen TTS 头修复、标点停顿权重、字幕同步与暂停 |
| `test_r1_ingest_preprocess.py` | 9 | 8 | 1 | 图片预处理退化、扫描/水印 PDF OCR、网关 OCR 不重复调用 |
| `test_r2_multifile.py` | 6 | 6 | 0 | 多轨录音、批量追加、旧库增量补列 |
| `test_r3_gateway.py` | 10 | 10 | 0 | 统一网关、能力覆盖、密钥不泄露、分层静态扫描 |
| `test_r4_contracts_and_slides.py` | 4 | 4 | 0 | 课件元数据、旧库回填、画布向后兼容 |
| `test_r5_reconstruction_and_canvas.py` | 8 | 8 | 0 | 多窗口大纲、防照搬守卫与重试记账、画布笔迹 |
| `test_r6_branch_voice_interrupt.py` | 3 | 3 | 0 | 语音打断错误码、支线画板、TTS 失败降级 |
| `test_r7_preview_ui.py` | 5 | 5 | 0 | 预演页资源、DOM 契约、响应式 CSS、JS 语法（有 node 时） |
| `test_real_materials_e2e.py` | 1 | 0 | 1 | 真实素材全链路（缺目录时跳过） |
| **合计** | **102** | **97** | **5** | |

### 3.2 云端可验证路径（`verify-cloud.sh` 在 Windows 上的等价复刻）

因为 `verify-cloud.sh` 用的是 POSIX 路径（`$root/.venv/bin/python`），本机没有 WSL，于是用同样参数手工复刻，结论一致：

1. 以 `STORAGE_DIR=<临时目录>`、`ENABLE_CODE_SANDBOX=false`、`LLM/VLM/ASR/TTS/OCR/OMNI_PROVIDER=mock`、`MULTIMODAL_GATEWAY_ENABLED=false`、不设 `DATABASE_URL` 启动 `uvicorn app.main:app --port 18773`；
2. 探测结果：`GET /api/v1/health` → `{"status":"ok","pipeline_mode":"layered","providers":{"llm":"mock","vlm":"mock","asr":"mock","tts":"mock","ocr":"mock","omni":"mock"}}`；`GET /preview` 200（10865 字节）；`GET /preview-assets/preview_app.js` 200（63145 字节）；`GET /api/v1/courses` 200（空库返回 `[]`）；
3. 跑 `test_r7_preview_ui.py + test_milestone1_ingest.py + test_milestone2_alignment.py` → **10 passed in 3.32s**，退出码 0。

> 这一步的意义：证明“没有密钥、没有真实模型、没有 gcc”的环境里，后端照样能起服务、能开预演页、能完成入库与对齐。

### 3.3 端到端与演示数据

- `tests/test_milestone5_e2e.py`（seed + 纯 HTTP 回放）单独跑：**7 passed in 11.99s**。
- 编程课那门在“gcc 存在但运行被系统策略拦截”的机器上，断言按 `run_status = runner_error → badge_status = warning` 通过（数学课为 `verified`），说明徽章归一逻辑与测试断言一致。
- `python -m scripts.seed_demo` 产出两门演示课（`高等数学示例课 / 第3讲：定积分的换元积分法`、`C语言示例课 / 第5讲：指针与数组入门`），第二次调用返回 `[]`（幂等），由 `test_seed_and_http_playback` 断言。
- 命令行现场复核（空 `STORAGE_DIR`）：第一次输出 `已写入演示课堂：4da9bbc9-…, 3deef6c8-…`，紧接着第二次输出 `演示课堂已存在，无需重复写入。`，SQLite 中仍是 2 门课、2 个课堂。

### 3.4 静态检查

```text
> ..\.venv\Scripts\python.exe -m ruff check .
All checks passed!
```

### 3.5 原始输出留档

本次运行的原始输出已复制到 `docs/evidence/`：`pytest_all.txt`（全量）、`ruff.txt`（静态检查）、`cloud_check.txt`（云端路径复刻，含 health JSON 与探测字节数）。

---

## 4. 环境限制与已知风险（必读，避免把环境问题当成代码缺陷）

### 4.1 Windows 应用控制策略拦截刚编译出的 exe（WinError 4551）

- **现象**：本机 `D:\msys2\ucrt64\bin\cc.exe`（gcc）能正常编译课堂 C 示例（编译阶段 `exit_code = 0`），但运行生成的 `lesson.exe` 时 Python 侧抛 `OSError: [WinError 4551] 应用程序控制策略已阻止此文件`。`verify_code` 的 `except OSError` 把它归为 `status="runner_error", summary="无法启动或清理代码运行器"`，徽章层再归一为 `warning`。
- **性质**：环境问题，不是代码 bug。本机 SAC（智能应用控制）的 `VerifiedAndReputablePolicyState=1`（开启），对未签名的新可执行文件拦截且**间歇性**（同一份 exe 有时能跑、有时被拦）。本机也没有 `cl` / `clang` / `tcc`，WSL 未安装。
- **影响范围**：
  - 产品侧：只影响“C 语言示例的真实运行”这一条路径；Python 示例、SymPy 验算、对齐、重建、授课、支线、语音、预览页全部正常。前端只需按徽章状态展示（`warning`），文案可写“编译通过，但本机运行环境受限”。
  - 测试侧：`test_milestone3_reconstruction.py` 中依赖真实运行 C 程序的三条用例（指针示例、指针字节步长、C 死循环超时）在受限机器上**显式跳过**，其余全部照常执行。
- **测试守卫做法**（`tests/conftest.py` + `test_milestone3_reconstruction.py`）：
  - `c_runner_state` fixture：没有 gcc → `"missing"`；否则用 `int main(void){return 0;}` 连跑 3 次 `verify_code`，**三次都** `verified` 才判 `"ok"`，否则 `"blocked"`（因为拦截是抖动的，单次探测不可靠）。
  - `require_c_runner(state, execute=True)`：`missing` → skip“本机未安装 gcc”；`blocked` 且需要真正执行 → skip“系统应用控制策略拦截刚编译出的可执行文件…”。`execute=False` 的语法白名单用例（`test_c_rejects_disallowed_statements`）在 `blocked` 下仍会执行，因为它们不需要运行 exe。
  - 这样在正常机器 / CI 上这些用例不会被悄悄放弃，在受限机器上如实记为环境跳过，全量结果仍是 0 失败。
- **演示建议**：若演示机同样受限，编程课徽章显示 `warning` 属预期，讲解时说明“代码已通过白名单检查与编译，运行环节被系统策略拦截”；或优先演示 Python 示例与数学课（数学课徽章 `verified`）。要彻底恢复可三选一：关闭智能应用控制 / 换 Linux、macOS 机器 / 在 CI 上跑。

### 4.2 真实素材目录缺失（成员 3 负责提供）

- `测试素材/12.17高数/`（应含 2 份 PDF、5 张 jpg、2 段 mp3）当前不在仓库内，因此 `tests/test_real_materials_e2e.py` 与 `tests/test_r1_ingest_preprocess.py::test_real_scanned_pdfs_and_classroom_photos_mock_mode` 自动 skip。
- 把目录放好后无需改代码，再跑一次全量测试即会真实执行；这两条是全链路（预处理→防覆盖合并→对齐→重建→教学动作流）的最强证据，建议在最终验收前补上。

### 4.3 其他注意事项

- `verify-cloud.sh` 使用 POSIX 路径 `$root/.venv/bin/python`，**只能在 Linux / macOS / WSL / CI 上直接运行**；Windows 上没有 WSL 时，按 3.2 节的方式等价复刻（已验证）。
- `mock` 模式的 TTS 不产出真实音频（`audio_url = null`，只有字幕时间轴）；演示“语音播报”需把 `TTS_PROVIDER` 设为 `edge_tts` 或 `qwen_tts` 并配置相应密钥。
- 数据库是 SQLite，ORM 层只做**增量补列**（加列可用）；删列 / 改类型需要重建库文件。
- C 沙箱的 token 白名单很严（只允许 `stdio.h/stddef.h/stdlib.h`、`printf/puts/putchar` 与简单运算），教学示例要按这个范围写，否则会得到 `rejected`；这是有意为之的安全边界。

---

## 5. 本轮修复与加固清单（成员 2 范围内）

| # | 位置 | 内容 | 效果 |
| --- | --- | --- | --- |
| 1 | `backend/scripts/seed_demo.py` | 幂等播种两门演示课：`高等数学示例课 / 第3讲：定积分的换元积分法`、`C语言示例课 / 第5讲：指针与数组入门`；完全走公开服务（课件 PPTX 生成 → 逐字稿 → 板书图 → 打点 → `/align` → `/reconstruct`），重复执行按课程标题跳过 | 一句命令得到可演示的两门课；`test_seed_and_http_playback` 断言第二次调用返回空列表 |
| 2 | `.env.example`（仓库根，87 行） | 六类提供方 + 统一网关 + 沙箱参数模板，含 `ENABLE_CODE_SANDBOX` / `CODE_SANDBOX_TIMEOUT_SECONDS` / `CODE_SANDBOX_MAX_OUTPUT_CHARS` / `C_COMPILER_BIN` / `PYTHON_BIN`；**无任何真实密钥** | 新人照抄即可起服务；`health` 不泄露密钥有测试守着 |
| 3 | `services/teaching/state_machine.py::change_mode` | 修复脚本重建删除当前节点后切换模式时的未绑定变量错误，越界游标自动回退 | 新增回归用例 `test_switch_mode_after_current_node_removed` |
| 4 | `verifiers/code_verifier.py` | 把 `enable_code_sandbox` / `c_compiler_bin` / `code_sandbox_timeout_seconds` / `code_sandbox_max_output_chars` 真正接入运行器（此前硬编码 3.0 秒 / 4000 字符） | 新增用例 `test_code_sandbox_settings_are_honored`（关沙箱→`tool_unavailable`、输出上限 4 字符生效） |
| 5 | `tests/conftest.py` + `test_milestone3_reconstruction.py` | 新增 `c_runner_state` 三连探测 + `require_c_runner` 守卫 | 受限机器上环境跳过而非误报失败，正常机器照常覆盖 |
| 6 | `tests/test_milestone5_e2e.py` | 徽章断言改为状态映射表驱动（`run_status` 是校验器原始状态、`badge_status` 是归一后的徽章状态），原来直接把 `runner_error` 当徽章状态导致误判 | `test_milestone5_e2e.py` 稳定 7 passed |
| 7 | 若干测试 | 读取 UTF-8 文件时显式 `encoding="utf-8"` | Windows 默认 cp936 下不再出现乱码导致的假失败 |
| 8 | `docs/08_BACKEND_API_CONTRACT.md`（新） | 给成员 1 的接口字段契约：全部端点、字段、状态枚举、动作协议、时序语义、联调坑位、冒烟脚本 | 前端按文档即可对接 |
| 9 | `docs/09_BACKEND_TECH_POINTS_AND_TEST_REPORT.md`（本文件，新） | 给成员 4 的架构 / 技术难点 / 实测数据 / 环境说明 | 可直接用于测试报告与答辩材料 |

---

## 6. 复现命令

Windows（PowerShell，在 `Teaching_assistant` 目录下）：

```powershell
# 1) 全量测试（约 70 秒）
cd backend
..\.venv\Scripts\python.exe -m pytest tests -q

# 2) 静态检查
..\.venv\Scripts\python.exe -m ruff check .

# 3) 播种演示数据（幂等；重复执行会跳过）
..\.venv\Scripts\python.exe -m scripts.seed_demo

# 4) 起服务（默认 mock 提供方；如需真实模型先复制 .env.example 为 .env 并填密钥）
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 浏览器打开 http://127.0.0.1:8000/preview
```

Linux / macOS / CI：

```bash
./verify-cloud.sh                     # 起 mock 服务 + 探测 + 跑 3 个云端可验证用例（等价于本文 3.2 节）
cd backend && python -m pytest tests -q && python -m ruff check .
```

---

## 7. 待办与后续（不影响当前验收）

1. 成员 3 放入 `测试素材/12.17高数/` 后，补跑 `test_real_materials_e2e.py` 与 `test_r1_ingest_preprocess.py`，把两条 skip 变成真实通过并截图留证。
2. 若要在演示机上展示“C 代码真实运行 + 徽章 verified”，需要关闭 SAC 或换机器（见 4.1）。
3. `PYTHON_BIN` 配置项目前仅保留不生效（统一用 `sys.executable`）；若后续需要切换解释器，可在 `code_verifier` 里按配置解析并加一条白名单校验。
4. `docs/07_TEAM_TASKS.md` 中提到的 `docs/DESIGN_IDEAS_AND_REQUIREMENTS.md`、`docs/03_DATA_MODEL_AND_API_SPEC.md`、`docs/06_SURVEY_DESIGN_SPEC.md` 目前磁盘上不存在，本轮由 `docs/08` 与 `docs/09` 承担接口契约与后端技术说明；如需按原文件名归档，直接移动/合并即可。


