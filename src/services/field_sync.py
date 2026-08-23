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
        fields.append({
            "value": f"q{position}",
            "label": question.get("q_title") or f"题目{position}",
            "type": str(question.get("q_type", "")),
        })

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
