"""
HyaPress 目录服务

负责 HyaPress 本地目录的管理与投稿内容的 Markdown 导出。

目录结构（base_dir 缺省为系统文档目录下的 HyaPress 文件夹，不存在时自动创建）：
    HyaPress/
    ├── OutPut/          # 导出的投稿 .md 文件
    │   └── 2026-W41/    # 以周为区分的日期（ISO 周编号）
    └── Saved/           # 上传附件的归档
        └── 2026-W41/

约定：
- 附件归档：附件下载成功后，按「班级+姓名+栏目+投稿时间」重命名，
  整理到 Saved/对应周/ 目录（原文件仍保留在 attachment.save_dir 供后台预览）
- 栏目使用 A/B/C/D 区分：栏目值为字母（A-D）时直接使用；
  为栏目名称时按 config.json 的 hyapress.categories（字母→栏目名）反向查找；
  未配置映射的栏目保留原值，空栏目显示为 "?"
- 导出格式（每条投稿一个区块，区块之间以分隔符和换行区分）：
  ***班级*** *姓名* **栏目**
   正文
  ---

配置（hyapress 段，支持热更新）：
{
    "hyapress": {
        "enabled": true,          // 是否启用 HyaPress 归档与导出
        "base_dir": "",           // HyaPress 根目录，留空 = 文档目录/HyaPress
        "categories": {           // 栏目字母映射（字母→栏目名）
            "A": "表白墙",
            "B": "失物招领",
            "C": "社团活动",
            "D": "其他"
        }
    }
}
"""

import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.config import Config

logger = logging.getLogger(__name__)

# 栏目字母的默认映射（config.json 未配置 hyapress.categories 时的兜底值）
DEFAULT_CATEGORY_LETTERS: Dict[str, str] = {
    "A": "表白墙",
    "B": "失物招领",
    "C": "社团活动",
    "D": "其他",
}

# 空栏目在导出内容中的占位符
UNKNOWN_CATEGORY_DISPLAY = "?"

# 时间解析格式（tduck/问卷星 为 "2026-03-14 00:14:05"，Tally 为 ISO8601）
_TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
)


def is_enabled() -> bool:
    """HyaPress 功能是否启用（每次动态读取配置，支持热更新）"""
    return bool(Config().hyapress.get("enabled", True))


def get_base_dir() -> Path:
    """
    获取 HyaPress 根目录（每次动态读取配置，支持热更新）

    base_dir 未配置时使用系统文档目录（~/Documents）下的 HyaPress 文件夹，
    目录不存在时自动创建（含 OutPut / Saved 子目录）。

    Returns:
        HyaPress 根目录 Path
    """
    base = str(Config().hyapress.get("base_dir", "") or "").strip()
    if base:
        path = Path(base).expanduser()
    else:
        path = Path.home() / "Documents" / "HyaPress"
    path.mkdir(parents=True, exist_ok=True)
    return path


def week_folder_name(dt: datetime) -> str:
    """
    计算以周为区分的日期文件夹名（ISO 周编号）

    Args:
        dt: 时间

    Returns:
        形如 "2026-W41" 的文件夹名
    """
    iso = dt.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def get_output_dir(week: Optional[str] = None) -> Path:
    """
    获取导出目录 HyaPress/OutPut/<周>/（不存在时自动创建）

    Args:
        week: 周文件夹名，缺省为当前周

    Returns:
        导出目录 Path
    """
    if not week:
        week = week_folder_name(datetime.now())
    path = get_base_dir() / "OutPut" / week
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_saved_dir(week: Optional[str] = None) -> Path:
    """
    获取附件归档目录 HyaPress/Saved/<周>/（不存在时自动创建）

    Args:
        week: 周文件夹名，缺省为当前周

    Returns:
        归档目录 Path
    """
    if not week:
        week = week_folder_name(datetime.now())
    path = get_base_dir() / "Saved" / week
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_category_letter(category: Optional[str]) -> str:
    """
    栏目转字母标识（A/B/C/D）

    规则：
    - 空栏目 → "?"
    - 值本身是 A-D 字母（不区分大小写）→ 直接使用大写字母
    - 值与 hyapress.categories 中的栏目名匹配 → 返回对应字母
    - 未映射的栏目 → 保留原值（不丢失信息）

    Args:
        category: 栏目名（如 表白墙）或字母

    Returns:
        栏目字母标识
    """
    if not category or not str(category).strip():
        return UNKNOWN_CATEGORY_DISPLAY

    value = str(category).strip()

    if len(value) == 1 and value.upper() in DEFAULT_CATEGORY_LETTERS:
        return value.upper()

    letters = dict(DEFAULT_CATEGORY_LETTERS)
    letters.update(Config().hyapress.get("categories", {}) or {})
    for letter, name in letters.items():
        if value == str(name).strip():
            return str(letter).strip().upper() or value

    return value


def _parse_datetime(value: Any) -> Optional[datetime]:
    """
    解析投稿时间字符串

    兼容 "2026-03-14 00:14:05" / "2026-03-14T00:14:05(.000Z)" 等格式。

    Args:
        value: 时间字符串

    Returns:
        datetime，解析失败返回 None
    """
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip().replace("Z", "").split(".")[0]
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def post_datetime(post) -> datetime:
    """
    取投稿的归属时间（用于周文件夹划分）

    优先表单提交时间（submit_time），缺失时回退到入库时间（created_at），
    再缺失则用当前时间。

    Args:
        post: Post 模型实例

    Returns:
        投稿归属时间
    """
    return (
        _parse_datetime(getattr(post, "submit_time", None))
        or getattr(post, "created_at", None)
        or datetime.now()
    )


