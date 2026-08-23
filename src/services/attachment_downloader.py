"""
附件下载服务

负责将表单平台附件（图片/文件）下载到本地 data/uploads/ 目录，
并在数据库中保存附件元信息，供管理后台 /uploads/ 路由预览。

安全设计：
- SSRF 防护：拒绝内网/环回/链路本地地址（防止投稿 URL 指向服务器内部服务）
- 大小限制：Content-Length 预检 + 流式写入实时检查，超限中断并删除
- 失败不阻断：单个附件下载失败不影响其他附件和投稿入库

配置（attachment 段，支持热更新）：
{
    "attachment": {
        "enabled": false,       // 是否启用附件下载
        "save_dir": "data/uploads",  // 保存目录（相对路径基于项目根）
        "max_size_mb": 20,      // 单个附件大小上限（MB）
        "timeout": 15           // 下载超时（秒）
    }
}
"""

import ipaddress
import logging
import re
import socket
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

from src.config import Config

logger = logging.getLogger(__name__)

# 匹配 http(s) URL；排除中英文逗号、引号、尖括号、括号等边界字符，
# 以便拆分 "url1,url2" 这类多个 URL 连写的情况（Tally 归一化答案的形态）
_URL_RE = re.compile(r"https?://[^\s\"'<>,，。；()]+")

# 文件名中不允许的字符（路径分隔符、引号、控制字符等）
_UNSAFE_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def extract_urls(value: Any) -> List[str]:
    """
    从任意形态的附件值中提取 URL 列表

    支持：纯字符串（含多个 URL）、JSON 字符串、dict（url/fileUrl/src/value 键）、
    list（递归）、Tally 归一化后的 "{'name': ..., 'url': ...}" 字符串形态。
    去重保序。

    Args:
        value: 附件字段的原始值

    Returns:
        URL 列表（仅 http/https）
    """
    urls: List[str] = []
    seen = set()

    def _push(url: str) -> None:
        url = url.strip().strip("'\"").strip()
        if not url or not url.startswith(("http://", "https://")):
            return
        if url not in seen:
            seen.add(url)
            urls.append(url)

    def _collect(v: Any) -> None:
        if v is None:
            return
        if isinstance(v, dict):
            # 常见键：url / fileUrl / src / value
            for key in ("url", "fileUrl", "src", "value"):
                val = v.get(key)
                if isinstance(val, str) and val.startswith(("http://", "https://")):
                    _push(val)
                    return
            # 兜底：dict 字符串化后交给正则（覆盖未知形态的键）
            _collect(str(v))
        elif isinstance(v, list):
            for item in v:
                _collect(item)
        elif isinstance(v, bytes):
            _collect(v.decode("utf-8", "ignore"))
        elif isinstance(v, str):
            for m in _URL_RE.findall(v):
                _push(m)

    _collect(value)
    return urls


def sanitize_filename(name: str) -> str:
    """
    清理文件名：去除路径分隔符和危险字符

    Args:
        name: 原始文件名

    Returns:
        清理后的文件名（不含路径），空名兜底为 "attachment"
    """
    name = _UNSAFE_FILENAME_CHARS.sub("_", name or "").strip()
    name = name.strip(". ")
    if not name:
        name = "attachment"
    # 限制长度，防止超长文件名
    return name[:80]


def _is_private_host(url: str) -> bool:
    """
    判断 URL 主机是否为内网/环回地址（SSRF 防护）

    字面 IP 直接检查；域名则 DNS 解析后逐 IP 检查（解析失败一律拒绝）。

    Args:
        url: 附件 URL

    Returns:
        True 表示私有地址，应拒绝下载
    """
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        if not host or parsed.scheme not in ("http", "https"):
            return True

        def _is_bad(ip: ipaddress._BaseAddress) -> bool:
            return (
                ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_unspecified or ip.is_reserved
            )

        # 字面 IP 直接判断
        try:
            ip = ipaddress.ip_address(host)
            return _is_bad(ip)
        except ValueError:
            pass  # 是域名，继续

        if host.lower() == "localhost":
            return True

        # DNS 解析后逐 IP 检查
        try:
            infos = socket.getaddrinfo(host, parsed.port or 80)
        except socket.gaierror:
            logger.warning(f"附件 URL 域名解析失败，拒绝下载: {host}")
            return True
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except ValueError:
                continue
            if _is_bad(ip):
                return True
        return False
    except Exception:
        logger.warning(f"附件 URL 校验异常，拒绝下载: {url}", exc_info=True)
        return True


