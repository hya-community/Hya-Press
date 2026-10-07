"""
附件下载服务测试

测试 src/services/attachment_downloader.py：
- extract_urls: 从各种形态的附件值提取 URL
- sanitize_filename: 文件名清理
- _is_private_host: SSRF 防护
- process_attachments: 下载流程（启用开关/失败跳过/大小限制/超限删除）
- prepare_post: 统一入库入口（替代 Post.from_parsed）

所有下载测试均 mock requests，不发起真实网络请求。
"""

import os
import pytest
from pathlib import Path
from unittest.mock import Mock, patch, PropertyMock

from src.services.attachment_downloader import (
    extract_urls,
    sanitize_filename,
    _is_private_host,
    get_save_dir,
    process_attachments,
    prepare_post,
)
from src.config import Config


def mock_attachment_config(enabled=True, save_dir=None, **overrides) -> dict:
    """
    构建测试用附件配置

    save_dir 默认取 temp_config 的绝对路径（tmpdir/uploads），
    与 mock 块内外 get_save_dir() 的解析结果保持一致。
    """
    cfg = {
        "enabled": enabled,
        "save_dir": save_dir or "data/uploads",
        "max_size_mb": 20,
        "timeout": 15,
    }
    cfg.update(overrides)
    return cfg


class TestExtractUrls:
    """测试 URL 提取"""

    def test_single_url_string(self):
        assert extract_urls("https://example.com/a.jpg") == ["https://example.com/a.jpg"]

    def test_http_url(self):
        assert extract_urls("http://example.com/a.jpg") == ["http://example.com/a.jpg"]

    def test_multiple_urls_in_text(self):
        value = "https://example.com/a.jpg, https://example.com/b.png"
        assert extract_urls(value) == ["https://example.com/a.jpg", "https://example.com/b.png"]

    def test_urls_without_space_after_comma(self):
        # Tally 归一化答案（list of dicts 无 value 键时）的连写形态
        value = "https://example.com/a.jpg,https://example.com/b.png"
        assert extract_urls(value) == ["https://example.com/a.jpg", "https://example.com/b.png"]

    def test_dict_with_url_key(self):
        assert extract_urls({"name": "a.jpg", "url": "https://example.com/a.jpg"}) \
            == ["https://example.com/a.jpg"]

    def test_dict_with_fileUrl_key(self):
        assert extract_urls({"name": "a.jpg", "fileUrl": "https://example.com/a.jpg"}) \
            == ["https://example.com/a.jpg"]

    def test_dict_with_value_key(self):
        assert extract_urls({"value": "https://example.com/a.jpg"}) == ["https://example.com/a.jpg"]

    def test_list_recursive(self):
        value = [
            {"name": "a.jpg", "url": "https://example.com/a.jpg"},
            "https://example.com/b.png",
        ]
        assert extract_urls(value) == ["https://example.com/a.jpg", "https://example.com/b.png"]

    def test_tally_normalized_dict_string(self):
        # Tally 归一化后 dict 无 value/url 键时 str(value) 的形态，正则兜底提取
        value = "{'name': 'a.jpg', 'url': 'https://example.com/a.jpg'}"
        assert extract_urls(value) == ["https://example.com/a.jpg"]

    def test_dedup_preserves_order(self):
        value = ["https://example.com/a.jpg", "https://example.com/a.jpg", "https://example.com/b.png"]
        assert extract_urls(value) == ["https://example.com/a.jpg", "https://example.com/b.png"]

    def test_non_url_returns_empty(self):
        assert extract_urls("我喜欢小红") == []
        assert extract_urls(None) == []
        assert extract_urls("") == []
        assert extract_urls(12345) == []


