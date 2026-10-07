"""
Tally API 客户端测试

测试 tally_client.py 的核心功能：
- 配置读取（支持热更新）
- API 请求（Bearer 认证头）
- 获取表单字段定义（GET /forms/{formId}/questions）
- 获取答卷数据（GET /forms/{formId}/submissions，分页拉取）
- 答卷结构转换（新版 submissions 结构 -> 旧 records 结构，兼容解析器）
- Webhook 数据验证
"""

import pytest
from unittest.mock import patch, Mock, PropertyMock
from src.services.tally_client import TallyClient
from src.config import Config


def mock_tally_config(**overrides) -> dict:
    """构建测试用 tally 配置"""
    cfg = {
        "base_url": "https://api.tally.so",
        "api_key": "test_api_key",
        "form_id": "mXy3Z1",
        "timeout": 30,
    }
    cfg.update(overrides)
    return cfg


def mock_response(data=None):
    """构建模拟的 Tally API 响应"""
    resp = Mock()
    resp.status_code = 200
    resp.json.return_value = data
    return resp


class TestTallyClientInit:
    """测试客户端配置读取"""

    def test_client_reads_config(self):
        """测试客户端从配置读取（支持热更新）"""
        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            assert client.base_url == "https://api.tally.so"
            assert client.api_key == "test_api_key"
            assert client.form_id == "mXy3Z1"
            assert client.timeout == 30

    def test_client_defaults(self):
        """测试配置缺失时的默认值"""
        with patch.object(Config, 'tally', new_callable=PropertyMock, return_value={}):
            client = TallyClient()
            assert client.base_url == "https://api.tally.so"
            assert client.api_key == ""
            assert client.form_id == ""
            assert client.timeout == 30


class TestMakeRequest:
    """测试内部请求方法"""

    @patch("requests.get")
    def test_request_success(self, mock_get, temp_config, reset_config):
        """测试成功请求返回 JSON 数据"""
        mock_get.return_value = mock_response({"id": "mXy3Z1"})

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            data = client._make_request("/forms/mXy3Z1")

        assert data == {"id": "mXy3Z1"}
        # 验证 Bearer 认证头
        _, kwargs = mock_get.call_args
        assert kwargs["headers"]["Authorization"] == "Bearer test_api_key"

    @patch("requests.get")
    def test_request_missing_api_key(self, mock_get, temp_config, reset_config):
        """测试缺少 api_key 时抛异常"""
        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config(api_key="")):
            client = TallyClient()
            with pytest.raises(ValueError, match="未配置 Tally API Key"):
                client._make_request("/forms/mXy3Z1")

        mock_get.assert_not_called()


class TestGetFormFields:
    """测试获取表单字段定义"""

    @patch("requests.get")
    def test_get_form_fields_success(self, mock_get, temp_config, reset_config):
        """测试成功获取字段定义"""
        mock_get.return_value = mock_response({
            "questions": [
                {"id": "EKOE2N", "type": "INPUT_TEXT", "title": "班级"},
                {"id": "JxP9Mq", "type": "INPUT_TEXT", "title": "姓名"},
                {"id": "Zq3KwL", "type": "TEXTAREA", "title": "投稿内容"},
            ],
            "hasResponses": True,
        })

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            fields = client.get_form_fields()

        assert len(fields) == 3
        assert fields[0] == {"value": "EKOE2N", "label": "班级", "type": "INPUT_TEXT"}
        assert fields[2]["value"] == "Zq3KwL"
        # 验证请求路径：题目接口 + 完整表单定义（补充选项用）
        assert mock_get.call_count == 2
        urls = [c.args[0] if c.args else c.kwargs.get("url", "")
                for c in mock_get.call_args_list]
        assert any("/forms/mXy3Z1/questions" in u for u in urls)
        assert any("/forms/mXy3Z1" in u and "/questions" not in u for u in urls)

    @patch("requests.get")
    def test_get_form_fields_skips_invalid(self, mock_get, temp_config, reset_config):
        """测试跳过无 id 或非字典题目"""
        mock_get.return_value = mock_response({
            "questions": [
                {"id": "EKOE2N", "type": "INPUT_TEXT", "title": "班级"},
                {"type": "INPUT_TEXT", "title": "无id题目"},
                "not-a-dict",
            ],
        })

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            fields = client.get_form_fields()

        assert len(fields) == 1
        assert fields[0]["value"] == "EKOE2N"

    @patch("requests.get")
    def test_get_form_fields_missing_form_id(self, mock_get, temp_config, reset_config):
        """测试缺少 form_id 时抛异常"""
        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config(form_id="")):
            client = TallyClient()
            with pytest.raises(ValueError, match="未配置表单 ID"):
                client.get_form_fields()

        mock_get.assert_not_called()