def _sanitize_component(name: str) -> str:
    """
    清理文件名中的单个组成部分（去除路径分隔符与危险字符）

    Args:
        name: 原始组成部分

    Returns:
        清理后的组成部分
    """
    from src.services.attachment_downloader import _UNSAFE_FILENAME_CHARS

    cleaned = _UNSAFE_FILENAME_CHARS.sub("_", name or "").strip()
    return cleaned or "未知"


def build_post_block(post) -> str:
    """
    将单条投稿转换为导出用的 Markdown 区块

    格式（正文每行前保留一个空格）：
        ***班级*** *姓名* **栏目**
         正文
        ---

    Args:
        post: Post 模型实例

    Returns:
        Markdown 区块字符串（以 "---" 结尾，不含末尾换行）
    """
    class_name = _sanitize_component(post.class_name or "未知班级")
    user_name = _sanitize_component(post.user_name or "未知姓名")
    category = get_category_letter(post.category)

    header = f"***{class_name}*** *{user_name}* **{category}**"

    content = (post.content or "").strip()
    body = "\n".join(f" {line}" for line in content.splitlines()) if content else " （无内容）"

    return f"{header}\n{body}\n---"


def export_posts(posts: List[Any], run_time: Optional[datetime] = None) -> Dict[str, Any]:
    """
    将投稿导出为 .md 文件到 HyaPress/OutPut/<周>/

    投稿按归属周分组，每周一个 .md 文件；同一次导出的文件共用同一时间戳。
    每条投稿一个区块（***班级*** *姓名* **栏目** / 正文 / ---），
    区块之间以分隔符与换行区分。

    Args:
        posts: Post 模型实例列表
        run_time: 导出时间（用于文件名时间戳，缺省当前时间）

    Returns:
        {"total": 导出投稿数, "files": [{"path", "week", "count"}]}
    """
    run_time = run_time or datetime.now()
    stamp = run_time.strftime("%Y%m%d_%H%M%S")

    # 按周分组，保持投稿时间顺序
    grouped: Dict[str, List[Any]] = {}
    for post in posts:
        week = week_folder_name(post_datetime(post))
        grouped.setdefault(week, []).append(post)

    files = []
    for week, week_posts in grouped.items():
        out_dir = get_output_dir(week)
        target = out_dir / f"投稿导出_{stamp}.md"

        # 同一秒内重复导出时追加序号，避免覆盖
        index = 1
        while target.exists():
            index += 1
            target = out_dir / f"投稿导出_{stamp}_{index}.md"

        blocks = [build_post_block(post) for post in week_posts]
        content = "\n\n".join(blocks) + "\n"
        target.write_text(content, encoding="utf-8")

        logger.info(f"已导出 {len(week_posts)} 条投稿到 {target}")
        files.append({"path": str(target), "week": week, "count": len(week_posts)})

    return {"total": len(posts), "files": files}


def archive_attachments(
    attachments: List[Dict[str, Any]],
    class_name: Optional[str] = None,
    user_name: Optional[str] = None,
    category: Optional[str] = None,
    belong_time: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """
    将已下载的附件归档到 HyaPress/Saved/<周>/

    按「班级+姓名+栏目+投稿时间」重命名（保留原扩展名），
    同名文件自动追加序号。单个附件归档失败不阻断其余附件。

    Args:
        attachments: 附件元信息列表（attachment_downloader 输出，含 path）
        class_name: 班级
        user_name: 姓名
        category: 栏目（转换为字母标识）
        belong_time: 投稿归属时间（用于周文件夹与文件名）

    Returns:
        归档结果列表 [{source, saved_path, saved_name}]（仅成功项）
    """
    if not is_enabled():
        return []
    if not attachments:
        return []

    belong_time = belong_time or datetime.now()
    week = week_folder_name(belong_time)
    saved_dir = get_saved_dir(week)

    from src.services.attachment_downloader import get_save_dir

    source_dir = get_save_dir()

    class_part = _sanitize_component(class_name or "未知班级")
    name_part = _sanitize_component(user_name or "未知姓名")
    category_part = _sanitize_component(get_category_letter(category) or "无栏目")
    time_part = belong_time.strftime("%Y%m%d_%H%M%S")

    results = []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        source_name = att.get("path")
        if not source_name:
            continue
        try:
            source = source_dir / source_name
            if not source.is_file():
                logger.warning(f"附件归档跳过，本地文件不存在: {source_name}")
                continue

            suffix = source.suffix
            base_name = f"{class_part}{name_part}{category_part}{time_part}"

            # 同名文件追加序号，避免覆盖
            target = saved_dir / f"{base_name}{suffix}"
            index = 1
            while target.exists():
                target = saved_dir / f"{base_name}_{index}{suffix}"
                index += 1

            shutil.copy2(source, target)

            att["saved_name"] = target.name
            att["saved_path"] = str(target)
            results.append({
                "source": source_name,
                "saved_path": str(target),
                "saved_name": target.name,
            })
            logger.info(f"附件已归档: {source_name} -> {target}")
        except Exception as e:
            logger.warning(f"附件归档失败: {source_name}: {e}")

    logger.info(f"附件归档完成: {len(results)}/{len(attachments)} 个成功（{week}）")
    return results
