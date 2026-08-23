"""
数据模型定义

定义投稿数据的存储结构。
"""

from datetime import datetime
from sqlalchemy import Column, Integer, String, Text, DateTime, JSON
from src.database import Base


class Post(Base):
    """
    投稿数据模型

    存储从表单平台（tduck / 问卷星）接收并审核通过的投稿。

    状态流转：
    - pending: 待同步到 Halo
    - synced: 已同步到 Halo
    - rejected: 已拒绝（不再同步）

    其它字段说明：
    - source: 来源平台（tduck/wjx）
    - title: 投稿标题（由班级+姓名自动生成）
    - content: 投稿内容（用户输入的原始内容）
    - tags: 标签列表（如班级名称、投稿栏目）
    - category: 投稿栏目（如 表白墙/失物招领）
    - attachments: 附件元信息列表 [{name, path, url, size}]（path 为本地文件名，经 /uploads/ 路由访问）
    - class_name: 班级（原始值）
    - user_name: 真实姓名（原始值）
    - wx_nickname: 微信昵称（原始值）
    - wx_openid: 微信 openid（原始值，带索引）
    - wx_avatar: 微信头像 URL（原始值）
    - submit_address: 提交地点
    - submit_time: 表单提交时间
    - status: 状态（pending/synced/rejected）
    - tduck_id: tduck 记录 ID
    - tduck_serial: tduck 投稿序号
    - wjx_activity: 问卷星问卷 ID
    - wjx_joinid: 问卷星答卷编号（去重键）
    - halo_post_id: Halo 文章 ID（同步后）
    - halo_post_url: Halo 文章链接（同步后）
    - created_at: 创建时间
    - synced_at: 同步到 Halo 的时间

    动态计算属性：
    - author: 作者名称（优先级：微信昵称 > 真实姓名 > "匿名"）

    方法：
    - from_parsed(): 从解析器标准输出构造 Post
    - to_dict(): 转换为字典，用于 API 返回
    - to_markdown(): 转换为 Markdown 格式，用于同步到 Halo
    """
    __tablename__ = "posts"

    id = Column(Integer, primary_key=True, autoincrement=True)

    title = Column(String(255), nullable=False, comment="投稿标题")
    content = Column(Text, nullable=False, comment="投稿内容（用户输入的原始内容）")
    tags = Column(JSON, default=list, comment="标签列表")
    category = Column(String(50), comment="投稿栏目（如 表白墙/失物招领）")
    attachments = Column(JSON, default=list, comment="附件列表 [{name, path, url, size}]")

    class_name = Column(String(50), comment="班级")
    user_name = Column(String(50), comment="姓名（真实姓名）")
    wx_nickname = Column(String(100), comment="微信昵称")
    wx_openid = Column(String(100), index=True, comment="微信 openid")
    wx_avatar = Column(String(255), comment="微信头像 URL")
    submit_address = Column(String(100), comment="提交地点")
    submit_time = Column(String(50), comment="表单提交时间")

    source = Column(
        String(20),
        default="tduck",
        index=True,
        comment="来源平台: tduck/wjx/tally"
    )

    status = Column(
        String(20),
        default="pending",
        index=True,
        comment="状态: pending/synced/rejected"
    )

    tduck_id = Column(Integer, comment="tduck 记录 ID")
    tduck_serial = Column(Integer, comment="tduck 投稿序号")

    wjx_activity = Column(String(50), comment="问卷星问卷 ID")
    wjx_joinid = Column(String(50), index=True, comment="问卷星答卷编号（去重键）")

    tally_form_id = Column(String(50), comment="Tally 表单 ID")
    tally_response_id = Column(String(100), index=True, comment="Tally 答卷编号（去重键）")

    halo_post_id = Column(String(50), comment="Halo 文章 ID（同步后）")
    halo_post_url = Column(String(255), comment="Halo 文章链接（同步后）")

    raw_data = Column(JSON, comment="tduck 原始数据（JSON 格式，用于数据还原）")

    created_at = Column(DateTime, default=datetime.now, comment="创建时间")
    synced_at = Column(DateTime, comment="同步到 Halo 的时间")

    @classmethod
    def from_parsed(cls, parsed_data: dict) -> "Post":
        """
        从解析器的标准输出构造 Post

        解析器标准输出结构（见 hooks/questionnaire_parser.py 和 hooks/wjx_parser.py）：
        {
            "title": ...,
            "content": ...,
            "class_name": ...,
            "user_name": ...,
            "wx_nickname": ...,
            "wx_openid": ...,
            "wx_avatar": ...,
            "submit_address": ...,
            "submit_time": ...,
            "tags": [...],
            "category": ...,
            "attachments": [...],
            "source": "tduck" | "wjx" | "tally",
            "tduck_id": ...,
            "tduck_serial": ...,
            "wjx_activity": ...,
            "wjx_joinid": ...,
            "tally_form_id": ...,
            "tally_response_id": ...,
            "raw_data": ...
        }

        Args:
            parsed_data: 解析器输出（通常已经过滤内容）

        Returns:
            未入库的 Post 实例（状态为 pending）
        """
        return cls(
            title=parsed_data["title"],
            content=parsed_data["content"],
            class_name=parsed_data.get("class_name"),
            user_name=parsed_data.get("user_name"),
            wx_nickname=parsed_data.get("wx_nickname"),
            wx_openid=parsed_data.get("wx_openid"),
            wx_avatar=parsed_data.get("wx_avatar"),
            submit_address=parsed_data.get("submit_address"),
            submit_time=parsed_data.get("submit_time"),
            tags=parsed_data.get("tags", []),
            category=parsed_data.get("category"),
            attachments=parsed_data.get("attachments", []),
            source=parsed_data.get("source", "tduck"),
            status="pending",
            tduck_id=parsed_data.get("tduck_id"),
            tduck_serial=parsed_data.get("tduck_serial"),
            wjx_activity=parsed_data.get("wjx_activity"),
            wjx_joinid=parsed_data.get("wjx_joinid"),
            tally_form_id=parsed_data.get("tally_form_id"),
            tally_response_id=parsed_data.get("tally_response_id"),
            raw_data=parsed_data.get("raw_data"),
        )

    @property
    def author(self) -> str:
        """
        动态计算作者名称

        优先级：微信昵称 > 真实姓名 > "匿名"
        """
        if self.wx_nickname:
            return self.wx_nickname
        if self.user_name:
            return self.user_name
        return "匿名"

    def __repr__(self):
        return f"<Post(id={self.id}, title='{self.title}', status='{self.status}')>"

    def to_dict(self):
        """
        转换为字典

        用于 API 返回 JSON 数据。
        """
        return {
            "id": self.id,
            "title": self.title,
            "content": self.content,
            "author": self.author,
            "tags": self.tags or [],
            "category": self.category,
            "attachments": self.attachments or [],
            "class_name": self.class_name,
            "user_name": self.user_name,
            "wx_nickname": self.wx_nickname,
            "wx_openid": self.wx_openid,
            "wx_avatar": self.wx_avatar,
            "submit_address": self.submit_address,
            "submit_time": self.submit_time,
            "source": self.source,
            "status": self.status,
            "tduck_id": self.tduck_id,
            "tduck_serial": self.tduck_serial,
            "wjx_activity": self.wjx_activity,
            "wjx_joinid": self.wjx_joinid,
            "tally_form_id": self.tally_form_id,
            "tally_response_id": self.tally_response_id,
            "halo_post_id": self.halo_post_id,
            "halo_post_url": self.halo_post_url,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "synced_at": self.synced_at.isoformat() if self.synced_at else None,
        }

    def to_markdown(self) -> str:
        """
        转换为 Markdown 格式

        用于同步到 Halo 博客时生成格式化内容。
        """
        meta = (
            f"**作者**：{self.author}\n"
            f"**班级**：{self.class_name or '未填写'}\n"
            f"**姓名**：{self.user_name or '未填写'}\n"
        )

        if self.category:
            meta += f"**栏目**：{self.category}\n"

        # 附件区块：展示原始 URL 链接（本地路径对 Halo 无意义）
        attachments_block = ""
        if self.attachments:
            lines = []
            for att in self.attachments:
                if isinstance(att, dict):
                    lines.append(f"- [{att.get('name', '附件')}]({att.get('url', '#')})")
            if lines:
                attachments_block = f"\n\n**附件**：\n" + "\n".join(lines)

        if self.source == "wjx":
            source_line = "> 来源：问卷星表单投稿\n"
            serial_line = f"> 答卷编号：{self.wjx_joinid or 'N/A'}\n"
        elif self.source == "tally":
            source_line = "> 来源：Tally 表单投稿\n"
            serial_line = f"> 答卷编号：{self.tally_response_id or 'N/A'}\n"
        else:
            source_line = "> 来源：tduck 表单投稿\n"
            serial_line = f"> 投稿序号：{self.tduck_serial or 'N/A'}\n"

        footer = (
            serial_line +
            f"> 提交时间：{self.submit_time or '未知'}\n"
            f"> 提交地点：{self.submit_address or '未知'}\n"
            f"{source_line}"
        )

        return f"{meta}\n\n---\n\n{self.content}{attachments_block}\n\n---\n\n{footer}"
