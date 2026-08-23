"""
Tally 解析钩子测试

测试 tally_parser.py 的核心功能：
- parse_tally_push: 单条 Webhook / 答卷解析
- parse_tally_records: 批量答卷解析
- 字段映射（class/name/content 对应 question_1/question_2/question_3）
- 标题生成规则
"""

import pytest
from src.hooks.tally_parser import (
    parse_tally_push,
    parse_tally_records,
    get_field_ids,
)

# 模块加载时的字段映射快照（等价于旧的 FIELD_* 常量，保持用例零改动）
_FIELD_IDS = get_field_ids()
FIELD_CLASS = _FIELD_IDS["class"]
FIELD_NAME = _FIELD_IDS["name"]
FIELD_CONTENT = _FIELD_IDS["content"]


def make_webhook_data(
    class_name: str = "高一十三班",
    user_name: str = "小明",
    content: str = "我喜欢小红",
    response_id: str = "resp_123456",
    form_id: str = "mXy3Z1",
    created_at: str = "2023-01-01T12:00:00.000Z",
    **kwargs
) -> dict:
    """
    构建测试用 Tally Webhook 数据

    使用动态字段 key，避免硬编码问题。
    """
    data = {
        "eventId": "evt_xxx",
        "createdAt": created_at,
        "data": {
            "responseId": response_id,
            "formId": form_id,
            "fields": [
                {"key": FIELD_CLASS, "label": "班级", "type": "input", "value": class_name},
                {"key": FIELD_NAME, "label": "姓名", "type": "input", "value": user_name},
                {"key": FIELD_CONTENT, "label": "投稿内容", "type": "textarea", "value": content},
            ],
        },
    }
    data.update(kwargs)
    return data


def make_response_record(
    class_name: str = "高一十三班",
    user_name: str = "小明",
    content: str = "我喜欢小红",
    response_id: str = "resp_123456",
    created_at: str = "2023-01-01T12:00:00.000Z",
) -> dict:
    """
    构建测试用 Tally API 答卷记录（无 data 嵌套、无 eventId）

    Tally API GET /forms/{formId}/responses 返回的记录格式。
    """
    return {
        "responseId": response_id,
        "submissionId": "subm_123456",
        "createdAt": created_at,
        "fields": [
            {"key": FIELD_CLASS, "label": "班级", "type": "input", "value": class_name},
            {"key": FIELD_NAME, "label": "姓名", "type": "input", "value": user_name},
            {"key": FIELD_CONTENT, "label": "投稿内容", "type": "textarea", "value": content},
        ],
    }


class TestParseTallyPush:
    """测试单条 Webhook / 答卷解析"""

    def test_parse_full_webhook(self):
        """测试完整 Webhook 数据解析"""
        result = parse_tally_push(make_webhook_data())

        assert result["title"] == "高一十三班-小明的投稿"
        assert result["content"] == "我喜欢小红"
        assert result["class_name"] == "高一十三班"
        assert result["user_name"] == "小明"
        assert result["submit_time"] == "2023-01-01T12:00:00.000Z"
        assert result["tags"] == ["高一十三班"]
        assert result["source"] == "tally"
        assert result["tally_form_id"] == "mXy3Z1"
        assert result["tally_response_id"] == "resp_123456"

    def test_parse_api_record(self):
        """测试 API 答卷记录（无 data 嵌套）解析"""
        result = parse_tally_push(make_response_record())

        assert result["title"] == "高一十三班-小明的投稿"
        assert result["source"] == "tally"
        assert result["tally_response_id"] == "resp_123456"
        assert result["tally_form_id"] is None  # API 记录无 formId 字段

    def test_parse_missing_content_raises(self):
        """测试缺少投稿内容时抛异常"""
        data = make_webhook_data(content="")
        with pytest.raises(ValueError, match="投稿内容不能为空"):
            parse_tally_push(data)

    def test_parse_missing_content_field_raises(self):
        """测试内容字段 key 不存在时抛异常"""
        data = make_webhook_data()
        # 移除投稿内容字段
        data["data"]["fields"] = [f for f in data["data"]["fields"] if f["key"] != FIELD_CONTENT]
        with pytest.raises(ValueError, match="投稿内容不能为空"):
            parse_tally_push(data)

    def test_title_without_class(self):
        """测试无班级时的标题"""
        data = make_webhook_data(class_name=None)
        result = parse_tally_push(data)
        assert result["title"] == "小明的投稿"
        assert result["tags"] == []

    def test_title_without_name(self):
        """测试无姓名时的标题"""
        data = make_webhook_data(user_name=None)
        result = parse_tally_push(data)
        assert result["title"] == "高一十三班的投稿"

    def test_title_without_class_and_name(self):
        """测试班级姓名都缺失时的标题"""
        data = make_webhook_data(class_name=None, user_name=None)
        result = parse_tally_push(data)
        assert result["title"] == "投稿-resp_123456"

    def test_parse_without_response_id(self):
        """测试无答卷编号时 tally_response_id 为 None"""
        data = make_webhook_data(response_id=None)
        result = parse_tally_push(data)
        assert result["tally_response_id"] is None

    def test_safe_str_handles_numeric_values(self):
        """测试数字类型的答案能安全转换为字符串"""
        data = make_webhook_data(content=12345)
        result = parse_tally_push(data)
        assert result["content"] == "12345"

    def test_whitespace_content_raises(self):
        """测试纯空白内容视为缺失"""
        data = make_webhook_data(content="   ")
        with pytest.raises(ValueError, match="投稿内容不能为空"):
            parse_tally_push(data)

    def test_non_list_fields_raises(self):
        """测试 data.fields 非列表时内容字段缺失"""
        data = make_webhook_data()
        data["data"]["fields"] = "not-a-list"
        with pytest.raises(ValueError, match="投稿内容不能为空"):
            parse_tally_push(data)


