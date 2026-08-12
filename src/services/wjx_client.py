"""
问卷星 (wjx.cn) 开放平台 API 客户端

封装与问卷星开放平台的交互，包括：
- 获取问卷内容（题目列表）: action=1000001
- 获取答卷数据（批量同步历史答卷）: action=1001002
- 数据推送 Webhook 数据验证

【前提说明】
- OpenAPI 需要问卷星开放平台权限（ApiKey，通常需企业版或联系客服开通）
- 数据推送（Webhook）不需要 API 权限，在问卷设置中配置推送地址即可
- ⚠️ 请求参数以官方 SDK（github.com/wjxcom/wjx-ai-kit）为准：
  业务参数名为 vid（问卷编号）而非 activity，且 action 需同时放在 JSON body 中
- ⚠️ 答卷接口 (1001002) 的答案位于 submitdata 编码串（"题号$答案}题号$答案"），
  需要配合 1000001 返回的题目信息（q_index）解码；本客户端在
  _decode_response_records() 中自动处理，旧版扁平键（q1/q2 直接在答卷中）也兼容
- ⚠️ 答卷接口 (1001002) 的响应 data 外层结构官方文档未完整公开，
  本客户端按通用结构做了防御性解析；若实际结构与预期不符，
  只需要修改 _extract_response_list() 一个方法。

支持热更新（无需重启服务）：
- 所有配置项使用 @property 动态获取
- 修改 config.json 后调用 POST /api/config/reload 即可生效
- 支持热更新的配置：api_key, base_url, activity, timeout

使用方法：
    # 1. 修改 config.json 中的 wjx.api_key 和 wjx.activity
    nano config.json

    # 2. 调用热更新 API
    curl -X POST http://localhost:5000/api/config/reload

    # 3. 新配置立即生效，无需重启服务
"""

import logging
import requests
from typing import Dict, Any, List, Optional
from src.config import config


