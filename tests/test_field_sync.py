"""
字段同步服务测试

测试 src/services/field_sync.py 的核心功能：
- suggest_field_mapping: 根据字段 label 关键词自动猜测角色映射
- build_wjx_field_list: 问卷星题目信息转标准字段列表（跳过非答题题目、顺序编号）
"""

import pytest

from src.services.field_sync import build_wjx_field_list, suggest_field_mapping


class TestSuggestFieldMapping:
    """测试按 label 关键词自动猜测角色映射"""

    def test_basic_mapping(self):
        """测试完整映射（班级/姓名/内容）"""
        fields = [
            {"value": "q1", "label": "班级", "type": "3"},
            {"value": "q2", "label": "姓名", "type": "3"},
            {"value": "q3", "label": "投稿内容", "type": "4"},
        ]
        result = suggest_field_mapping(fields)
        assert result == {"class": "q1", "name": "q2", "content": "q3",
                          "category": None, "attachment": None}

    def test_keyword_variants(self):
        """测试关键词变体（班/名字/正文）"""
        fields = [
            {"value": "f1", "label": "你的班", "type": "3"},
            {"value": "f2", "label": "你的名字", "type": "3"},
            {"value": "f3", "label": "正文", "type": "4"},
        ]
        result = suggest_field_mapping(fields)
        assert result == {"class": "f1", "name": "f2", "content": "f3",
                          "category": None, "attachment": None}

    def test_name_prefers_real_name_over_nickname(self):
        """测试真名优先于微信昵称（昵称类字段为后手）"""
        fields = [
            {"value": "f1", "label": "微信昵称", "type": "3"},
            {"value": "f2", "label": "姓名", "type": "3"},
        ]
        assert suggest_field_mapping(fields)["name"] == "f2"

    def test_name_falls_back_to_nickname(self):
        """测试无真名时回退到昵称类字段"""
        fields = [{"value": "f1", "label": "微信昵称", "type": "3"}]
        assert suggest_field_mapping(fields)["name"] == "f1"

    def test_no_match_leaves_none(self):
        """测试无关键词匹配时角色留空"""
        fields = [
            {"value": "f1", "label": "今天心情如何", "type": "3"},
            {"value": "f2", "label": "其他说明", "type": "4"},
        ]
        result = suggest_field_mapping(fields)
        assert result == {"class": None, "name": None, "content": None,
                          "category": None, "attachment": None}

    def test_category_keywords(self):
        """测试栏目关键词匹配（栏目/分类/板块/类别）"""
        fields = [
            {"value": "f1", "label": "投稿栏目", "type": "3"},
            {"value": "f2", "label": "内容分类", "type": "3"},
            {"value": "f3", "label": "版块", "type": "3"},
        ]
        assert suggest_field_mapping(fields)["category"] == "f1"

    def test_attachment_keywords(self):
        """测试附件关键词匹配（附件/图片/照片/文件/上传）"""
        fields = [
            {"value": "f1", "label": "上传图片", "type": "6"},
            {"value": "f2", "label": "附件", "type": "6"},
        ]
        assert suggest_field_mapping(fields)["attachment"] == "f1"

    def test_category_and_attachment_full_mapping(self):
        """测试五个角色完整映射"""
        fields = [
            {"value": "q1", "label": "班级", "type": "3"},
            {"value": "q2", "label": "姓名", "type": "3"},
            {"value": "q3", "label": "投稿内容", "type": "4"},
            {"value": "q4", "label": "投稿栏目", "type": "3"},
            {"value": "q5", "label": "上传附件", "type": "6"},
        ]
        result = suggest_field_mapping(fields)
        assert result == {"class": "q1", "name": "q2", "content": "q3",
                          "category": "q4", "attachment": "q5"}

    def test_first_match_wins(self):
        """测试同角色取首个匹配字段"""
        fields = [
            {"value": "f1", "label": "投稿内容", "type": "4"},
            {"value": "f2", "label": "留言", "type": "4"},
        ]
        assert suggest_field_mapping(fields)["content"] == "f1"

    def test_one_field_one_role(self):
        """测试一个字段只能被一个角色使用"""
        fields = [{"value": "f1", "label": "班级姓名", "type": "3"}]
        result = suggest_field_mapping(fields)
        assert result["class"] == "f1"
        assert result["name"] is None

    def test_ignores_missing_label_or_value(self):
        """测试跳过缺 label 或缺 value 的字段"""
        fields = [
            {"value": "f1", "label": "班级", "type": "3"},
            {"label": "姓名"},          # 无 value
            {"value": "f2"},            # 无 label
            "not-a-dict",
        ]
        result = suggest_field_mapping(fields)
        assert result["class"] == "f1"
        assert result["name"] is None
        assert result["content"] is None


class TestBuildWjxFieldList:
    """测试问卷星题目信息转标准字段列表"""

    def test_skips_non_answer_questions(self):
        """测试跳过 q_type 为 1/2 的题目并按序编号"""
        info = {"questions": [
            {"q_index": 1, "q_type": 1, "q_title": "分页"},
            {"q_index": 2, "q_type": 2, "q_title": "问卷基础信息"},
            {"q_index": 3, "q_type": 3, "q_title": "班级"},
            {"q_index": 4, "q_type": 4, "q_title": "投稿内容"},
        ]}
        fields = build_wjx_field_list(info)
        assert fields == [
            {"value": "q1", "label": "班级", "type": "3"},
            {"value": "q2", "label": "投稿内容", "type": "4"},
        ]

    def test_position_is_sequential(self):
        """测试编号为跳过非答题题后的顺序递增（与答卷键一致）"""
        info = {"questions": [
            {"q_index": 1, "q_type": 2, "q_title": "基础信息"},
            {"q_index": 2, "q_type": 3, "q_title": "A"},
            {"q_index": 3, "q_type": 2, "q_title": "分页"},
            {"q_index": 4, "q_type": 3, "q_title": "B"},
            {"q_index": 5, "q_type": 4, "q_title": "C"},
        ]}
        fields = build_wjx_field_list(info)
        assert [f["value"] for f in fields] == ["q1", "q2", "q3"]

    def test_empty_and_missing(self):
        """测试空数据返回空列表"""
        assert build_wjx_field_list({}) == []
        assert build_wjx_field_list({"questions": None}) == []
        assert build_wjx_field_list({"questions": [None, "x"]}) == []

    def test_fallback_label_when_no_title(self):
        """测试缺标题时使用兜底标签"""
        info = {"questions": [{"q_index": 1, "q_type": 3, "q_title": ""}]}
        fields = build_wjx_field_list(info)
        assert fields[0]["label"] == "题目1"
