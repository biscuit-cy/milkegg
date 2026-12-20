# 后端接口与字段契约（成员 2 → 成员 1 前端联调）

> 适用版本：`Teaching_assistant/backend`（FastAPI 0.1.0）。
> 本文档的全部字段名、枚举值均直接取自 `app/schemas/*.py`，与 pytest 全量用例（102 条，97 passed / 5 skipped）验证的响应一致。
> 若前端联调中发现文档与运行时不一致，以 `GET /docs`（FastAPI 自动生成的 OpenAPI）为准，并立刻反馈成员 2。

---

## 0. 启动与联调前置

| 项目 | 说明 |
| --- | --- |
| 后端目录 | `Teaching_assistant/backend`（`.venv` 在 `Teaching_assistant/.venv`） |
| 启动命令 | 在 `Teaching_assistant/backend` 下执行 `..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000`（macOS/Linux：`../.venv/bin/python`） |
| 交互文档 | `http://127.0.0.1:8000/docs`（Swagger）与 `/openapi.json` |
| 演示数据 | `..\.venv\Scripts\python.exe -m scripts.seed_demo`：幂等写入 2 门演示课（重复执行返回空列表，不重复建课） |
| 环境变量 | 复制 `Teaching_assistant/.env.example` 为 `Teaching_assistant/.env`（或 `backend/.env`）；默认全部 `mock`，无网络也能跑通 |
| 跨域 | `CORS_ORIGINS` 默认 `["http://localhost:5173","http://127.0.0.1:5173"]`；允许方法 **GET / POST / PUT / PATCH**，允许请求头 `Content-Type`、`Authorization`；**没有 DELETE 接口** |
| 全局异常 | 并发写冲突（SQLAlchemy `StaleDataError`）统一返回 `409 {"detail": "记录已更新，请重新读取后重试"}` |

演示数据（`scripts/seed_demo.py` 的 `DEMOS`）：

| 序号 | 课程 `course.title` | `subject_type` | 课堂 `lesson.title` | 打点备注 `note` |
| --- | --- | --- | --- | --- |
| 0 | 高等数学示例课 | `math` | 第3讲：定积分的换元积分法 | 换元后上下限为什么要跟着一起变？ |
| 1 | C语言示例课 | `programming` | 第5讲：指针与数组入门 | 指针加一为什么只移动一个元素？ |

每节课固定含：4 页课件（一份 PPTX 生成）、4 段逐字稿（0/12000/24000/36000 ms 起，各 9000 ms）、1 条打点（18000 ms）、1 张板书照片（`captured_at_ms=14000`）。播种完成后 `lesson.status == "ready"`，可直接进入授课。

### 静态预演页（可立即用来对照协议）

- `GET /preview`：单文件预演页（`app/static/static_classroom_preview.html`），`Cache-Control: no-store`。
- `GET /preview-assets/*`：`preview_app.js` / `preview_css.css` 等静态资源。
- 这是现有后端自带的最小可运行前端，**已真实调用下文的全部接口**，前端重构时可作为字段取用的参考实现。

---

## 1. 约定

- **所有业务接口前缀**：`/api/v1`。
- **时间单位**：全部为毫秒整数（`*_ms`），非负；不做浮点秒。
- **课件页码**：`page_index` 从 **1** 开始（`ppt_focus.payload.page_index >= 1`）。
- **节点/动作下标**：`current_node_index`、`current_action_index`、`sequence`、`node_index` 从 **0** 开始。
- **坐标为归一化 0~1**（左上角原点）：`CanvasPoint{x,y}`、`CanvasBox{x,y,w,h}`、`highlight_bbox = [x0,y0,x1,y1]`。
- **严格协议**：教学动作相关模型使用 `extra="forbid"`，任何多余字段都会被拒绝；数值字段严格区分 int/float（`strict=True`）。前端回传动作对象时请**原样回传**。
- **`*_json` 命名**：响应里带 `_json` 后缀的字段都已经是**解析后的 JSON 结构**（数组/对象），不是字符串。例如 `actions_json: TeachingAction[]`、`concept_tags_json: string[]`、`board_photo_ids_json: string[]`、`mainline_snapshot_json: object|null`、`branch_history_json: object[]`；仅 `standard_answers_json` 是任意 dict 原样返回。
- **错误形态**：`{"detail": "<中文可直接展示的文案>"}`；状态码语义：`404` 资源不存在、`422` 参数校验失败、`415` 媒体格式不支持、`413` 上传过大、`409` 冲突（重建失败 / 并发写）、`502` 上游模型服务失败。
- **静态文件访问**：`GET /api/v1/files/{subpath}`，仅允许存储根内的 `.png/.mp3/.wav/.m4a/.mp4/.ogg/.flac/.webm/.aac`；响应带 `X-Content-Type-Options: nosniff`。课件页/板书图直接拼 `image_url` 即可。