class TestGetResponses:
    """测试获取答卷数据（新版 /submissions 接口，分页）"""

    def make_submissions_page(self, ids, has_more=False, questions=None):
        """构建新版 submissions 接口响应"""
        questions = questions or [
            {"id": "EKOE2N", "type": "INPUT_TEXT", "title": "班级"},
            {"id": "JxP9Mq", "type": "INPUT_TEXT", "title": "姓名"},
            {"id": "Zq3KwL", "type": "TEXTAREA", "title": "投稿内容"},
        ]
        return mock_response({
            "page": 1,
            "limit": 100,
            "hasMore": has_more,
            "totalNumberOfSubmissionsPerFilter": {"all": len(ids)},
            "questions": questions,
            "submissions": [
                {
                    "id": sid,
                    "formId": "mXy3Z1",
                    "isCompleted": True,
                    "submittedAt": "2023-01-01T12:00:00.000Z",
                    "responses": [
                        {"id": "r1", "questionId": "EKOE2N", "answer": "高一十三班"},
                        {"id": "r2", "questionId": "JxP9Mq", "answer": "小明"},
                        {"id": "r3", "questionId": "Zq3KwL", "answer": "我喜欢小红"},
                    ],
                }
                for sid in ids
            ],
        })

    @patch("requests.get")
    def test_get_responses_single_page(self, mock_get, temp_config, reset_config):
        """测试单页答卷拉取"""
        mock_get.return_value = self.make_submissions_page(["resp_1", "resp_2"])

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            result = client.get_responses()

        assert len(result) == 2
        assert result[0]["responseId"] == "resp_1"
        assert result[0]["createdAt"] == "2023-01-01T12:00:00.000Z"
        # 题目标签/类型来自响应中的 questions 元信息
        assert result[0]["fields"][0] == {
            "key": "EKOE2N", "label": "班级", "type": "INPUT_TEXT", "value": "高一十三班"
        }
        mock_get.assert_called_once()

    @patch("requests.get")
    def test_get_responses_multiple_pages(self, mock_get, temp_config, reset_config):
        """测试多页答卷拉取（自动翻页，hasMore 标志）"""
        page1 = self.make_submissions_page([f"resp_{i}" for i in range(100)], has_more=True)
        page2 = self.make_submissions_page(["resp_100"], has_more=False)

        def side_effect(*args, **kwargs):
            url = kwargs.get("url", "")
            if "page=1" in url:
                return page1
            return page2

        mock_get.side_effect = side_effect

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            result = client.get_responses()

        assert len(result) == 101
        assert mock_get.call_count == 2
        # 验证新版分页参数 limit
        assert "limit=100" in mock_get.call_args[1]["url"]
        assert "/forms/mXy3Z1/submissions" in mock_get.call_args[1]["url"]

    @patch("requests.get")
    def test_get_responses_empty(self, mock_get, temp_config, reset_config):
        """测试无答卷时返回空列表"""
        mock_get.return_value = mock_response({
            "page": 1, "limit": 100, "hasMore": False,
            "totalNumberOfSubmissionsPerFilter": {"all": 0},
            "questions": [], "submissions": [],
        })

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            result = client.get_responses()

        assert result == []
        mock_get.assert_called_once()

    @patch("requests.get")
    def test_get_responses_missing_form_id(self, mock_get, temp_config, reset_config):
        """测试缺少 form_id 时抛异常"""
        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config(form_id="")):
            client = TallyClient()
            with pytest.raises(ValueError, match="未配置表单 ID"):
                client.get_responses()

        mock_get.assert_not_called()

    @patch("requests.get")
    def test_get_responses_normalizes_answers(self, mock_get, temp_config, reset_config):
        """测试答案归一化（选择题字典/多选题列表）"""
        mock_get.return_value = mock_response({
            "page": 1, "limit": 100, "hasMore": False,
            "totalNumberOfSubmissionsPerFilter": {"all": 1},
            "questions": [{"id": "q1", "type": "CHECKBOX", "title": "兴趣"}],
            "submissions": [
                {
                    "id": "resp_1",
                    "submittedAt": "2023-01-01T12:00:00.000Z",
                    "responses": [
                        # 单选：字典带 value
                        {"questionId": "q1", "answer": {"value": "运动"}},
                        # 多选：列表
                        {"questionId": "q1", "answer": [{"value": "阅读"}, {"value": "音乐"}]},
                        # 未答题
                        {"questionId": "q1", "answer": None},
                    ],
                }
            ],
        })

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            result = client.get_responses()

        values = [f["value"] for f in result[0]["fields"]]
        assert values == ["运动", "阅读, 音乐", None]

    @patch("requests.get")
    def test_get_responses_file_upload_keeps_url(self, mock_get, temp_config, reset_config):
        """测试文件上传题答案（无 value 键的字典）保留 URL（附件下载依赖）"""
        mock_get.return_value = mock_response({
            "page": 1, "limit": 100, "hasMore": False,
            "totalNumberOfSubmissionsPerFilter": {"all": 1},
            "questions": [{"id": "q1", "type": "FILE_UPLOAD", "title": "附件"}],
            "submissions": [
                {
                    "id": "resp_1",
                    "submittedAt": "2023-01-01T12:00:00.000Z",
                    "responses": [
                        {"questionId": "q1", "answer": {"name": "a.jpg", "url": "https://example.com/a.jpg"}},
                    ],
                }
            ],
        })

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            result = client.get_responses()

        assert result[0]["fields"][0]["value"] == "https://example.com/a.jpg"

    @patch("requests.get")
    def test_get_responses_multi_file_upload_keeps_urls(self, mock_get, temp_config, reset_config):
        """测试多文件上传答案（无 value 键的字典列表）保留 URL 且不崩溃

        回归：列表分支曾把条目字典覆盖为 None 后再调 .get，
        导致同步文件上传答案时报 'NoneType' object has no attribute 'get'。
        """
        mock_get.return_value = mock_response({
            "page": 1, "limit": 100, "hasMore": False,
            "totalNumberOfSubmissionsPerFilter": {"all": 1},
            "questions": [{"id": "q1", "type": "FILE_UPLOAD", "title": "附件"}],
            "submissions": [
                {
                    "id": "resp_1",
                    "submittedAt": "2023-01-01T12:00:00.000Z",
                    "responses": [
                        {"questionId": "q1", "answer": [
                            {"name": "a.jpg", "url": "https://example.com/a.jpg"},
                            {"name": "b.jpg", "url": "https://example.com/b.jpg"},
                        ]},
                    ],
                }
            ],
        })

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            result = client.get_responses()

        assert result[0]["fields"][0]["value"] == \
            "https://example.com/a.jpg, https://example.com/b.jpg"

    @patch("requests.get")
    def test_request_401_raises_friendly_error(self, mock_get, temp_config, reset_config):
        """测试 401 时抛出可读的中文错误信息（新版 API 旧路径返回 401）"""
        import requests as _requests

        resp = Mock()
        resp.status_code = 401
        resp.raise_for_status.side_effect = _requests.HTTPError(
            "401 Client Error: Unauthorized", response=resp
        )
        mock_get.return_value = resp

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            with pytest.raises(ValueError, match="认证失败"):
                client.get_responses()


