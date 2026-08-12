"""
问卷星开放平台 API 客户端测试

测试 wjx_client.py 的核心功能：
- 配置读取（支持热更新）
- API 请求（action 参数、Authorization 头）
- 获取问卷内容（action=1000001）
- 获取答卷数据（action=1001002，防御性解析）
- 数据推送 Webhook 验证
"""

import pytest
from unittest.mock import patch, Mock, PropertyMock
from src.services.wjx_client import WjxClient
from src.config import Config


def mock_wjx_config(**overrides) -> dict:
    """构建测试用 wjx 配置"""
    cfg = {
        "base_url": "https://www.wjx.cn/openapi/default.aspx",
        "api_key": "test_api_key",
        "activity": "5657754",
        "timeout": 30,
    }
    cfg.update(overrides)
    return cfg


def mock_response(result=True, data=None, errormsg=""):
    """构建模拟的问卷星 API 响应"""
    resp = Mock()
    resp.status_code = 200
    body = {"result": result}
    if data is not None:
        body["data"] = data
    if errormsg:
        body["errormsg"] = errormsg
    resp.json.return_value = body
    return resp


class TestWjxClientInit:
    """测试客户端配置读取"""

    def test_client_reads_config(self):
        """测试客户端从配置读取（支持热更新）"""
        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            assert client.base_url == "https://www.wjx.cn/openapi/default.aspx"
            assert client.api_key == "test_api_key"
            assert client.activity == "5657754"
            assert client.timeout == 30

    def test_client_defaults(self):
        """测试配置缺失时的默认值"""
        with patch.object(Config, 'wjx', new_callable=PropertyMock, return_value={}):
            client = WjxClient()
            assert client.base_url == "https://www.wjx.cn/openapi/default.aspx"
            assert client.api_key == ""
            assert client.activity == ""
            assert client.timeout == 30


class TestMakeRequest:
    """测试内部请求方法"""

    @patch("requests.post")
    def test_request_success(self, mock_post, temp_config, reset_config):
        """测试成功请求返回 data 字段"""
        mock_post.return_value = mock_response(data={"activity": "5657754"})

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            data = client._make_request("1000001", {"activity": "5657754"})

        assert data == {"activity": "5657754"}

        # 验证请求参数（官方 SDK 约定：action 在 URL 和 body 中都有）
        call_args = mock_post.call_args
        assert "action=1000001" in call_args[1]["url"]
        assert call_args[1]["json"] == {"activity": "5657754", "action": "1000001"}
        assert call_args[1]["headers"]["Authorization"] == "Bearer test_api_key"

    @patch("requests.post")
    def test_request_api_error(self, mock_post, temp_config, reset_config):
        """测试接口返回 result=false"""
        mock_post.return_value = mock_response(result=False, errormsg="权限不足")

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            with pytest.raises(ValueError, match="权限不足"):
                client._make_request("1000001")

    @patch("requests.post")
    def test_request_missing_data_field(self, mock_post, temp_config, reset_config):
        """测试响应缺少 data 字段"""
        mock_post.return_value = mock_response(result=True)

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            with pytest.raises(ValueError, match="缺少 data"):
                client._make_request("1000001")

    @patch("requests.post")
    def test_request_network_error(self, mock_post, temp_config, reset_config):
        """测试网络请求失败"""
        import requests
        mock_post.side_effect = requests.RequestException("网络错误")

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            with pytest.raises(requests.RequestException):
                client._make_request("1000001")


class TestGetFormInfo:
    """测试获取问卷内容"""

    @patch("requests.post")
    def test_get_form_info_success(self, mock_post, temp_config, reset_config):
        """测试成功获取问卷内容（必填参数为 vid，非 activity）"""
        mock_post.return_value = mock_response(data={"name": "校园墙投稿问卷"})

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            info = client.get_form_info()

        assert info == {"name": "校园墙投稿问卷"}

        # 验证请求参数：必填业务参数是 vid
        call_args = mock_post.call_args
        body = call_args[1]["json"]
        assert body["action"] == "1000001"
        assert body["vid"] == "5657754"
        assert "activity" not in body

    @patch("requests.post")
    def test_get_form_info_without_activity(self, mock_post, temp_config, reset_config):
        """测试未配置问卷 ID"""
        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config(activity="")):
            client = WjxClient()
            with pytest.raises(ValueError, match="未配置问卷 ID"):
                client.get_form_info()


class TestGetResponses:
    """测试获取答卷数据"""

    @patch("requests.post")
    def test_get_responses_data_is_list(self, mock_post, temp_config, reset_config):
        """测试 data 直接为列表"""
        records = [
            {"joinid": "1", "q1": "班级", "q2": "小明", "q3": "内容"},
            {"joinid": "2", "q1": "班级", "q2": "小红", "q3": "内容2"},
        ]
        mock_post.return_value = mock_response(data=records)

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            result = client.get_responses()

        assert len(result) == 2
        assert result[0]["joinid"] == "1"

    @patch("requests.post")
    def test_get_responses_data_dict_with_list(self, mock_post, temp_config, reset_config):
        """测试 data 为字典且含记录列表"""
        mock_post.return_value = mock_response(data={
            "records": [{"joinid": "1", "q1": "班级"}]
        })

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            result = client.get_responses()

        assert len(result) == 1
        assert result[0]["joinid"] == "1"

    @patch("requests.post")
    def test_get_responses_single_record(self, mock_post, temp_config, reset_config):
        """测试 data 本身是单条答卷"""
        mock_post.return_value = mock_response(data={"joinid": "1", "q1": "班级"})

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            result = client.get_responses()

        assert len(result) == 1

    @patch("requests.post")
    def test_get_responses_unrecognized_structure(self, mock_post, temp_config, reset_config):
        """测试无法识别的结构返回空列表"""
        mock_post.return_value = mock_response(data={"msg": "没有更多数据"})

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            result = client.get_responses()

        assert result == []

    @patch("requests.post")
    def test_get_responses_sends_vid_param(self, mock_post, temp_config, reset_config):
        """测试答卷接口使用 vid 参数（修复"参数不足"报错的关键）"""
        mock_post.return_value = mock_response(data=[{"joinid": "1", "q1": "班级"}])

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            client.get_responses()

        body = mock_post.call_args[1]["json"]
        assert body["action"] == "1001002"
        assert body["vid"] == "5657754"
        assert "activity" not in body