---

## 2. 接口总表（`/api/v1` 前缀省略在路径列中已完整写出）

### 2.1 系统与课程

| 方法 | 路径 | 请求 | 响应 | 备注 |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/health` | — | `HealthResponse` | `{"status":"ok","pipeline_mode":"layered"|"omni","providers":{llm,vlm,asr,tts,ocr,omni}}`，不泄露密钥 |
| POST | `/api/v1/courses` | `{title(1~255), subject_type?: "math"|"programming"|"general"=general, syllabus_text?}` | 201 `CourseRead` | — |
| GET | `/api/v1/courses` | — | `CourseRead[]` | 列表页首屏 |
| POST | `/api/v1/courses/{course_id}/lessons` | `{title}` | 201 `LessonRead` | 课程不存在 → 404 `课程不存在` |
| GET | `/api/v1/courses/{course_id}/lessons` | — | `LessonRead[]` | — |
| GET | `/api/v1/lessons/{lesson_id}` | — | `LessonDetailRead` | 含 5 个计数 + `slides` / `board_photos` / `confusion_markers` 三个完整数组 |

`CourseRead` = `{id, title, subject_type, syllabus_text, created_at}`。
`LessonRead` = `{id, course_id, title, status, audio_path, audio_duration_ms, standard_answers_json, created_at}`，`status ∈ draft|ingesting|aligned|ready|failed`。
`LessonDetailRead` 追加 `{slide_count, board_photo_count, transcript_count, confusion_marker_count, script_node_count, slides: SlidePageRead[], board_photos: BoardPhotoRead[], confusion_markers: ConfusionMarkerRead[]}`。
前端的状态判定建议：`status == "ready"` 且 `script_node_count > 0` 才允许开课（自带预演页即按此判断）。

### 2.2 素材上传（`multipart/form-data`；材料接口均为增量追加，不覆盖）

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| POST | `/api/v1/lessons/{lesson_id}/upload/slides` | `file` 或 `files`（可多个，单文件 ≤32 MB，仅 `.pdf` / `.pptx`，最多 50 个） | `SlidePageRead[]` |
| POST | `/api/v1/lessons/{lesson_id}/upload/audio` | **JSON**：`{segments:[{start_ms,end_ms,text,confidence?}], mode?: "replace"|"append"}`；**或 multipart**：`file`/`files` 音频（≤128 MB，追加不覆盖） | `AudioRead` |
| POST | `/api/v1/lessons/{lesson_id}/upload/board-photo` | `file` 或 `files`（单张 ≤24 MB）+ 可选 `captured_at_ms`（0 个=全部为空，1 个=广播给所有文件，或与文件数一致） | 单张 → `BoardPhotoRead`；多张 → `BoardPhotoRead[]` |
| POST | `/api/v1/lessons/{lesson_id}/upload/board-photos` | 同上 | **恒为** `BoardPhotoRead[]` |
| GET | `/api/v1/lessons/{lesson_id}/audios` | — | `LessonAudioRead[]`（按 `track_index`） |
| GET | `/api/v1/lessons/{lesson_id}/transcript` | — | `TranscriptRead[]`（按 `segment_index`，时间已按分轨偏移合并） |
| POST | `/api/v1/lessons/{lesson_id}/confusion-markers` | 单条 `{timestamp_ms, note?}` 或批量 `{markers:[...]}` | `ConfusionMarkerRead[]` |
| PUT | `/api/v1/lessons/{lesson_id}/standard-answers` | 任意 JSON 对象 | `LessonRead`（整体替换 `standard_answers_json`） |
| GET | `/api/v1/files/{subpath}` | — | 二进制文件 |

- 录音支持后缀：`.wav .mp3 .m4a .ogg .flac .webm .aac .mp4`；不支持的格式 → 415。
- 批量上传是**原子**的：任一文件非法则整批回滚（已有回归用例覆盖）。
- `SlidePageRead` 额外提供计算字段：`image_url`（`/api/v1/files/{image_path}`）、`aspect_ratio`、`orientation ∈ portrait|landscape|square`、`recommended_view_mode ∈ paged|scroll`（PDF 优先 `scroll`）。
- `BoardPhotoRead` = `{id, lesson_id, raw_image_path, rectified_image_path, captured_at_ms, ocr_text, ocr_confidence, vlm_summary}`；图片访问地址由前端拼 `/api/v1/files/{raw_image_path}`（`rectified_image_path` 存在时优先用矫正图）。
- `AudioRead` = `{audio_path, audio_duration_ms, audio_tracks: LessonAudioRead[], segments: TranscriptRead[]}`。

### 2.3 时间轴对齐

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| POST | `/api/v1/lessons/{lesson_id}/align` | — | `{alignments: AlignmentRead[], confusion_markers: ConfusionMarkerRead[]}`，并置 `lesson.status="aligned"` |
| GET | `/api/v1/lessons/{lesson_id}/alignments` | — | `AlignmentRead[]`（按 `start_ms`） |
| PATCH | `/api/v1/lessons/{lesson_id}/alignments` | `{updates:[{alignment_id, slide_page_index(>=1, int)}]}` | 更新后的完整 `AlignmentRead[]` |

`AlignmentRead` = `{id, lesson_id, start_ms, end_ms, slide_page_index, board_photo_ids_json: string[], confidence, method}`，`method ∈ timestamp_anchor|monotonic_dp|vlm_fallback|manual_override`（人工纠偏后为 `manual_override`）。
`ConfusionMarkerRead` = `{id, lesson_id, timestamp_ms, note, linked_slide_page, linked_board_photo_id, resolved}`。

### 2.4 双轨脚本重建与确定性校验

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| POST | `/api/v1/lessons/{lesson_id}/reconstruct` | — | `ScriptNodeRead[]`（按 `node_index`），并置 `lesson.status="ready"`；重建失败 → 409 |
| GET | `/api/v1/lessons/{lesson_id}/script` | — | `ScriptNodeRead[]` |
| POST | `/api/v1/verifiers/math` | `MathRequest` | `MathResult`（同步函数，非 async） |
| POST | `/api/v1/verifiers/code` | `CodeRequest` | `CodeResult`（同步函数） |

`ScriptNodeRead` = `{id, lesson_id, node_index, title, concept_tags_json: string[], source_type, teacher_audio_start_ms, teacher_audio_end_ms, slide_page_index, has_confusion_marker, actions_json: TeachingAction[], verification_json, created_at}`。
`source_type ∈ teacher_original|ai_expansion`；`teacher_original` 节点必有原声起止，`ai_expansion` 节点这两个字段为 `null`。

`verification_json` 结构（无校验时整体为 `null`）：

```json
{"attempts": 2, "checks": [{"tool": "c_compiler", "compiled": true, "exit_code": 0,
  "stdout": "20\n", "stderr": "", "status": "verified", "summary": "代码运行成功",
  "badge_status": "verified"}]}
