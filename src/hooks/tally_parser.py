"""
Tally 数据解析钩子

这个程序负责将 Tally (tally.so) 表单提交的原始数据转换为标准格式。
当表单的题目有变化时，只需要修改 config.json 中的 tally.field_ids。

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
    "source": "tally",
    "tally_form_id": "表单ID",
    "tally_response_id": "答卷编号"
}

Tally Webhook 数据示例：
{
    "eventId": "evt_xxx",
    "createdAt": "2023-01-01T12:00:00.000Z",
    "data": {
        "responseId": "resp_xxx",
        "fields": [
            {"key": "question_1", "label": "班级", "type": "input", "value": "高一十三班"},
            {"key": "question_2", "label": "姓名", "type": "input", "value": "小明"},
            {"key": "question_3", "label": "投稿内容", "type": "textarea", "value": "我喜欢小红"}
        ]
    }
}

Tally 答卷数据示例（API /forms/{id}/submissions 返回的记录经客户端转换后）：
{
    "responseId": "resp_xxx",
    "submissionId": "subm_xxx",
    "createdAt": "2023-01-01T12:00:00.000Z",
    "fields": [
        {"key": "question_1", "label": "班级", "type": "input", "value": "高一十三班"},
        ...
    ]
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
# Tally 字段映射配置
# ========================================

# 默认字段 key（config.json 未配置 tally.field_ids 时的兜底值）
# Tally 字段 key 为 question_1, question_2, ...（按题目顺序编号）
FIELD_CLASS_DEFAULT = "question_1"        # 班级字段 key
FIELD_NAME_DEFAULT = "question_2"         # 姓名字段 key
FIELD_CONTENT_DEFAULT = "question_3"      # 投稿内容字段 key


def get_field_ids() -> Dict[str, str]:
    """
    动态读取 Tally 字段映射配置

    每次解析时从 config 读取，保证前端保存 field_ids 后热更新立即生效
    （无需重启服务）。配置缺失或值为 null 时回退到默认值。

    Returns:
        {"class": ..., "name": ..., "content": ...} 字段 key 字典
    """
    field_ids = config.tally.get("field_ids", {}) or {}
    return {
        "class": field_ids.get("class") or FIELD_CLASS_DEFAULT,
        "name": field_ids.get("name") or FIELD_NAME_DEFAULT,
        "content": field_ids.get("content") or FIELD_CONTENT_DEFAULT,
        # 栏目/附件可选：空串或未配置时归一化为 None，解析器跳过提取
        "category": field_ids.get("category") or None,
        "attachment": field_ids.get("attachment") or None,
    }


def _extract_fields_map(raw_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    从 Tally 原始数据中提取 字段key -> 值 映射

    Tally Webhook / 答卷数据中，答案位于 data.fields（或顶层 fields）数组中：
    [{"key": "question_1", "label": "班级", "value": "高一十三班"}, ...]

    Args:
        raw_data: Tally 原始数据

    Returns:
        {"question_1": "高一十三班", ...} 字段映射
    """
    data = raw_data
    if isinstance(raw_data.get("data"), dict):
        data = raw_data["data"]

    fields_map: Dict[str, Any] = {}
    fields = data.get("fields") or []
    if isinstance(fields, list):
        for field in fields:
            if not isinstance(field, dict):
                continue
            key = field.get("key")
            if not key:
                continue
            fields_map[key] = field.get("value")

    return fields_map