class TestParseTallyRecords:
    """测试批量答卷解析"""

    def test_parse_record_list(self):
        """测试解析答卷列表"""
        records = [
            make_response_record(response_id="1", content="第一篇"),
            make_response_record(response_id="2", content="第二篇"),
        ]
        results = parse_tally_records(records)

        assert len(results) == 2
        assert results[0]["content"] == "第一篇"
        assert results[1]["tally_response_id"] == "2"

    def test_parse_records_dict_with_data_key(self):
        """测试兼容传入接口响应字典（含 data 键）"""
        records = {"data": [make_response_record(response_id="1", content="第一篇")]}
        results = parse_tally_records(records)

        assert len(results) == 1
        assert results[0]["content"] == "第一篇"

    def test_parse_records_skips_invalid(self):
        """测试跳过无效答卷"""
        records = [
            make_response_record(response_id="1", content="有效答卷"),
            {"responseId": "2"},  # 缺内容
            "not-a-dict",
        ]
        results = parse_tally_records(records)

        assert len(results) == 1
        assert results[0]["tally_response_id"] == "1"

    def test_parse_records_non_list(self):
        """测试无法识别的数据结构返回空列表"""
        assert parse_tally_records("not-a-list") == []
        assert parse_tally_records(None) == []


class TestCategoryAndAttachments:
    """测试投稿栏目与附件字段提取（可选角色，未配置时跳过）"""

    # 注入含栏目/附件题目 ID 的字段映射（项目 config.json 未配置这两个角色时也能测试）
    EXTRA_FIELD_IDS = {
        **_FIELD_IDS,
        "category": "question_4",
        "attachment": "question_5",
    }

    @staticmethod
    def _add_extras(test_data):
        """向 Webhook 数据的 fields 数组追加栏目/附件字段"""
        test_data["data"]["fields"].append({
            "key": "question_4", "label": "投稿栏目", "type": "dropdown", "value": "表白墙",
        })
        test_data["data"]["fields"].append({
            "key": "question_5", "label": "附件", "type": "file_upload",
            "value": [{"name": "a.jpg", "url": "https://example.com/a.jpg"}],
        })
        return test_data

    def test_parse_with_category(self, monkeypatch):
        """测试有栏目时：标题【栏目】前缀、category 值、tags 含栏目"""
        import src.hooks.tally_parser as tp
        monkeypatch.setattr(tp, "get_field_ids", lambda: self.EXTRA_FIELD_IDS)
        test_data = self._add_extras(make_webhook_data())

        result = parse_tally_push(test_data)

        assert result["title"] == "【表白墙】高一十三班-小明的投稿"
        assert result["category"] == "表白墙"
        assert "表白墙" in result["tags"]

    def test_parse_without_category(self):
        """测试未配置栏目字段时：无前缀、category None"""
        result = parse_tally_push(make_webhook_data())

        assert result["title"] == "高一十三班-小明的投稿"
        assert result["category"] is None

    def test_parse_attachment_list(self, monkeypatch):
        """测试附件为列表时原样保留"""
        import src.hooks.tally_parser as tp
        monkeypatch.setattr(tp, "get_field_ids", lambda: self.EXTRA_FIELD_IDS)
        test_data = self._add_extras(make_webhook_data())

        result = parse_tally_push(test_data)

        assert result["attachments"] == [{"name": "a.jpg", "url": "https://example.com/a.jpg"}]

    def test_parse_attachment_string(self, monkeypatch):
        """测试附件为字符串时包装为列表"""
        import src.hooks.tally_parser as tp
        monkeypatch.setattr(tp, "get_field_ids", lambda: self.EXTRA_FIELD_IDS)
        test_data = make_webhook_data()
        test_data["data"]["fields"].append({
            "key": "question_5", "label": "附件", "type": "file_upload",
            "value": "https://example.com/a.jpg",
        })

        result = parse_tally_push(test_data)

        assert result["attachments"] == ["https://example.com/a.jpg"]

    def test_parse_without_attachment(self):
        """测试未配置附件字段时：attachments 为空列表"""
        result = parse_tally_push(make_webhook_data())

        assert result["attachments"] == []