```

`MathRequest` = `{operation: equivalence|derivative|integral|limit, expression, expected, variable?: "x"|"t"|"u"|"y"|"n"|"a"|"b" = x, lower?, upper?, point? = "0", direction?: "+"|"-"|"+-" = "+-"}`；兼容别名：`check_type`→`operation`、`lhs`→`expression`、`rhs`→`expected`。
`MathResult` = `{verified: bool, status: verified|corrected|warning, summary, expected, actual}`。
`CodeRequest` = `{language: "c"|"python", code(≤16000), expected_stdout?(≤4000)}`。
`CodeResult` = `{compiled: bool, exit_code: int, stdout(≤4000), stderr(≤4000), status, summary}`，`status ∈ verified|compile_error|runtime_error|timeout|output_mismatch|rejected|tool_unavailable|runner_error`（超时默认 3 秒，输出截断 4000 字符，由 `CODE_SANDBOX_TIMEOUT_SECONDS` / `CODE_SANDBOX_MAX_OUTPUT_CHARS` 控制）。

### 2.5 交互授课与薄弱点

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| POST | `/api/v1/lessons/{lesson_id}/sessions` | `{mode: "continuous"|"guided", start_node_index?: int>=0 = 0}` | 201 `TeachingSessionRead`（课堂没有脚本节点时 → 409） |
| GET | `/api/v1/sessions/{session_id}` | — | `TeachingSessionRead` |
| POST | `/api/v1/sessions/{session_id}/next` | — | `NextResponse = {session, actions: TeachingAction[], node: ScriptNodeRead|null}` |
| GET | `/api/v1/sessions/{session_id}/stream` | — | `text/event-stream`（SSE，见 2.6） |
| POST | `/api/v1/sessions/{session_id}/interrupt` | `InterruptInput`（见下） | `InterruptResponse = {session, actions, answer_text, weak_point}` |
| POST | `/api/v1/sessions/{session_id}/interrupt-voice` | `multipart/form-data`：`file`（音频，≤24 MB）+ 可选 `current_slide_page` / `action_index` / `whiteboard_context` / `code_context` / `allow_board_draw` / `student_strokes_json` | `InterruptResponse` |
| POST | `/api/v1/sessions/{session_id}/resume` | — | `ActionResponse = {session, actions}`（无主线快照时 → 409） |
| POST | `/api/v1/sessions/{session_id}/respond` | `{answer: str(1~4000)}` | `AnswerResponse = {session, actions, correct: bool, feedback: str}` |
| PATCH | `/api/v1/sessions/{session_id}/mode` | `{mode}` | `TeachingSessionRead` |
| GET | `/api/v1/courses/{course_id}/weak-points` | — | `WeakPointRead[]`（课程不存在 → 404） |
| PATCH | `/api/v1/weak-points/{weak_point_id}` | `{mastery_level?: float 0~1, resolved?: bool}` | `WeakPointRead`（`mastery_level>1` → 422） |

`TeachingSessionRead` = `{id, lesson_id, mode, state, current_node_index, current_action_index, mainline_snapshot_json, branch_history_json, updated_at}`。
`state ∈ idle | playing_mainline | in_branch_qa | waiting_student_input | completed`；`mode ∈ continuous | guided`。
`WeakPointRead` = `{id, course_id, lesson_id, concept_tag, trigger_source, summary, encounter_count, mastery_level, last_seen_at}`，`trigger_source ∈ confusion_marker | barge_in_question | guided_mistake`。

`InterruptInput` = `{question: str(1~4000), current_slide_page?: int>=1, whiteboard_context?: str(≤32000), code_context?: str(≤32000), action_index?: int>=0, allow_board_draw?: bool = false, student_strokes?: CanvasStroke[] (≤256)}`。

`interrupt-voice` 的错误映射：格式不支持 → 415、参数非法/无法识别出文字 → 422、音频过大 → 413、上游转写失败 → 502；识别出的文本会截断到 4000 字后走与 `/interrupt` 完全相同的支线流程。
`student_strokes_json` 必须是 JSON 数组字符串，元素严格校验 `CanvasStroke`（字段见 3.3）；非法 → 422。

### 2.6 SSE 事件格式（`/stream`）

```
event: action
data: {"action_id":"...","node_id":"...","sequence":0,"type":"speak","source_type":"teacher_original","teacher_audio_ref":{"start_ms":0,"end_ms":900},"payload":{...}}