class TestSubmitdataDecode:
    """测试 submitdata 编码答案解码（现代 1001002 接口格式）"""

    def _survey(self):
        """模拟 1000001 返回的问卷（问卷基础信息元数据 q_index=1，真实题目从 2 起）"""
        return mock_response(data={
            "name": "校园墙投稿问卷",
            "questions": [
                {"q_index": 1, "q_type": 2, "q_title": "问卷基础信息"},
                {"q_index": 2, "q_type": 3, "q_title": "班级"},
                {"q_index": 3, "q_type": 3, "q_title": "姓名"},
                {"q_index": 4, "q_type": 5, "q_title": "投稿内容"},
            ],
        })

    @patch("requests.post")
    def test_decode_submitdata_to_flat_keys(self, mock_post, temp_config, reset_config):
        """测试 submitdata 解码为 q1/q2/q3，且 jid 归一化为 joinid"""
        responses = mock_response(data=[{
            "jid": "101812480275",
            "submittime": "2026-03-14 00:14:05",
            "submitdata": "2$高一十三班}3$小明}4$我喜欢小红",
        }])
        mock_post.side_effect = [responses, self._survey()]

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            result = client.get_responses()

        assert len(result) == 1
        record = result[0]
        # 现代接口用 jid，归一化后 joinid 可用于去重
        assert record["joinid"] == "101812480275"
        assert record["q1"] == "高一十三班"   # q_index=2 → 第 1 个答题题目
        assert record["q2"] == "小明"          # q_index=3 → 第 2 个答题题目
        assert record["q3"] == "我喜欢小红"     # q_index=4 → 第 3 个答题题目

    @patch("requests.post")
    def test_flat_records_pass_through(self, mock_post, temp_config, reset_config):
        """测试旧格式（无 submitdata）答卷原样返回，不额外请求问卷信息"""
        mock_post.return_value = mock_response(data=[{"joinid": "1", "q1": "班级"}])

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            result = client.get_responses()

        assert result == [{"joinid": "1", "q1": "班级"}]
        assert mock_post.call_count == 1  # 只请求了 1001002，没有请求 1000001

    @patch("requests.post")
    def test_jid_normalized_even_without_submitdata(self, mock_post, temp_config, reset_config):
        """测试无 submitdata 时 jid 也归一化为 joinid"""
        mock_post.return_value = mock_response(data=[{"jid": "99", "q1": "班级"}])

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            result = client.get_responses()

        assert result[0]["joinid"] == "99"

    @patch("requests.post")
    def test_survey_fetch_failure_keeps_raw_submitdata(self, mock_post, temp_config, reset_config):
        """测试问卷信息获取失败时保留原始 submitdata，不崩溃"""
        responses = mock_response(data=[{"jid": "1", "submitdata": "2$答案"}])
        mock_post.side_effect = [responses, mock_response(result=False, errormsg="权限不足")]

        with patch.object(Config, 'wjx', new_callable=PropertyMock,
                          return_value=mock_wjx_config()):
            client = WjxClient()
            result = client.get_responses()

        assert result[0]["joinid"] == "1"
        assert result[0]["submitdata"] == "2$答案"


class TestValidatePushPayload:
    """测试数据推送 Webhook 验证"""

    def test_valid_payload(self, temp_config, reset_config):
        """测试有效的数据推送"""
        payload = {
            "activity": "5657754",
            "joinid": "101812480275",
            "submittime": "2026-03-14 00:14:05",
            "q1": "高一十三班",
            "q2": "小明",
            "q3": "我喜欢小红",
        }
        client = WjxClient()
        assert client.validate_push_payload(payload) is True

    def test_valid_payload_without_joinid(self, temp_config, reset_config):
        """测试无答卷编号但含题目的推送"""
        payload = {"activity": "5657754", "q1": "班级"}
        client = WjxClient()
        assert client.validate_push_payload(payload) is True

    def test_invalid_payload_missing_activity(self, temp_config, reset_config):
        """测试缺少问卷 ID"""
        payload = {"joinid": "1", "q1": "班级"}
        client = WjxClient()
        assert client.validate_push_payload(payload) is False

    def test_invalid_payload_missing_answers(self, temp_config, reset_config):
        """测试缺少题目答案"""
        payload = {"activity": "5657754", "joinid": "1"}
        client = WjxClient()
        assert client.validate_push_payload(payload) is False

    def test_invalid_payload_not_dict(self, temp_config, reset_config):
        """测试非字典类型"""
        client = WjxClient()
        assert client.validate_push_payload("not-a-dict") is False
        assert client.validate_push_payload(None) is False
        assert client.validate_push_payload([]) is False
