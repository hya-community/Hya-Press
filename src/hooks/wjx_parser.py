"""
问卷星数据解析钩子

这个程序负责将问卷星 (wjx.cn) 提交的原始数据转换为标准格式。
当问卷的题目顺序有变化时，只需要修改 config.json 中的 wjx.field_ids。

标准输出格式：
{
    "title": "投稿标题",
    "content": "投稿内容（用户输入的原始内容）",
    "class_name": "班级",
    "user_name": "姓名",
    "wx_nickname": "微信昵称",
    "wx_openid": "微信openid",
    "submit_address": "提交地点",
    "submit_time": "提交时间",
    "tags": ["标签1", "标签2"],
    "category": "投稿栏目（如 表白墙/失物招领）",
    "attachments": ["附件URL或原始值列表"],
    "source": "wjx",
    "wjx_activity": "问卷ID",
    "wjx_joinid": "答卷编号"
}

问卷星数据推送（Webhook）数据示例：
{
    "activity": "5657754",              // 问卷 ID
    "name": "问卷名称",
    "timetaken": "528",                 // 答题用时（秒）
    "submittime": "2026-03-14 00:14:05",// 提交时间
    "joinid": "101812480275",           // 答卷编号
    "totalvalue": "15",                 // 总分
    "sign": "",
    "q1": "高一十三班",                 // 题目标识为 q1, q2, ...（按题目顺序）
    "q2": "小明",
    "q3": "我喜欢小红"
}
"""

from typing import Dict, Any, List
import logging
from src.config import config

logger = logging.getLogger(__name__)


def _safe_str(value: Any) -> str | None:
    """
    安全地将值转换为字符串，处理各种异常情况

    Args:
        value: 任意类型的值

    Returns:
        处理后的字符串，如果为空则返回 None
    """
    if value is None:
        return None
    try:
        result = str(value).strip()
        return result if result else None
    except Exception:
        return None


# ========================================
# 问卷星字段映射配置
# ========================================

# 默认题目编号（config.json 未配置 wjx.field_ids 时的兜底值）
# 问卷星推送数据的题目标识为 q1, q2, ...（按题目顺序编号）
FIELD_CLASS_DEFAULT = "q1"        # 班级字段 ID
FIELD_NAME_DEFAULT = "q2"         # 姓名字段 ID
FIELD_CONTENT_DEFAULT = "q3"      # 投稿内容字段 ID


def get_field_ids() -> Dict[str, str]:
    """
    动态读取问卷星字段映射配置

    每次解析时从 config 读取，保证前端保存 field_ids 后热更新立即生效
    （无需重启服务）。配置缺失或值为 null 时回退到默认值。

    Returns:
        {"class": ..., "name": ..., "content": ...} 题目编号字典
    """
    field_ids = config.wjx.get("field_ids", {}) or {}
    return {
        "class": field_ids.get("class") or FIELD_CLASS_DEFAULT,
        "name": field_ids.get("name") or FIELD_NAME_DEFAULT,
        "content": field_ids.get("content") or FIELD_CONTENT_DEFAULT,
        # 栏目/附件可选：空串或未配置时归一化为 None，解析器跳过提取
        "category": field_ids.get("category") or None,
        "attachment": field_ids.get("attachment") or None,
    }