event: done
data: {"session_id":"...","state":"playing_mainline"}
```

- 每条 `action` 事件的 `data` 就是一个完整的 `TeachingAction`（与 `/next` 返回的 `actions[i]` 完全同构）。
- 最后一个 `done` 事件携带会话 id 与当前 `state`；`done` 的字符长度会变化，**不要用固定长度猜测结束**，按 `event: done` 判定。
- 响应头：`content-type: text/event-stream`、`Cache-Control: no-cache`。
- `/stream` **不推进游标**（可在不改状态的前提下重复拉取同一段）；推进主线的动作由 `/next` 完成。

---

## 3. 教学动作协议（`schemas/actions.py`，前端渲染的唯一数据源）

### 3.1 信封字段（所有动作共有）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `action_id` | string | 全局唯一，动作去重/续播以它为准 |
| `node_id` | string | 所属节点 id |
| `sequence` | int ≥0 | 节点内顺序；续播时从被中断的下标继续 |
| `type` | string | 判别字段，见 3.2 |
| `source_type` | `"teacher_original"` \| `"ai_expansion"` | `teacher_original` 必须带 `teacher_audio_ref` |
| `teacher_audio_ref` | `{start_ms, end_ms}` \| null | 原声区间，`end_ms >= start_ms` |

### 3.2 八种动作及载荷

| `type` | `payload` 字段 | 前端表现 |
| --- | --- | --- |
| `speak` | `text: str`、`audio_url: str\|null`、`duration_ms: int`、`word_timings: [{text, offset_ms, duration_ms}]` | 电影字幕 + 语音；`word_timings` 用于逐词同步 |
| `ppt_focus` | `page_index: int≥1`、`image_url: str\|null`、`highlight_bbox: [x0,y0,x1,y1]\|null`、`label: str\|null` | 切页并高亮 |
| `whiteboard_draw` | `op: "append_latex"\|"append_text"\|"draw_callout"\|"clear"`、`group_id: str`、`latex?`、`text?`、`caption?`、`sync_at_ms?`、`strokes: CanvasStroke[]` | 电子黑板增量绘制；`clear` 清空当前槽位 |
| `code_action` | `op: "load_code"\|"highlight_lines"\|"run_result"`、`language: "c"\|"python"`、`filename: str`、`code?: str`、`highlight_lines: int[]`、`run_output?: CodeRunOutput` | 代码面板；`run_output = {compiled, exit_code, stdout, stderr, status}` |
| `verify_badge` | `tool: "sympy"\|"c_compiler"\|"python_runner"\|"standard_answer"`、`status: "verified"\|"corrected"\|"warning"\|"tool_unavailable"`、`summary: str` | 校验徽章（见 3.4） |
| `checkpoint_pause` | `prompt: str`、`hint: str\|null`、`expected_concepts: str[]` | 检查点暂停，等待 `/respond` |
| `branch_enter` | `snapshot_id: str`、`from_node_index: int`、`from_action_index: int`、`transition_text: str` | 进入支线，画“暂停主线”过渡 |
| `branch_resume` | 同上 | 回到主线，画“继续原讲”过渡 |

注意：`verify_badge` / `ppt_focus` 可能是重建时**自动插入**的（不由模型输出），`checkpoint_pause` 在含打点但模型没给检查点时也会自动补一条，因此前端不要假设动作数量固定。

### 3.3 `CanvasStroke`（AI 与学生的统一笔迹，`student_strokes` 同构）

```json
{"stroke_id":"s-1","author":"ai_teacher","tool":"pen","color":"#1f2937",
 "width":2.4,"points":[{"x":0.12,"y":0.34}],"box":{"x":0.1,"y":0.2,"w":0.3,"h":0.1},
 "text":null,"latex":null,"duration_ms":650,"group_id":"g1","locked":false}