class TestSanitizeFilename:
    """测试文件名清理"""

    def test_removes_path_separators(self):
        name = sanitize_filename("../../etc/passwd")
        assert "/" not in name
        assert "\\" not in name
        assert not name.startswith("..")

    def test_invalid_chars_replaced(self):
        assert sanitize_filename('a/b:c*d?') == "a_b_c_d_"

    def test_empty_falls_back(self):
        assert sanitize_filename("") == "attachment"
        assert sanitize_filename(None) == "attachment"

    def test_long_name_truncated(self):
        assert len(sanitize_filename("x" * 200)) <= 80

    def test_chinese_name_kept(self):
        assert sanitize_filename("风景照.jpg") == "风景照.jpg"


class TestIsPrivateHost:
    """测试 SSRF 防护"""

    def test_localhost_rejected(self):
        assert _is_private_host("http://localhost:5000/x.jpg") is True

    def test_loopback_ip_rejected(self):
        assert _is_private_host("http://127.0.0.1/x.jpg") is True
        assert _is_private_host("http://[::1]/x.jpg") is True

    def test_private_ipv4_rejected(self):
        assert _is_private_host("http://10.0.0.1/x.jpg") is True
        assert _is_private_host("http://192.168.1.1/x.jpg") is True
        assert _is_private_host("http://172.16.0.1/x.jpg") is True
        assert _is_private_host("http://169.254.169.254/x.jpg") is True

    def test_public_ip_allowed(self):
        assert _is_private_host("http://8.8.8.8/x.jpg") is False

    def test_public_domain_allowed(self):
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 80))]):
            assert _is_private_host("https://example.com/x.jpg") is False

    def test_domain_resolves_private_rejected(self):
        # DNS 解析回环地址（DNS rebinding 场景）
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 80))]):
            assert _is_private_host("https://evil.example.com/x.jpg") is True

    def test_dns_failure_rejected(self):
        import socket
        with patch("socket.getaddrinfo", side_effect=socket.gaierror("NXDOMAIN")):
            assert _is_private_host("https://nonexistent.invalid/x.jpg") is True

    def test_non_http_scheme_rejected(self):
        assert _is_private_host("ftp://example.com/x.jpg") is True


class TestPrivateIpPassthrough:
    """测试内网网段白名单（代理 fake-ip DNS 场景）"""

    @pytest.fixture(autouse=True)
    def _temp_cfg(self, temp_config, reset_config):
        yield

    def test_fakeip_literal_allowed(self):
        """198.18.0.0/15（fake-ip 默认网段）的字面 IP 默认放行"""
        assert _is_private_host("http://198.18.0.156/x.jpg") is False

    def test_fakeip_resolved_domain_allowed(self):
        """公网域名被 fake-ip DNS 解析到 198.18.x.x 时放行（不误杀附件下载）"""
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("198.18.0.156", 443))]):
            assert _is_private_host("https://storage.tally.so/x.jpg") is False

    def test_real_private_ranges_still_rejected(self):
        """白名单外的内网地址依然拒绝"""
        assert _is_private_host("http://192.168.1.1/x.jpg") is True
        assert _is_private_host("http://10.0.0.1/x.jpg") is True
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("192.168.1.1", 80))]):
            assert _is_private_host("https://evil.example.com/x.jpg") is True

    def test_custom_passthrough_config(self):
        """可通过 attachment.private_ip_passthrough 自定义白名单网段"""
        from src.config import Config
        cfg = Config()
        original = cfg._config_data["attachment"].get("private_ip_passthrough")
        cfg._config_data["attachment"]["private_ip_passthrough"] = ["100.64.0.0/10"]
        try:
            # 默认网段不再放行，自定义网段放行
            assert _is_private_host("http://198.18.0.156/x.jpg") is True
            assert _is_private_host("http://100.64.0.1/x.jpg") is False
        finally:
            cfg._config_data["attachment"]["private_ip_passthrough"] = original

    def test_invalid_passthrough_entry_ignored(self):
        """无效的 CIDR 条目忽略并继续使用其余配置"""
        from src.config import Config
        cfg = Config()
        original = cfg._config_data["attachment"].get("private_ip_passthrough")
        cfg._config_data["attachment"]["private_ip_passthrough"] = ["not-a-cidr", "198.18.0.0/15"]
        try:
            assert _is_private_host("http://198.18.0.156/x.jpg") is False
        finally:
            cfg._config_data["attachment"]["private_ip_passthrough"] = original


