"""
问卷星解析钩子测试

测试 wjx_parser.py 的核心功能：
- parse_wjx_push: 单条数据推送解析
- parse_wjx_records: 批量答卷解析
- 字段映射（class/name/content 对应 q1/q2/q3）
- 标题生成规则
"""

import pytest
from src.hooks.wjx_parser import (
    parse_wjx_push,
    parse_wjx_records,
    get_field_ids,
)

# 模块加载时的字段映射快照（等价于旧的 FIELD_* 常量，保持用例零改动）
_FIELD_IDS = get_field_ids()
FIELD_CLASS = _FIELD_IDS["class"]
FIELD_NAME = _FIELD_IDS["name"]
FIELD_CONTENT = _FIELD_IDS["content"]


def make_push_data(
    class_name: str = "高一十三班",
    user_name: str = "小明",
    content: str = "我喜欢小红",
    joinid: str = "101812480275",
    activity: str = "5657754",
    submittime: str = "2026-03-14 00:14:05",
    **kwargs
) -> dict:
    """
    构建测试用数据推送（Webhook）数据

    使用动态字段 ID，避免硬编码问题。
    """
    data = {
        FIELD_CLASS: class_name,
        FIELD_NAME: user_name,
        FIELD_CONTENT: content,
        "activity": activity,
        "name": "校园墙投稿问卷",
        "timetaken": "528",
        "submittime": submittime,
        "joinid": joinid,
        "totalvalue": "15",
        "sign": "",
    }
    data.update(kwargs)
    return data


class TestParseWjxPush:
    """测试单条数据推送解析"""

    def test_parse_full_data(self):
        """测试完整数据解析"""
        result = parse_wjx_push(make_push_data())

        assert result["title"] == "高一十三班-小明的投稿"
        assert result["content"] == "我喜欢小红"
        assert result["class_name"] == "高一十三班"
        assert result["user_name"] == "小明"
        assert result["submit_time"] == "2026-03-14 00:14:05"
        assert result["tags"] == ["高一十三班"]
        assert result["source"] == "wjx"
        assert result["wjx_activity"] == "5657754"
        assert result["wjx_joinid"] == "101812480275"
        assert result["raw_data"]["joinid"] == "101812480275"

    def test_parse_missing_content_raises(self):
        """测试缺少投稿内容时抛异常"""
        data = make_push_data(content="")
        with pytest.raises(ValueError, match="投稿内容不能为空"):
            parse_wjx_push(data)

    def test_parse_missing_content_field_raises(self):
        """测试内容字段 ID 不存在时抛异常"""
        data = make_push_data()
        data.pop(FIELD_CONTENT, None)
        with pytest.raises(ValueError, match="投稿内容不能为空"):
            parse_wjx_push(data)

    def test_title_without_class(self):
        """测试无班级时的标题"""
        data = make_push_data(class_name=None)
        result = parse_wjx_push(data)
        assert result["title"] == "小明的投稿"
        assert result["tags"] == []

    def test_title_without_name(self):
        """测试无姓名时的标题"""
        data = make_push_data(user_name=None)
        result = parse_wjx_push(data)
        assert result["title"] == "高一十三班的投稿"

    def test_title_without_class_and_name(self):
        """测试班级姓名都缺失时的标题"""
        data = make_push_data(class_name=None, user_name=None)
        result = parse_wjx_push(data)
        assert result["title"] == "投稿-101812480275"

    def test_parse_without_joinid(self):
        """测试无答卷编号时 wjx_joinid 为 None"""
        data = make_push_data(joinid=None)
        result = parse_wjx_push(data)
        assert result["wjx_joinid"] is None

    def test_safe_str_handles_numeric_values(self):
        """测试数字类型的答案能安全转换为字符串"""
        data = make_push_data(content=12345)
        result = parse_wjx_push(data)
        assert result["content"] == "12345"

    def test_whitespace_content_raises(self):
        """测试纯空白内容视为缺失"""
        data = make_push_data(content="   ")
        with pytest.raises(ValueError, match="投稿内容不能为空"):
            parse_wjx_push(data)