```

- `author ∈ ai_teacher | student`；`tool ∈ pen | line | arrow | rect | circle | axes | text | latex`。
- `points` 最多 4096 个点，`x/y/w/h` 均为 0~1 归一化；`box.w`、`box.h` 必须 >0；`width` ∈ (0, 24]；`duration_ms` 默认 650（用于书写动画节奏）。
- `group_id` 默认 `"default"`，与 `whiteboard_draw.payload.group_id` 对应；`locked=true` 的笔迹不应被学生编辑。
- 学生画的笔迹通过 `interrupt.student_strokes`（或语音打断的 `student_strokes_json`）回传，后端只在 `allow_board_draw=true` 时才会在支线里追加 AI 笔迹。

### 3.4 `verify_badge.status` 与 `run_output.status` 的映射（务必区分）

`run_output.status`（`CodeResult.status`，8 种）是**校验器原始结果**；`verify_badge.status`（4 种）是**给学生的徽章**，由重建服务归一化：

| `CodeResult.status` / `MathResult.status` | 徽章 `verify_badge.status` |
| --- | --- |
| `verified`（且模型一次通过） | `verified` |
| `verified`（且经过重试修正，`attempts > 1`） | `corrected` |
| `compile_error` / `runtime_error` / `timeout` / `output_mismatch` / `rejected` / `runner_error` / `warning` | `warning` |
| `tool_unavailable`（本机没有 gcc / sympy 等） | `tool_unavailable` |

实测示例（本机 gcc 存在但运行器被系统应用控制策略拦截时，编程课）：`run_output = {"compiled": false, "exit_code": -1, "stdout": "", "stderr": "", "status": "runner_error"}`，对应徽章 `status = "warning"`、`summary = "无法启动或清理代码运行器"`。**前端只应依据 `verify_badge.status` 上色**，`run_output` 用于展示编译/运行细节。

---

## 4. 交互时序语义（按后端现有实现，均为 pytest 断言过的行为）

### 4.1 主线推进 `POST /sessions/{id}/next`

1. 读取**游标当前指向**的节点，补齐 `speak.payload`（`audio_url`、`duration_ms`、`word_timings`）后返回该节点整段动作；断点续播时只返回从 `current_action_index` 起的动作。
2. 返回后 `session.current_node_index` 已经指向**下一个**节点（所以“返回的 `node.node_index`”往往比“返回的 `session.current_node_index`”小 1，这是正常现象）。
3. 播完最后一个节点后再调用一次 → `session.state == "completed"`；再调用 → `node = null`、`actions = []`。
4. `speak` 的 `duration_ms` / `word_timings` 由后端补齐，前端直接使用，不要本地按字数估算。

### 4.2 `GET /sessions/{id}/stream`

播放当前游标节点，**不推进游标、不改 state**；前端若需要“播完自动进下一节点”，请在收到 `done` 事件后自行调用 `/next`（或直接只用 `/next`，它同样返回完整 `actions`）。两种方式二选一即可，不要同时调用导致重复播。

### 4.3 支线答疑 `interrupt` / `resume`

- 请求里的 `action_index` = 学生按下打断时正在播的动作下标；`current_slide_page` = 当时画面页码。后端据此定位“实际播放中的节点”并写入快照 `mainline_snapshot_json = {snapshot_id, node_index, action_index, slide_page_index, whiteboard_context, code_context, saved_at}`。
- **快照只在首次打断时生成**；同一支线里继续追问会沿用同一个 `snapshot_id`，`branch_history_json` 按 `student` / `tutor` 成对追加，`weak_point` 为合并后的同一条记录（`encounter_count` 递增，`summary` 取最新提问）。
- 返回的 `actions` 首条必为 `branch_enter`，其后是讲解动作；`session.state = "in_branch_qa"`。
- 浏览器可能还在播“上一个 `/next` 已下发的节点”，此时服务端游标已前移，快照仍会落在**实际播放的那个节点**（靠 `current_slide_page` 对齐），前端无需自行换算下标。
- `POST /resume`：没有快照 → 409。成功时清空 `mainline_snapshot_json`、`state = "playing_mainline"`、游标恢复为 `(snapshot.node_index, snapshot.action_index)`，`actions` 为 `[branch_resume, ppt_focus(当时页码)]`；**紧接着的一次 `/next` 只重放被中断节点中 `sequence >= action_index` 的动作**（续播而不是重播整节点）。

### 4.4 引导模式与检查点

- `PATCH /mode` 可在 `continuous` / `guided` 间随时切换（脚本重建导致当前节点被删也不会 500，后端会自动回到 `playing_mainline`）。
- `guided` 下 `/next` 遇到 `checkpoint_pause` 会停下：`state = "waiting_student_input"`，`actions` 最后一条即该检查点。
- `POST /respond {answer}`：
  - 答错 → `correct=false`，`state` 仍为 `waiting_student_input`（停在原检查点），`actions` 首条是 `speak` 提示；同时把该知识点记为薄弱点（`trigger_source="guided_mistake"`，`mastery_level=0.3`）。
  - 答对 → `correct=true`，`state = "playing_mainline"`，`current_node_index` 前进一位。
- `PATCH /weak-points/{id}`：只传 `resolved=true` 时后端把 `mastery_level` 置为 `0.95`；同时传 `mastery_level` 时以给定值为准（范围 0~1，超出 → 422）。
- 薄弱点在开课时由课堂打点登记（`encounter_count` 初值 1，重复开课不累加）；支线追问、引导错答会累加计数。

### 4.5 前端状态处理建议

- 每个响应都带完整 `session`（`state`、游标、快照、支线历史），**以服务端返回值覆盖本地状态**，不要本地推断 `state`。
- `state` 可驱动 UI：`idle`（未开始）→ `playing_mainline`（播放中，显示“随时打断”按钮）→ `in_branch_qa`（支线中，显示“回到主线”）→ `waiting_student_input`（等待作答输入框）→ `completed`（结束）。
- 语音打断建议用 `MediaRecorder` 产出 `webm/opus` 或 `wav`（都在支持后缀内），一次只上传 ≤24 MB。

---

## 5. 联调顺序与最小冒烟脚本

建议按以下顺序对接（每一步都有对应接口，做好一步就能看到画面）：

1. `GET /api/v1/health` → `GET /api/v1/courses` → `GET /api/v1/courses/{id}/lessons` → `GET /api/v1/lessons/{id}`：课程/课堂列表 + 素材概览（`slides[].image_url` 直接可显示）。
2. `GET /api/v1/lessons/{id}/script`：渲染“双轨脚本”大纲（`teacher_original` 原讲 / `ai_expansion` AI 补充）与徽章。
3. `POST /api/v1/lessons/{id}/sessions {mode:"continuous"}` → `POST /next` 拿动作数组 → 播放器按 3.2 渲染。
4. 打断：`POST /interrupt`（文本）或 `POST /interrupt-voice`（语音）→ 渲染 `branch_enter` + 讲解 → `POST /resume` 回主线 → 再 `POST /next` 续播。
5. 引导模式：`PATCH /mode {mode:"guided"}` → `/next` 停在 `checkpoint_pause` → `POST /respond` → 查看 `GET /api/v1/courses/{id}/weak-points`。
6. 素材导入页最后接：`/upload/slides` → `/upload/audio` → `/upload/board-photos` → `/confusion-markers` → `/align` → `/reconstruct`，过程中用 `GET /lessons/{id}` 的 `status` 与各计数做进度条。

最小冒烟脚本（纯标准库，中文编码已处理；先 `python -m scripts.seed_demo` 再执行）：

```python
import json, urllib.request