def get_save_dir() -> Path:
    """
    获取附件保存目录（每次动态读取配置，支持热更新）

    相对路径基于配置文件所在目录（项目根）解析，目录不存在时自动创建。
    使用 Config() 而非模块级 config 实例：生产环境返回同一单例，
    测试中 Config.reset() 后自动使用新实例。

    Returns:
        保存目录 Path
    """
    cfg = Config().attachment
    save_dir = str(cfg.get("save_dir", "data/uploads") or "data/uploads")
    path = Path(save_dir)
    if not path.is_absolute():
        base = Path(Config().get_config_path()).parent if Config().get_config_path() else Path.cwd()
        path = base / path
    path.mkdir(parents=True, exist_ok=True)
    return path


def _download_one(
    url: str, save_dir: Path, timeout: int, max_bytes: int
) -> Optional[Dict[str, Any]]:
    """
    下载单个附件到本地

    - Content-Length 预检：超过大小限制直接拒绝
    - 流式写入：边下载边检查大小，超限中断并删除已写文件
    - 文件名：{uuid8}-{清理后的原文件名}（唯一、无子目录、与 save_dir 配置解耦）

    Args:
        url: 附件 URL
        save_dir: 保存目录
        timeout: 请求超时（秒）
        max_bytes: 最大字节数

    Returns:
        附件元信息 {"name", "path", "url", "size"}；失败返回 None
    """
    try:
        response = requests.get(url, stream=True, timeout=timeout)
        response.raise_for_status()

        content_length = response.headers.get("Content-Length")
        if content_length and content_length.isdigit() and int(content_length) > max_bytes:
            logger.warning(f"附件超过大小限制，拒绝下载: {url} ({content_length} bytes)")
            return None

        # 文件名从 URL 末尾取，无则兜底
        url_path = urlparse(url).path
        original_name = Path(url_path).name or "attachment"
        filename = f"{uuid.uuid4().hex[:8]}-{sanitize_filename(original_name)}"
        target = save_dir / filename

        try:
            size = 0
            with open(target, "wb") as f:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > max_bytes:
                        logger.warning(f"附件下载超过大小限制，已中断并删除: {url}")
                        raise ValueError("附件超过大小限制")
                    f.write(chunk)
        except Exception:
            target.unlink(missing_ok=True)
            raise

        logger.info(f"附件下载成功: {url} -> {filename} ({size} bytes)")
        return {"name": filename, "path": filename, "url": url, "size": size}
    except requests.RequestException as e:
        logger.warning(f"附件下载失败: {url}: {e}")
        return None
    except Exception as e:
        logger.warning(f"附件下载异常: {url}: {e}")
        return None


def process_attachments(values: Any) -> List[Dict[str, Any]]:
    """
    处理投稿中的附件：提取 URL → SSRF 过滤 → 逐个下载到本地

    未启用附件下载（attachment.enabled=false）或无附件值时返回空列表。
    单个附件失败不阻断其他附件和投稿本身。

    Args:
        values: 解析器输出的 attachments 原始值（字符串/列表/字典等）

    Returns:
        已下载附件的元信息列表
    """
    cfg = Config().attachment
    if not cfg.get("enabled", False):
        return []
    if not values:
        return []

    urls = extract_urls(values)
    if not urls:
        return []

    save_dir = get_save_dir()
    timeout = int(cfg.get("timeout", 15) or 15)
    max_bytes = int(cfg.get("max_size_mb", 20) or 20) * 1024 * 1024

    results = []
    for url in urls:
        if _is_private_host(url):
            logger.warning(f"附件 URL 为内网/环回地址，已拒绝下载: {url}")
            continue
        item = _download_one(url, save_dir, timeout, max_bytes)
        if item:
            results.append(item)

    logger.info(f"附件处理完成: {len(results)}/{len(urls)} 个下载成功")
    return results


def prepare_post(parsed_data: Dict[str, Any]):
    """
    将解析后的投稿数据转为 Post 模型，并下载附件（统一入库入口）

    在所有入库点（Webhook / 定时同步）中替代 Post.from_parsed：
        post = prepare_post(filtered_data)
        session.add(post)

    Args:
        parsed_data: 解析器输出（已通过内容过滤）

    Returns:
        Post 实例（attachments 已填充为下载后的元信息）
    """
    from src.models import Post

    post = Post.from_parsed(parsed_data)
    post.attachments = process_attachments(parsed_data.get("attachments"))
    return post