class TestGetFormFieldOptions:
    """测试从完整表单定义提取字段选项（/questions 不返回选项）"""

    @patch("requests.get")
    def test_get_form_fields_merges_options_from_form_definition(
        self, mock_get, temp_config, reset_config
    ):
        """测试字段定义附带选项：按题目 fields[].uuid 关联完整表单的 options"""
        questions_resp = mock_response({
            "questions": [
                {"id": "EKOE2N", "type": "INPUT_TEXT", "title": "班级",
                 "fields": [{"uuid": "uuid-class"}]},
                {"id": "rda88R", "type": "MULTIPLE_CHOICE", "title": "投稿栏目",
                 "fields": [{"uuid": "uuid-category"}]},
            ],
        })
        form_resp = mock_response({
            "form": {
                "fields": [
                    {"uuid": "uuid-class", "type": "INPUT_TEXT", "label": "班级"},
                    {"uuid": "uuid-category", "type": "MULTIPLE_CHOICE",
                     "options": [
                         {"id": "o1", "text": "雅园·杂谈"},
                         {"id": "o2", "text": "雅园·修业"},
                         {"id": "o3", "text": "雅文·拾光"},
                         {"id": "o4", "text": "雅文·致知"},
                     ]},
                ],
            },
        })
        mock_get.side_effect = [questions_resp, form_resp]

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            fields = client.get_form_fields()

        by_id = {f["value"]: f for f in fields}
        assert "options" not in by_id["EKOE2N"]
        assert by_id["rda88R"]["options"] == [
            "雅园·杂谈", "雅园·修业", "雅文·拾光", "雅文·致知"
        ]

    @patch("requests.get")
    def test_get_form_field_options_returns_map(self, mock_get, temp_config, reset_config):
        """测试 get_form_field_options 返回 uuid → 选项列表映射"""
        mock_get.return_value = mock_response({
            "form": {
                "fields": [
                    {"uuid": "uuid-a", "type": "MULTIPLE_CHOICE",
                     "options": [{"id": "1", "text": "选项一"}, {"id": "2", "text": "选项二"}]},
                    {"uuid": "uuid-b", "type": "INPUT_TEXT"},
                ],
            },
        })

        with patch.object(Config, 'tally', new_callable=PropertyMock,
                          return_value=mock_tally_config()):
            client = TallyClient()
            result = client.get_form_field_options()

        assert result == {"uuid-a": ["选项一", "选项二"]}