class WjxClient:
    """
    问卷星开放平台 API 客户端

    配置信息从 config.json 的 wjx 部分读取。

    支持热更新：每次请求时获取最新配置值
    """

    def __init__(self):
        """初始化问卷星客户端（不缓存配置）"""
        self.logger = logging.getLogger(__name__)

    @property
    def base_url(self) -> str:
        """获取 base_url（每次从 config 读取）"""
        return config.wjx.get("base_url", "https://www.wjx.cn/openapi/default.aspx")

    @property
    def api_key(self) -> str:
        """获取 api_key（每次从 config 读取）"""
        return config.wjx.get("api_key", "")

    @property
    def activity(self) -> str:
        """获取默认问卷 ID（每次从 config 读取）"""
        return config.wjx.get("activity", "")

    @property
    def timeout(self) -> int:
        """获取 timeout（每次从 config 读取）"""
        return config.wjx.get("timeout", 30)

    def _make_request(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        发送请求到问卷星开放平台

        API: POST {base_url}?action={action}
        请求体: JSON，包含 action + 业务参数（官方 SDK 约定 action 同时在 body 中）
        认证: Authorization: Bearer {api_key}

        Args:
            action: 接口编号（如 1000001 获取问卷内容、1001002 获取答卷数据）
            params: 业务参数（如 {"vid": "问卷ID"}）

        Returns:
            响应中的 data 字段

        Raises:
            ValueError: 接口返回 result=false 或缺少 data
            requests.RequestException: 网络请求失败
        """
        url = f"{self.base_url}?action={action}"
        body = dict(params or {})
        body["action"] = action  # 官方 SDK 将 action 同时放在 body 中

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        self.logger.debug(f"请求问卷星 API: POST {url}")

        try:
            response = requests.post(
                url=url,
                json=body,
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            result = response.json()
        except requests.RequestException as e:
            self.logger.error(f"请求问卷星 API 失败: {e}", exc_info=True)
            raise

        if not result.get("result", False):
            errmsg = result.get("errormsg") or result.get("error") or "未知错误"
            raise ValueError(f"问卷星接口调用失败: {errmsg}")

        if "data" not in result:
            raise ValueError(f"问卷星接口响应缺少 data 字段: {result}")

        return result.get("data")

    def get_form_info(self, activity: Optional[str] = None) -> Dict[str, Any]:
        """
        获取问卷内容（题目定义）

        API: action=1000001，必填参数 vid（问卷编号）

        用于查看问卷的题目列表，方便配置 wjx.field_ids（题目标识为 q1, q2, ...，
        按答题题目顺序编号）。
        返回的 data.questions 同时用于解码答卷数据中的 submitdata 编码答案。

        Args:
            activity: 问卷 ID，不传则使用 config 中的 wjx.activity

        Returns:
            问卷内容数据（含 questions 题目列表）

        Raises:
            ValueError: 接口调用失败或缺少 activity 配置
        """
        activity = activity or self.activity
        if not activity:
            raise ValueError("未配置问卷 ID，请在 config.json 的 wjx.activity 中填写")

        self.logger.info(f"获取问卷内容: {activity}")

        data = self._make_request("1000001", {
            "vid": activity,
            "get_questions": True,
            "get_items": True,
        })

        self.logger.info(f"成功获取问卷内容: {activity}")
        return data

    def get_responses(self, activity: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        获取答卷数据（批量同步历史答卷）

        API: action=1001002，必填参数 vid（问卷编号）

        答卷答案在现代接口中位于 submitdata 编码串（"题号$答案}题号$答案"，题号为
        1000001 返回的原始 q_index），本方法会自动拉取问卷题目信息解码为
        q1, q2, ...（按答题题目顺序），并保持旧版扁平键格式（q1/q2 直接在答卷中）
        的答卷原样返回。

        Args:
            activity: 问卷 ID，不传则使用 config 中的 wjx.activity

        Returns:
            答卷列表，每张答卷形如：
            {
                "joinid": "101812480275",       // 答卷编号（去重键，由 jid 归一化而来）
                "submittime": "2016-08-23 10:01:59",
                "q1": "高一十三班",              // 题目标识为 q1, q2, ...（按题目顺序）
                "q2": "小明",
                ...
            }

        Raises:
            ValueError: 接口调用失败或缺少 activity 配置
        """
        activity = activity or self.activity
        if not activity:
            raise ValueError("未配置问卷 ID，请在 config.json 的 wjx.activity 中填写")

        self.logger.info(f"获取答卷数据: {activity}")

        data = self._make_request("1001002", {"vid": activity})

        records = self._extract_response_list(data)
        records = self._decode_response_records(records, activity)
        self.logger.info(f"成功获取 {len(records)} 条答卷")
        return records

    def _decode_response_records(
        self,
        records: List[Dict[str, Any]],
        activity: str,
    ) -> List[Dict[str, Any]]:
        """
        解码答卷记录：submitdata → q1/q2/... 扁平键，jid → joinid

        - 答卷含 submitdata 字段时，用问卷题目信息（1000001）把编码答案解码为
          q1, q2, ...（按答题题目顺序，跳过非答题题目如分页/说明/元数据）
        - jid 归一化为 joinid（旧推送格式的答卷编号字段名）
        - 已含 q1/q2 扁平键的旧格式答卷原样返回

        Args:
            records: _extract_response_list 提取的答卷列表
            activity: 问卷 ID

        Returns:
            解码后的答卷列表
        """
        if not records:
            return records

        has_submitdata = any(
            isinstance(r, dict) and r.get("submitdata") for r in records
        )
        if not has_submitdata:
            # 旧格式（答案直接为 q1/q2 扁平键），仅归一化 jid
            return [self._normalize_joinid(r) for r in records if isinstance(r, dict)]

        # 拉取问卷题目信息，构建 q_index -> 答题序号 映射
        position_map: Dict[int, int] = {}
        try:
            survey = self.get_form_info(activity)
            position = 0
            for question in survey.get("questions") or []:
                if not isinstance(question, dict):
                    continue
                # 非答题题目（分页/段落/问卷基础信息元数据）不参与编号
                if question.get("q_type") in (1, 2):
                    continue
                position += 1
                position_map[int(question["q_index"])] = position
        except Exception as e:
            self.logger.warning(
                f"获取问卷题目信息失败，submitdata 将保留原始编码: {e}"
            )
            return [self._normalize_joinid(r) for r in records if isinstance(r, dict)]

        decoded = []
        for record in records:
            if not isinstance(record, dict):
                continue
            record = dict(record)
            record = self._normalize_joinid(record)
            submitdata = record.get("submitdata")
            if submitdata and position_map:
                answers = self._decode_submitdata(str(submitdata), position_map)
                record.update(answers)
            decoded.append(record)
        return decoded

    @staticmethod
    def _normalize_joinid(record: Dict[str, Any]) -> Dict[str, Any]:
        """将 jid（现代接口答卷编号字段）归一化为 joinid（旧推送格式字段名）"""
        if record.get("jid") and not record.get("joinid"):
            record["joinid"] = record["jid"]
        return record

    @staticmethod
    def _decode_submitdata(
        submitdata: str,
        position_map: Dict[int, int],
    ) -> Dict[str, str]:
        """
        解码 submitdata 编码串为 q{答题序号} 扁平键

        submitdata 格式："题号$答案}题号$答案"，题号为原始 q_index；
        position_map 由 _decode_response_records 从问卷题目信息构建。

        Args:
            submitdata: 编码字符串，如 "2$高一十三班}3$小明}4$我喜欢小红"
            position_map: q_index -> 答题序号（1-based，跳过非答题题目）

        Returns:
            {"q1": "高一十三班", "q2": "小明", ...}
        """
        answers: Dict[str, str] = {}
        for part in submitdata.split("}"):
            if "$" not in part:
                continue
            q_index_str, _, value = part.partition("$")
            try:
                q_index = int(q_index_str)
            except ValueError:
                continue
            position = position_map.get(q_index)
            if position is not None:
                answers[f"q{position}"] = value.strip()
        return answers

    def _extract_response_list(self, data: Any) -> List[Dict[str, Any]]:
        """
        从答卷接口响应中提取答卷列表（防御性解析）

        ⚠️ 问卷星答卷接口 (1001002) 的 data 结构官方文档未完整公开，
        这里兼容了常见的几种结构：
        - data 本身是列表: [{"joinid": "...", "q1": "..."}, ...]
        - data 是字典且包含 records/list/data 列表键
        - data 是字典且本身含 joinid/题目键（单条答卷）

        如果实际结构不同，只需要修改这个方法。

        Args:
            data: 接口返回的 data 字段

        Returns:
            答卷字典列表
        """
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict)]

        if isinstance(data, dict):
            for key in ("records", "list", "data", "answerList", "responses"):
                value = data.get(key)
                if isinstance(value, list):
                    return [r for r in value if isinstance(r, dict)]

            # 单条答卷（字典本身含题目键）
            if "joinid" in data or any(str(k).startswith("q") for k in data.keys()):
                return [data]

        self.logger.warning(f"无法识别的答卷数据结构: {type(data)}")
        return []

    def validate_push_payload(self, payload: Dict[str, Any]) -> bool:
        """
        验证数据推送 Webhook 请求的数据格式

        问卷星数据推送格式示例：
        {
            "activity": "5657754",              // 问卷 ID（必填）
            "name": "问卷名称",
            "submittime": "2016-08-23 10:01:59",
            "joinid": "101812480275",           // 答卷编号
            "totalvalue": "15",
            "timetaken": "528",
            "sign": "",
            "q1": "1",                          // 题目答案，题目标识为 q1, q2, ...
            "q2": "测试",
            "q3": "1,2"
        }

        Args:
            payload: 数据推送请求体

        Returns:
            数据格式是否有效
        """
        if not isinstance(payload, dict):
            self.logger.warning("数据推送格式错误: 不是字典类型")
            return False

        if not payload.get("activity"):
            self.logger.warning("数据推送格式错误: 缺少 activity（问卷 ID）")
            return False

        has_answer = any(str(key).startswith("q") for key in payload.keys())
        if not has_answer:
            self.logger.warning("数据推送格式错误: 缺少题目答案字段（q1, q2, ...）")
            return False

        return True


# 单例实例
wjx_client = WjxClient()