class TestParseWjxRecords:
    """测试批量答卷解析"""

    def test_parse_record_list(self):
        """测试解析答卷列表"""
        records = [
            make_push_data(joinid="1", content="第一篇"),
            make_push_data(joinid="2", content="第二篇"),
        ]
        results = parse_wjx_records(records)

        assert len(results) == 2
        assert results[0]["content"] == "第一篇"
        assert results[1]["wjx_joinid"] == "2"

    def test_parse_records_dict_with_list_key(self):
        """测试兼容传入接口响应字典（含 records 键）"""
        records = {"data": {"records": [make_push_data(joinid="1", content="第一篇")]}}
        results = parse_wjx_records(records)

        assert len(results) == 1
        assert results[0]["content"] == "第一篇"

    def test_parse_records_skips_invalid(self):
        """测试跳过无效答卷"""
        records = [
            make_push_data(joinid="1", content="有效答卷"),
            {"joinid": "2"},  # 缺内容
            "not-a-dict",
        ]
        results = parse_wjx_records(records)

        assert len(results) == 1
        assert results[0]["wjx_joinid"] == "1"

    def test_parse_records_non_list(self):
        """测试无法识别的数据结构返回空列表"""
        assert parse_wjx_records("not-a-list") == []
        assert parse_wjx_records(None) == []


class TestCategoryAndAttachments:
    """测试投稿栏目与附件字段提取（可选角色，未配置时跳过）"""

    # 注入含栏目/附件题号的字段映射（项目 config.json 未配置这两个角色时也能测试）
    EXTRA_FIELD_IDS = {
        **_FIELD_IDS,
        "category": "q4",
        "attachment": "q5",
    }

    def test_parse_with_category(self, monkeypatch):
        """测试有栏目时：标题【栏目】前缀、category 值、tags 含栏目"""
        import src.hooks.wjx_parser as wp
        monkeypatch.setattr(wp, "get_field_ids", lambda: self.EXTRA_FIELD_IDS)
        test_data = make_push_data(**{"q4": "失物招领"})

        result = parse_wjx_push(test_data)

        assert result["title"] == "【失物招领】高一十三班-小明的投稿"
        assert result["category"] == "失物招领"
        assert "失物招领" in result["tags"]

    def test_parse_without_category(self):
        """测试未配置栏目字段时：无前缀、category None"""
        result = parse_wjx_push(make_push_data())

        assert result["title"] == "高一十三班-小明的投稿"
        assert result["category"] is None

    def test_parse_attachment_string(self, monkeypatch):
        """测试附件为字符串时包装为列表"""
        import src.hooks.wjx_parser as wp
        monkeypatch.setattr(wp, "get_field_ids", lambda: self.EXTRA_FIELD_IDS)
        test_data = make_push_data(**{"q5": "https://example.com/a.jpg"})

        result = parse_wjx_push(test_data)

        assert result["attachments"] == ["https://example.com/a.jpg"]

    def test_parse_attachment_list(self, monkeypatch):
        """测试附件为列表时原样保留"""
        import src.hooks.wjx_parser as wp
        monkeypatch.setattr(wp, "get_field_ids", lambda: self.EXTRA_FIELD_IDS)
        test_data = make_push_data(**{"q5": ["https://example.com/a.jpg", "https://example.com/b.png"]})

        result = parse_wjx_push(test_data)

        assert result["attachments"] == ["https://example.com/a.jpg", "https://example.com/b.png"]

    def test_parse_empty_attachment_value(self, monkeypatch):
        """测试附件值为空字符串时跳过"""
        import src.hooks.wjx_parser as wp
        monkeypatch.setattr(wp, "get_field_ids", lambda: self.EXTRA_FIELD_IDS)
        test_data = make_push_data(**{"q5": ""})

        result = parse_wjx_push(test_data)

        assert result["attachments"] == []

    def test_parse_without_attachment(self):
        """测试未配置附件字段时：attachments 为空列表"""
        result = parse_wjx_push(make_push_data())

        assert result["attachments"] == []