class TestGetSaveDir:
    """测试保存目录解析（预览 404 回归：必须返回绝对路径）"""

    def test_absolute_save_dir_unchanged(self, temp_config, reset_config):
        from src.services.attachment_downloader import get_save_dir

        p = get_save_dir()
        assert p.is_absolute()

    def test_relative_save_dir_resolved_absolute(self, temp_config, reset_config):
        """相对 save_dir + 相对 config 路径时，应基于进程工作目录解析为绝对路径

        回归：/uploads/ 预览经 Flask send_from_directory 解析，相对目录会以
        应用根目录（src/）为基准，导致文件明明存在却 404。
        """
        from src.config import Config
        from src.services.attachment_downloader import get_save_dir

        cfg = Config()
        original_dir = cfg._config_data["attachment"].get("save_dir")
        original_path = cfg._config_path
        cfg._config_data["attachment"]["save_dir"] = "data/uploads"
        cfg._config_path = Path("config.json")  # 模拟以相对路径找到的配置
        try:
            p = get_save_dir()
            assert p.is_absolute()
            assert p.name == "uploads"
            assert p.parent.name == "data"
        finally:
            cfg._config_data["attachment"]["save_dir"] = original_dir
            cfg._config_path = original_path


class TestProcessAttachments:
    """测试附件处理流程（mock requests，不联网）"""

    @pytest.fixture(autouse=True)
    def _mock_dns_public(self):
        """域名固定解析到公网地址（避免无网络环境下 DNS 失败被 SSRF 防护误拒）"""
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 80))]):
            yield

    def test_disabled_returns_empty(self, temp_config, reset_config):
        """测试未启用附件下载时直接返回空列表"""
        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config(enabled=False)):
            assert process_attachments(["https://example.com/a.jpg"]) == []

    def test_empty_values_returns_empty(self, temp_config, reset_config):
        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config()):
            assert process_attachments([]) == []
            assert process_attachments(None) == []

    def test_no_urls_returns_empty(self, temp_config, reset_config):
        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config()):
            assert process_attachments(["纯文本不是附件"]) == []

    @patch("src.services.attachment_downloader.requests.get")
    def test_download_success(self, mock_get, temp_config, reset_config):
        """测试下载成功返回元信息且文件已写入"""
        resp = Mock()
        resp.raise_for_status = Mock()
        resp.headers = {}
        resp.iter_content.return_value = [b"abc", b"def"]
        mock_get.return_value = resp

        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config(
                              save_dir=os.path.join(temp_config["tmpdir"], "uploads"))):
            result = process_attachments(["https://example.com/a.jpg"])

        assert len(result) == 1
        item = result[0]
        assert item["url"] == "https://example.com/a.jpg"
        assert item["size"] == 6
        assert item["name"].endswith("a.jpg")
        assert item["path"] == item["name"]
        # 文件确实写入了保存目录
        assert (get_save_dir() / item["path"]).exists()
        mock_get.assert_called_once()

    @patch("src.services.attachment_downloader.requests.get")
    def test_download_404_skipped(self, mock_get, temp_config, reset_config):
        """测试 HTTP 404 时跳过（失败不阻断）"""
        import requests
        resp = Mock()
        resp.raise_for_status.side_effect = requests.HTTPError(
            "404 Client Error", response=Mock(status_code=404)
        )
        mock_get.return_value = resp

        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config()):
            result = process_attachments(["https://example.com/missing.jpg"])

        assert result == []

    @patch("src.services.attachment_downloader.requests.get")
    def test_content_length_too_large_rejected(self, mock_get, temp_config, reset_config):
        """测试 Content-Length 预检超过大小限制时直接拒绝"""
        resp = Mock()
        resp.raise_for_status = Mock()
        resp.headers = {"Content-Length": str(21 * 1024 * 1024)}  # 21MB > 20MB
        mock_get.return_value = resp

        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config(
                              save_dir=os.path.join(temp_config["tmpdir"], "uploads"))):
            result = process_attachments(["https://example.com/big.jpg"])

        assert result == []
        # 未写入任何文件
        assert list(get_save_dir().iterdir()) == []

    @patch("src.services.attachment_downloader.requests.get")
    def test_oversize_stream_interrupted_and_deleted(self, mock_get, temp_config, reset_config):
        """测试流式下载超过大小限制时中断并删除已写文件"""
        resp = Mock()
        resp.raise_for_status = Mock()
        resp.headers = {}
        resp.iter_content.return_value = [b"x" * (1024 * 1024) for _ in range(25)]  # 25MB
        mock_get.return_value = resp

        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config(
                              max_size_mb=5,
                              save_dir=os.path.join(temp_config["tmpdir"], "uploads"))):
            result = process_attachments(["https://example.com/stream.jpg"])

        assert result == []
        assert list(get_save_dir().iterdir()) == []

    @patch("src.services.attachment_downloader.requests.get")
    def test_private_host_rejected_no_download(self, mock_get, temp_config, reset_config):
        """测试内网/环回地址被拒绝且不发请求"""
        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config()):
            result = process_attachments(["http://127.0.0.1/secret.jpg"])

        assert result == []
        mock_get.assert_not_called()

    @patch("src.services.attachment_downloader.requests.get")
    def test_one_failure_does_not_block_others(self, mock_get, temp_config, reset_config):
        """测试单个附件失败不阻断其他附件"""
        import requests

        def side_effect(url, **kwargs):
            resp = Mock()
            resp.headers = {}
            resp.iter_content.return_value = [b"ok"]
            if "bad" in url:
                resp.raise_for_status.side_effect = requests.HTTPError(
                    "404 Client Error", response=Mock(status_code=404)
                )
            else:
                resp.raise_for_status = Mock()
            return resp

        mock_get.side_effect = side_effect

        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config(
                              save_dir=os.path.join(temp_config["tmpdir"], "uploads"))):
            result = process_attachments([
                "https://example.com/bad.jpg",
                "https://example.com/good.jpg",
            ])

        assert len(result) == 1
        assert result[0]["url"] == "https://example.com/good.jpg"


