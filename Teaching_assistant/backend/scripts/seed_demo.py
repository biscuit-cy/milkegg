"""写入两套匿名演示课堂（高数换元积分、C 语言指针），供本地演示与端到端验收复用。

脚本完全走公开的业务服务：课件解析 → 逐字稿导入 → 板书入库 → 时间轴对齐 → 双轨脚本重建，
因此产出的课堂状态与前端真实上传素材的链路一致。重复执行时已存在的演示课程会被跳过。
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from typing import Literal

from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches, Pt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.database import build_engine, init_db
from app.models import ConfusionMarker, Course
from app.providers import Providers, get_providers
from app.schemas.catalog import CourseCreate, LessonCreate
from app.schemas.ingest import SegmentInput, TranscriptInput
from app.services import catalog
from app.services.alignment import engine as alignment
from app.services.ingest import audio, board_photo, slides
from app.services.reconstruction import builder

SEGMENT_START_MS = (0, 12000, 24000, 36000)
SEGMENT_SPAN_MS = 9000
BOARD_CAPTURED_AT_MS = 14000
MARKER_TIMESTAMP_MS = 18000


@dataclass(frozen=True, slots=True)
class DemoLesson:
    """一套匿名演示课堂的固定素材描述。"""

    course: str
    subject: Literal["math", "programming"]
    title: str
    marker: str
    syllabus: str
    slides: tuple[str, ...]
    transcript: tuple[str, ...]


MATH_SLIDES = (
    (
        "观察根式\n"
        "例：计算 ∫₀¹ √(1-x²) dx\n"
        "被积函数是一个根式，根号内是 1 减去 x 的平方。\n"
        "这种结构对应单位圆 x²+y²=1 的一段弧，可以借助圆的面积来理解。"
    ),
    (
        "换元上下限\n"
        "令 x = sin t，则 dx = cos t dt。\n"
        "上下限同步改写：x 从 0 变到 1，新变量 t 就从 0 变到 π/2。\n"
        "两个端点分别代入换元关系，得到 t 的边界。"
    ),
    (
        "余弦的符号\n"
        "√(1 - sin²t) = √(cos²t) = |cos t|。\n"
        "在区间 0 ≤ t ≤ π/2 上 cos t ≥ 0，平方根取非负值，绝对值可以直接去掉。\n"
        "于是根式化简为 cos t。"
    ),
    (
        "积分结果\n"
        "降幂公式：cos²t = (1 + cos 2t) ÷ 2。\n"
        "代入端点求值，正弦项相消，只剩区间长度的一半。\n"
        "结论 I = π/4。"
    ),
)

MATH_TRANSCRIPT = (
    (
        "这节课我们把定积分的换元积分法走一遍。先看例题，被积函数是根号下一减 x 平方，"
        "这个结构其实对应单位圆的一段弧。"
    ),
    (
        "接下来做换元。我们令 x 等于 sin t，那么 dx 就等于 cos t dt。"
        "注意上下限要同步改写：当 x 从零变到一，对应的 t 就从零变到二分之派。"
    ),
    (
        "根号里面换掉 sin 平方以后，一减 sin 平方等于 cos 平方，开出来是 cos t 的绝对值。"
        "因为 t 落在零到二分之派的区间上，cos t 大于等于零，所以绝对值可以去掉。"
    ),
    (
        "最后一步做降幂，cos 平方写成二分之一加 cos 二 t 再除以二，"
        "代入端点以后正弦项相消，积分值就是四分之派。"
    ),
)

C_SLIDES = (
    (
        "首元素地址\n"
        "int a[] = {10, 20, 30};\n"
        "int *p = a;\n"
        "此时 p 指向数组的第一个元素，*p 的值是 10。\n"
        "数组名在大多数表达式里会退化为首元素地址。"
    ),
    (
        "指针步长\n"
        "指针加一移动的单位是一个元素，而不是一个字节。\n"
        "对 int 指针来说，每次加一跳过 sizeof(int) 个字节。\n"
        "因此 p + 1 指向第二个元素。"
    ),
    (
        "解引用与输出\n"
        "*(p + 1) 先把地址移动到下一个元素，再取出该位置上的整数。\n"
        "printf 输出这个整数，得到 20。\n"
        "先编译运行，再对照输出检查结果。"
    ),
    (
        "尾后指针\n"
        "含 3 个元素的数组可以取尾后指针 a + 3。\n"
        "遍历时到达尾后指针就应停止读取。\n"
        "尾后指针本身不能解引用。"
    ),
)

C_TRANSCRIPT = (
    (
        "我们先看这段代码。数组 a 存了十、二十、三十三个整数，指针 p 指向数组名，"
        "也就是第一个元素的地址。解引用 p 取到的值就是十。"
    ),
    (
        "指针加一到底跨过多少呢？它的单位是一个元素，不是字节。"
        "对 int 指针来说，每次加一跳过的字节数是 sizeof(int)，所以 p 加一指向第二个元素。"
    ),
    (
        "接下来解引用并输出：先把地址移动到下一个元素，再取出那个位置上的整数，"
        "用 printf 打印出来，得到的结果是二十。"
    ),
    (
        "最后看尾后指针。三个元素的数组可以取到 a 加三这个位置，"
        "遍历到它就停下来，不能再解引用。"
    ),
)

DEMOS: tuple[DemoLesson, ...] = (
    DemoLesson(
        course="高等数学示例课",
        subject="math",
        title="第3讲：定积分的换元积分法",
        marker="换元后上下限为什么要跟着一起变？",
        syllabus="换元积分法：根式被积函数的变量替换、上下限同步改写与非负取值讨论。",
        slides=MATH_SLIDES,
        transcript=MATH_TRANSCRIPT,
    ),
    DemoLesson(
        course="C语言示例课",
        subject="programming",
        title="第5讲：指针与数组入门",
        marker="指针加一为什么只移动一个元素？",
        syllabus="数组与指针：首元素地址、指针算术的步长单位、解引用取值与尾后指针。",
        slides=C_SLIDES,
        transcript=C_TRANSCRIPT,
    ),
)


def _demo_slides(demo: DemoLesson) -> bytes:
    """把演示页文本渲染成一份四页 PPTX 讲义。"""
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    layout = presentation.slide_layouts[5]
    for text in demo.slides:
        heading, *body = text.splitlines()
        slide = presentation.slides.add_slide(layout)
        if slide.shapes.title is not None:
            slide.shapes.title.text = heading
        box = slide.shapes.add_textbox(Inches(0.9), Inches(1.9), Inches(11.4), Inches(4.6))
        frame = box.text_frame
        frame.word_wrap = True
        for row, line in enumerate(body):
            paragraph = frame.paragraphs[0] if row == 0 else frame.add_paragraph()
            paragraph.text = line
            paragraph.font.size = Pt(18)
    buffer = BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _demo_board() -> bytes:
    """生成一张白底手绘风格的匿名板书照片。"""
    image = Image.new("RGB", (720, 450), "#f7f9fc")
    draw = ImageDraw.Draw(image)
    draw.rectangle((28, 28, 692, 422), outline="#173254", width=5)
    for row in range(4):
        y = 102 + row * 76
        draw.line((72, y, 604 - row * 72, y), fill="#173254", width=7)
    draw.line((104, 132, 596, 338), fill="#b6483c", width=6)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _demo_transcript(demo: DemoLesson) -> TranscriptInput:
    """把四段匿名口述稿包装成逐字稿导入载荷。"""
    return TranscriptInput(
        segments=[
            SegmentInput(start_ms=start, end_ms=start + SEGMENT_SPAN_MS, text=text)
            for start, text in zip(SEGMENT_START_MS, demo.transcript, strict=True)
        ],
        mode="replace",
    )


async def _seed_demo_lesson(
    db: AsyncSession,
    settings: Settings,
    providers: Providers,
    demo: DemoLesson,
) -> str:
    """导入一套演示课堂的素材、对齐时间轴并重建双轨脚本。"""
    storage = settings.storage_path
    course = await catalog.create_course(
        db,
        CourseCreate(title=demo.course, subject_type=demo.subject, syllabus_text=demo.syllabus),
    )
    lesson = await catalog.create_lesson(db, course.id, LessonCreate(title=demo.title))
    await slides.ingest_slides_batch(
        db,
        lesson,
        storage,
        [(".pptx", _demo_slides(demo))],
        providers,
    )
    await audio.import_transcript(db, lesson, _demo_transcript(demo))
    await board_photo.ingest_board_photos_batch(
        db,
        lesson,
        storage,
        [(_demo_board(), BOARD_CAPTURED_AT_MS)],
        providers,
    )
    db.add(
        ConfusionMarker(
            lesson_id=lesson.id,
            timestamp_ms=MARKER_TIMESTAMP_MS,
            note=demo.marker,
        )
    )
    await db.commit()
    await alignment.run_alignment(db, lesson, providers, storage)
    nodes = await builder.rebuild(db, lesson, providers.llm)
    if not nodes:
        raise RuntimeError(f"演示课堂「{demo.title}」未生成教学脚本")
    return lesson.id


async def seed_demo(settings: Settings) -> list[str]:
    """幂等写入全部演示课堂，返回本次新建的课堂 ID 列表。"""
    engine = build_engine(settings)
    providers = get_providers(settings)
    try:
        await init_db(engine)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            existing = set(await db.scalars(select(Course.title)))
            created: list[str] = []
            for demo in DEMOS:
                if demo.course in existing:
                    continue
                created.append(await _seed_demo_lesson(db, settings, providers, demo))
            return created
    finally:
        await providers.close()
        await engine.dispose()


def main() -> None:
    """命令行入口：在 backend 目录执行 python -m scripts.seed_demo。"""
    import asyncio

    created = asyncio.run(seed_demo(get_settings()))
    if created:
        print("已写入演示课堂：" + ", ".join(created))
    else:
        print("演示课堂已存在，无需重复写入。")


if __name__ == "__main__":
    main()