class TestValidateWebhookPayload:
    """测试 Webhook 数据验证"""

    def test_valid_payload(self):
        """测试有效 Webhook 数据"""
        client = TallyClient()
        payload = {
            "eventId": "evt_xxx",
            "createdAt": "2023-01-01T12:00:00.000Z",
            "data": {
                "responseId": "resp_xxx",
                "fields": [
                    {"key": "question_1", "label": "班级", "type": "input", "value": "高一十三班"},
                ],
            },
        }
        assert client.validate_webhook_payload(payload) is True

    def test_invalid_payload_not_dict(self):
        """测试非字典数据"""
        client = TallyClient()
        assert client.validate_webhook_payload([]) is False
        assert client.validate_webhook_payload("not-a-dict") is False

    def test_invalid_payload_missing_data(self):
        """测试缺少 data 字段"""
        client = TallyClient()
        assert client.validate_webhook_payload({"eventId": "evt_xxx"}) is False

    def test_invalid_payload_empty_fields(self):
        """测试 fields 为空"""
        client = TallyClient()
        payload = {"data": {"responseId": "resp_xxx", "fields": []}}
        assert client.validate_webhook_payload(payload) is False

    def test_invalid_payload_fields_not_list(self):
        """测试 fields 不是列表"""
        client = TallyClient()
        payload = {"data": {"responseId": "resp_xxx", "fields": "not-a-list"}}
        assert client.validate_webhook_payload(payload) is False

    def test_invalid_payload_no_answer_fields(self):
        """测试 fields 中无有效 key/value 答案"""
        client = TallyClient()
        payload = {
            "data": {
                "responseId": "resp_xxx",
                "fields": [{"label": "说明", "type": "info", "value": None}],
            },
        }
        assert client.validate_webhook_payload(payload) is False