class TestPreparePost:
    """测试统一入库入口"""

    @pytest.fixture(autouse=True)
    def _mock_dns_public(self):
        """域名固定解析到公网地址（避免无网络环境下 DNS 失败被 SSRF 防护误拒）"""
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 80))]):
            yield

    @patch("src.services.attachment_downloader.requests.get")
    def test_prepare_post_fills_attachments(self, mock_get, temp_config, reset_config):
        """测试 prepare_post 将下载后的附件元信息填入 Post"""
        resp = Mock()
        resp.raise_for_status = Mock()
        resp.headers = {}
        resp.iter_content.return_value = [b"imgdata"]
        mock_get.return_value = resp

        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config(
                              save_dir=os.path.join(temp_config["tmpdir"], "uploads"))):
            post = prepare_post({
                "title": "投稿标题",
                "content": "投稿内容",
                "tags": [],
                "class_name": "高一(1)班",
                "user_name": "小明",
                "source": "tduck",
                "category": "表白墙",
                "attachments": ["https://example.com/photo.jpg"],
            })

        assert post.category == "表白墙"
        assert len(post.attachments) == 1
        assert post.attachments[0]["url"] == "https://example.com/photo.jpg"
        assert post.attachments[0]["name"].endswith("photo.jpg")
        assert post.title == "投稿标题"

    def test_prepare_post_disabled_no_download(self, temp_config, reset_config):
        """测试未启用附件下载时 attachments 为空列表"""
        with patch.object(Config, "attachment", new_callable=PropertyMock,
                          return_value=mock_attachment_config(enabled=False)):
            post = prepare_post({
                "title": "投稿标题",
                "content": "投稿内容",
                "tags": [],
                "source": "tduck",
                "attachments": ["https://example.com/photo.jpg"],
            })

        assert post.attachments == []
