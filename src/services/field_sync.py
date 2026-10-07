"""
表单字段同步服务

提供表单平台字段列表的标准化与角色映射建议，供「字段同步」功能使用：

- build_wjx_field_list(): 把问卷星问卷题目信息转换为标准字段列表
  （与 tduck 的 get_form_fields() 返回结构对齐）
- suggest_field_mapping(): 根据字段 label 关键词自动猜测角色映射
  （class=班级 / name=姓名 / content=投稿内容 / category=投稿栏目 / attachment=附件）

字段映射保存由 /api/config/update 写入 config.json 的 field_ids 并热更新，
解析器（hooks/questionnaire_parser.py / hooks/wjx_parser.py）每次解析时
动态读取，保存后立即生效。
"""

from typing import Dict, Any, List, Optional

# 常见表单平台在字段定义中存放选项列表的键名
_OPTION_LIST_KEYS = (
    "options", "optionList", "option_list", "choices",
    "selectItems", "select_items", "items", "q_options",
)

# 选项条目（dict 形态）中存放选项文本的键名（按优先级）
_OPTION_LABEL_KEYS = ("label", "title", "name", "text", "value")

# 栏目字母标识（栏目使用 ABCD 区分，超过 4 个选项时顺延）
_CATEGORY_LETTERS = "ABCDEFGH"


def extract_field_options(field: Dict[str, Any]) -> List[str]:
    """
    从字段定义中提取选项文本列表（单选/多选/下拉题）

    兼容各平台的常见形态：
    - 选项列表在 options/optionList/choices/items 等键下
    - 条目为字符串，或为包含 label/title/name/text/value 键的 dict

    Args:
        field: 字段定义（{value, label, type, options?...}）

    Returns:
        选项文本列表（去重保序），无选项时返回空列表
    """
    if not isinstance(field, dict):
        return []

    for key in _OPTION_LIST_KEYS:
        raw = field.get(key)
        if isinstance(raw, dict):
            # 兼容 {"options": [...]} 嵌套包裹的形态
            for inner in _OPTION_LIST_KEYS:
                if isinstance(raw.get(inner), list):
                    raw = raw[inner]
                    break
        if not isinstance(raw, list) or not raw:
            continue

        labels: List[str] = []
        for item in raw:
            if isinstance(item, str) and item.strip():
                labels.append(item.strip())
            elif isinstance(item, dict):
                for label_key in _OPTION_LABEL_KEYS:
                    value = item.get(label_key)
                    if isinstance(value, str) and value.strip():
                        labels.append(value.strip())
                        break

        if labels:
            return list(dict.fromkeys(labels))  # 去重保序

    return []


def build_category_letters(
    fields: List[Dict[str, Any]], category_value: Optional[str]
) -> Dict[str, str]:
    """
    为栏目字段生成「字母 → 栏目名」映射（栏目使用 ABCD 区分）

    按栏目题选项的顺序依次分配字母：第 1 个选项 → A，第 2 个 → B，
    第 3 个 → C，第 4 个 → D（更多选项时按字母表顺延）。

    Args:
        fields: 标准字段列表（[{value, label, type, options?}]）
        category_value: 栏目字段的 ID（config 中 field_ids.category 或映射建议）

    Returns:
        {"A": "表白墙", "B": "失物招领", ...}；找不到字段或无选项时返回空字典
    """
    if not category_value:
        return {}

    for field in fields:
        if not isinstance(field, dict) or field.get("value") != category_value:
            continue
        options = extract_field_options(field)
        return {
            letter: name
            for letter, name in zip(_CATEGORY_LETTERS, options)
        }

    return {}


def build_category_letters_from_values(values: List[Any]) -> Dict[str, str]:
    """
    按栏目值的首次出现顺序生成「字母 → 栏目名」映射（回退方案）

    当表单接口不提供栏目题的选项列表（如 Tally 的 /questions 端点），
    且完整表单定义也拿不到选项时，用已入库投稿的栏目值推断：
    第 1 个出现的栏目值 → A，第 2 个 → B，依次类推。

    Args:
        values: 栏目值列表（按提交时间先后排序效果最佳）

    Returns:
        {"A": "雅园·杂谈", ...}；无有效值时返回空字典
    """
    seen = list(dict.fromkeys(
        str(v).strip() for v in values if v and str(v).strip()
    ))
    return {
        letter: name
        for letter, name in zip(_CATEGORY_LETTERS, seen)
    }