def parse_tally_push(raw_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    解析 Tally Webhook / 答卷数据的原始数据

    【修改配置来适配你的表单】
    如果表单题目与默认配置不一致，修改 config.json：
    {
        "tally": {
            "field_ids": {
                "class": "question_1",   // 班级字段 key
                "name": "question_2",    // 姓名字段 key
                "content": "question_3"  // 投稿内容字段 key
            }
        }
    }

    Args:
        raw_data: Tally 推送的原始数据（Webhook 或 API 答卷记录）

    Returns:
        结构化的解析结果（标准格式 + source/tally_form_id/tally_response_id）

    Raises:
        ValueError: 必要字段缺失
    """
    logger.info("开始解析 Tally 数据...")

    # ========================================
    # 数据提取
    # ========================================

    # 动态读取字段映射（支持热更新，前端保存 field_ids 后立即生效）
    field_ids = get_field_ids()
    fields_map = _extract_fields_map(raw_data)

    # data 层（Webhook 格式有 data 嵌套，答卷格式直接平铺）
    data = raw_data
    if isinstance(raw_data.get("data"), dict):
        data = raw_data["data"]

    # 提取投稿内容（必须）
    content = _safe_str(fields_map.get(field_ids["content"]))
    if not content:
        # 调试信息：打印所有可用字段
        available_fields = list(fields_map.keys())
        logger.error(f"字段 '{field_ids['content']}' 未找到！可用字段：{available_fields}")
        raise ValueError(f"投稿内容不能为空（字段 key: {field_ids['content']}，可用字段：{', '.join(available_fields)}...)")

    # 提取班级和姓名
    class_name = _safe_str(fields_map.get(field_ids["class"]))
    user_name = _safe_str(fields_map.get(field_ids["name"]))

    # 提取投稿栏目（可选，表单中"投稿栏目"题，如 表白墙/失物招领）
    category = None
    if field_ids.get("category"):
        category = _safe_str(fields_map.get(field_ids["category"]))

    # 提取附件（可选，表单中"附件上传"题，保留原始值交给下载服务处理）
    attachments = []
    if field_ids.get("attachment"):
        raw_att = fields_map.get(field_ids["attachment"])
        if isinstance(raw_att, str):
            raw_att = raw_att.strip()
        if raw_att not in (None, ""):
            attachments = raw_att if isinstance(raw_att, list) else [raw_att]

    # 提取提交信息（Tally 时间为 ISO 8601 格式，如 2023-01-01T12:00:00.000Z）
    submit_time = _safe_str(data.get("createdAt")) or _safe_str(raw_data.get("createdAt"))

    # 提取表单元数据
    form_id = _safe_str(raw_data.get("formId")) or _safe_str(data.get("formId"))
    response_id = _safe_str(data.get("responseId"))

    # 构建标题
    if class_name and user_name:
        title = f"{class_name}-{user_name}的投稿"
    elif user_name:
        title = f"{user_name}的投稿"
    elif class_name:
        title = f"{class_name}的投稿"
    else:
        title = f"投稿-{response_id or submit_time or '未知'}"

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
        "source": "tally",
        "tally_form_id": form_id,
        "tally_response_id": response_id,
        "raw_data": raw_data,
    }

    logger.info(f"解析完成 - 标题: {title}")
    return result


def parse_tally_records(records: Any) -> List[Dict[str, Any]]:
    """
    从 Tally API 答卷数据批量解析多条记录

    用于批量同步历史答卷，数据来源：
    TallyClient.get_responses()（GET /forms/{formId}/submissions）

    Args:
        records: 答卷列表（每张答卷含 fields 数组 + responseId/createdAt）
                 兼容直接传入接口响应（字典，内部含 data 列表）

    Returns:
        标准格式的解析结果列表
    """
    logger.info("从 Tally API 解析数据...")

    # 防御性处理：兼容传入接口响应字典的情况
    if isinstance(records, dict):
        records = records.get("data", records)
        for key in ("data", "records", "list"):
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
            parsed = parse_tally_push(record)
            parsed_records.append(parsed)
        except ValueError as e:
            logger.warning(f"跳过无效答卷 {record.get('responseId')}: {e}")
            continue

    logger.info(f"成功解析 {len(parsed_records)} 条记录")
    return parsed_records


# ========================================
# 调试/测试用
# ========================================

if __name__ == "__main__":
    # 使用模拟 Webhook 数据测试
    field_ids = get_field_ids()
    mock_webhook_data = {
        "eventId": "evt_xxx",
        "createdAt": "2023-01-01T12:00:00.000Z",
        "data": {
            "responseId": "resp_xxx",
            "formId": "mXy3Z1",
            "fields": [
                {"key": field_ids["class"], "label": "班级", "type": "input", "value": "高一十三班"},
                {"key": field_ids["name"], "label": "姓名", "type": "input", "value": "小明"},
                {"key": field_ids["content"], "label": "投稿内容", "type": "textarea", "value": "我喜欢小红"},
            ],
        },
    }

    print("=" * 60)
    print("使用模拟 Webhook 数据测试")
    print("=" * 60)

    result = parse_tally_push(mock_webhook_data)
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
    print(f"  表单ID: {result['tally_form_id']}")
    print(f"  答卷编号: {result['tally_response_id']}")