def parse_wjx_push(raw_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    解析问卷星数据推送（Webhook）的原始数据

    【修改配置来适配你的问卷】
    如果问卷题目顺序与默认配置不一致，修改 config.json：
    {
        "wjx": {
            "field_ids": {
                "class": "q1",     // 班级题目编号
                "name": "q2",      // 姓名题目编号
                "content": "q3"    // 投稿内容题目编号
            }
        }
    }

    问卷星数据推送数据结构：
    {
        // 题目答案（直接在顶层，题目标识为 q1, q2, ...）
        "q1": "高一十三班",
        "q2": "小明",
        "q3": "投稿内容",

        // 元数据
        "activity": "5657754",              // 问卷 ID
        "joinid": "101812480275",           // 答卷编号
        "name": "问卷名称",
        "submittime": "2026-03-14 00:14:05",// 提交时间
        "totalvalue": "15",
        "timetaken": "528",
        "sign": ""
    }

    Args:
        raw_data: 问卷星数据推送发送的原始数据

    Returns:
        结构化的解析结果（标准格式 + source/wjx_activity/wjx_joinid）

    Raises:
        ValueError: 必要字段缺失
    """
    logger.info("开始解析问卷星数据...")

    # ========================================
    # 数据提取
    # ========================================

    # 动态读取字段映射（支持热更新，前端保存 field_ids 后立即生效）
    field_ids = get_field_ids()

    # 提取投稿内容（必须）
    content = _safe_str(raw_data.get(field_ids["content"]))
    if not content:
        # 调试信息：打印所有可用字段
        available_fields = list(raw_data.keys())
        logger.error(f"字段 '{field_ids['content']}' 未找到！可用字段：{available_fields}")
        raise ValueError(f"投稿内容不能为空（题目 ID: {field_ids['content']}，可用字段：{', '.join(available_fields)}...)")

    # 提取班级和姓名
    class_name = _safe_str(raw_data.get(field_ids["class"]))
    user_name = _safe_str(raw_data.get(field_ids["name"]))

    # 提取投稿栏目（可选，问卷中"投稿栏目"题，如 表白墙/失物招领）
    category = None
    if field_ids.get("category"):
        category = _safe_str(raw_data.get(field_ids["category"]))

    # 提取附件（可选，问卷中"附件上传"题，保留原始值交给下载服务处理）
    attachments = []
    if field_ids.get("attachment"):
        raw_att = raw_data.get(field_ids["attachment"])
        if isinstance(raw_att, str):
            raw_att = raw_att.strip()
        if raw_att not in (None, ""):
            attachments = raw_att if isinstance(raw_att, list) else [raw_att]

    # 提取提交信息
    submit_time = _safe_str(raw_data.get("submittime"))

    # 提取问卷元数据
    activity = _safe_str(raw_data.get("activity"))
    joinid = _safe_str(raw_data.get("joinid"))

    # 构建标题
    if class_name and user_name:
        title = f"{class_name}-{user_name}的投稿"
    elif user_name:
        title = f"{user_name}的投稿"
    elif class_name:
        title = f"{class_name}的投稿"
    else:
        title = f"投稿-{joinid or submit_time or '未知'}"

    # 栏目前缀：标题变为「【栏目】班级-姓名投稿」
    if category:
        title = f"【{category}】{title}"

    # 提取标签（可选，可以根据班级自动分类）
    tags = []
    if class_name:
        tags.append(class_name)
    if category:
        tags.append(category)

    # ========================================
    # 返回结构化数据
    # ========================================

    result = {
        "title": title,
        "content": content,
        "class_name": class_name,
        "user_name": user_name,
        "wx_nickname": None,
        "wx_openid": None,
        "wx_avatar": None,
        "submit_address": None,
        "submit_time": submit_time,
        "tags": tags,
        "category": category,
        "attachments": attachments,
        "source": "wjx",
        "wjx_activity": activity,
        "wjx_joinid": joinid,
        "raw_data": raw_data,
    }

    logger.info(f"解析完成 - 标题: {title}")
    return result


def parse_wjx_records(records: Any) -> List[Dict[str, Any]]:
    """
    从问卷星开放平台答卷数据批量解析多条记录

    用于批量同步历史答卷，数据来源：
    WjxClient.get_responses()（action=1001002）

    Args:
        records: 答卷列表（每张答卷含 q1..qn 答案 + joinid/submittime）
                 兼容直接传入接口响应（字典，内部含记录列表）

    Returns:
        标准格式的解析结果列表
    """
    logger.info("从问卷星 API 解析数据...")

    # 防御性处理：兼容传入接口响应字典的情况
    if isinstance(records, dict):
        records = records.get("data", records)
        for key in ("records", "list", "data"):
            if isinstance(records, dict) and isinstance(records.get(key), list):
                records = records[key]
                break

    if not isinstance(records, list):
        logger.warning(f"无法识别的答卷数据: {type(records)}")
        return []

    parsed_records = []
    for record in records:
        if not isinstance(record, dict):
            continue
        try:
            parsed = parse_wjx_push(record)
            parsed_records.append(parsed)
        except ValueError as e:
            logger.warning(f"跳过无效答卷 {record.get('joinid')}: {e}")
            continue

    logger.info(f"成功解析 {len(parsed_records)} 条记录")
    return parsed_records


# ========================================
# 调试/测试用
# ========================================

if __name__ == "__main__":
    # 使用模拟数据推送测试
    field_ids = get_field_ids()
    mock_push_data = {
        "activity": "5657754",
        "name": "校园墙投稿问卷",
        "timetaken": "528",
        "submittime": "2026-03-14 00:14:05",
        "joinid": "101812480275",
        "totalvalue": "15",
        "sign": "",
        field_ids["class"]: "高一十三班",
        field_ids["name"]: "小明",
        field_ids["content"]: "我喜欢小红",
    }

    print("=" * 60)
    print("使用模拟数据推送测试")
    print("=" * 60)

    result = parse_wjx_push(mock_push_data)
    print("\n解析结果:")
    print(f"  标题: {result['title']}")
    print(f"  内容: {result['content']}")
    print(f"  班级: {result['class_name']}")
    print(f"  姓名: {result['user_name']}")
    print(f"  提交时间: {result['submit_time']}")
    print(f"  标签: {result['tags']}")
    print(f"  栏目: {result['category']}")
    print(f"  附件: {result['attachments']}")
    print(f"  来源: {result['source']}")
    print(f"  问卷ID: {result['wjx_activity']}")
    print(f"  答卷编号: {result['wjx_joinid']}")