def build_wjx_field_list(info: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    把问卷星问卷题目信息转换为标准字段列表

    问卷星答卷答案的键为 q1, q2, ...（按答题题目顺序编号，跳过非答题题目），
    编号规则与 WjxClient._decode_response_records 一致：
    - 跳过 q_type 为 1/2 的题目（分页/段落/问卷基础信息元数据）
    - position 从 1 开始递增

    Args:
        info: WjxClient.get_form_info() 返回的问卷数据（含 questions 列表）

    Returns:
        标准字段列表：[{"value": "q1", "label": "班级", "type": "3"}, ...]

    Example:
        >>> build_wjx_field_list({"questions": [
        ...     {"q_index": 1, "q_type": 2, "q_title": "问卷基础信息"},
        ...     {"q_index": 2, "q_type": 3, "q_title": "班级"},
        ... ]})
        [{"value": "q1", "label": "班级", "type": "3"}]
    """
    fields: List[Dict[str, Any]] = []
    position = 0

    for question in info.get("questions") or []:
        if not isinstance(question, dict):
            continue
        # 非答题题目（分页/段落/问卷基础信息元数据）不参与编号
        if question.get("q_type") in (1, 2):
            continue
        position += 1
        entry = {
            "value": f"q{position}",
            "label": question.get("q_title") or f"题目{position}",
            "type": str(question.get("q_type", "")),
        }
        # 单选/多选/下拉题的选项列表（供栏目字段生成 ABCD 对应）
        options = extract_field_options(question)
        if options:
            entry["options"] = options
        fields.append(entry)

    return fields


def suggest_field_mapping(fields: List[Dict[str, Any]]) -> Dict[str, Optional[str]]:
    """
    根据字段 label 关键词自动猜测角色映射

    规则（按字段顺序取首个未占用匹配）：
    - class: label 含「班级」或「班」
    - name:  优先 label 含「姓名」或「名字」且不含「微信」「昵称」的真名；
             否则回退到 label 含「名字」或「昵称」的字段
    - content: label 含「内容」「投稿」「留言」「正文」之一
    - category: label 含「栏目」「分类」「板块」「类别」之一
    - attachment: label 含「附件」「图片」「照片」「文件」「上传」之一

    一个字段只能被一个角色使用；无匹配的角色留空（null）。

    Args:
        fields: 标准字段列表（[{value, label, type}]）

    Returns:
        {"class": value | None, "name": value | None, "content": value | None,
         "category": value | None, "attachment": value | None}
    """
    # 按优先级收集每个角色的候选字段，同角色内保持字段顺序
    candidates: Dict[str, List[str]] = {
        "class": [], "name": [], "content": [], "category": [], "attachment": []
    }
    name_fallback: List[str] = []  # 昵称类字段，仅在无真名时使用

    for field in fields:
        if not isinstance(field, dict):
            continue
        label = str(field.get("label") or "").strip()
        value = field.get("value")
        if not label or not value:
            continue

        # 班级
        if "班级" in label or "班" in label:
            candidates["class"].append(value)

        # 姓名：真名优先；「微信昵称」等昵称类字段仅在无真名时回退使用
        if ("姓名" in label or "名字" in label) and "微信" not in label and "昵称" not in label:
            candidates["name"].append(value)
        elif "名字" in label or "昵称" in label:
            name_fallback.append(value)

        # 投稿栏目（优先级高于投稿内容：避免「投稿栏目」这类含「投稿」的标签被误判为内容）
        if any(kw in label for kw in ("栏目", "分类", "板块", "类别")):
            candidates["category"].append(value)
        # 投稿内容
        elif any(kw in label for kw in ("内容", "投稿", "留言", "正文")):
            candidates["content"].append(value)

        # 附件（图片/文件上传）
        if any(kw in label for kw in ("附件", "图片", "照片", "文件", "上传")):
            candidates["attachment"].append(value)

    used: set = set()
    result: Dict[str, Optional[str]] = {
        "class": None, "name": None, "content": None, "category": None, "attachment": None
    }

    for role in ("class", "name", "content", "category", "attachment"):
        for value in candidates[role]:
            if value in used:
                continue
            result[role] = value
            used.add(value)
            break
        else:
            # name 的真名候选全部被占用时，回退到昵称类字段
            if role == "name":
                for value in name_fallback:
                    if value in used:
                        continue
                    result["name"] = value
                    used.add(value)
                    break

    return result