BASE = "http://127.0.0.1:8000/api/v1"

def call(path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        BASE + path, data=data, method=method or ("POST" if body is not None else "GET"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))

courses = call("/courses")
course = next(c for c in courses if c["title"] == "高等数学示例课")
lesson = call(f"/courses/{course['id']}/lessons")[0]
detail = call(f"/lessons/{lesson['id']}")
nodes = call(f"/lessons/{lesson['id']}/script")
session = call(f"/lessons/{lesson['id']}/sessions", {"mode": "continuous"})
sid = session["id"]
step = call(f"/sessions/{sid}/next")
branch = call(f"/sessions/{sid}/interrupt",
              {"question": "换元后上下限为什么要变？"})
resumed = call(f"/sessions/{sid}/resume")
print(detail["status"], len(nodes), [a["type"] for a in step["actions"]],
      branch["actions"][0]["type"], resumed["actions"][0]["type"])
```

---

## 6. 联调常见坑（提前说明，避免误判为后端 bug）

| 现象 | 原因 / 处理 |
| --- | --- |
| `POST /upload/board-photo` 返回数组但只有 1 张时是对象 | 单张接口按数量返回对象/数组；想统一成数组请用 `/upload/board-photos` |
| 前端传了多余字段被 422 | 动作/授课相关模型是 `extra="forbid"` 严格模式，回传动作对象请原样回传 |
| `verify_badge.status` 只见到 `warning` 而不是 `runner_error` | 设计如此，见 3.4：`runner_error` 是 `run_output.status`，徽章层归一为 `warning` |
| 编程课徽章显示 `warning`、`run_output.status="runner_error"` | 本机应用控制策略拦截了编译产物运行（见 `docs/09_BACKEND_TECH_POINTS_AND_TEST_REPORT.md` 的环境说明），不是接口错误 |
| 开课 409 | 课堂还没有脚本节点（`status != ready` 或没跑过 `/reconstruct`） |
| `resume` 409 | 当前没有主线快照（未打断或已恢复） |
| 调 `/next` 后 `session.current_node_index` 比返回的 `node.node_index` 大 1 | 设计如此，见 4.1 |
| CORS 预检失败 | 前端开发端口需在 `CORS_ORIGINS` 内；只允许 GET/POST/PUT/PATCH |
| 浏览器缓存旧 `/preview` 资源 | 后端已对 `/preview` 与 `/preview-assets/*` 加 `Cache-Control: no-store` |

> 接口契约如有新增字段（例如后续加 DELETE 类接口），成员 2 会先更新本文档并在群里同步，再改 `app/schemas`。





