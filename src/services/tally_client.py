"""
Tally (tally.so) API 客户端

封装与 Tally 表单平台的交互，包括：
- 获取表单字段定义: GET /forms/{formId}/questions
- 拉取答卷数据（批量同步）: GET /forms/{formId}/submissions
- Webhook 数据验证（表单提交时 Tally 主动推送）

Tally Webhook 配置：
- 在 Tally 表单 → Settings → Integrations → Webhooks 中配置推送地址
- URL: http://your-server:5000/webhook/tally
- Method: POST，Content-Type: application/json

Tally API 认证：Authorization: Bearer {api_key}
（API Key 在 Tally 后台 → Settings → API 中生成）

注意：Tally API 于 2025 年升级后：
- 答卷接口由 /forms/{id}/responses 变更为 /forms/{id}/submissions（旧路径返回 401）
- 分页参数由 pageSize 变更为 limit（上限 500）
- 题目 ID 为随机短 ID（如 EKOE2N），不再是 question_1 这类顺序编号，
  需通过 /api/tally/fields 查看实际 ID 后填入 tally.field_ids

支持热更新（无需重启服务）：
- 所有配置项使用 @property 动态获取
- 修改 config.json 后调用 POST /api/config/reload 即可生效
- 支持热更新的配置：api_key, form_id, timeout

使用方法：
    # 1. 修改 config.json 中的 tally.api_key 和 tally.form_id
    nano config.json

    # 2. 调用热更新 API
    curl -X POST http://localhost:5000/api/config/reload

    # 3. 新配置立即生效，无需重启服务
"""

import logging
import requests
from typing import Dict, Any, List, Optional
from src.config import config
from src.services.field_sync import extract_field_options


class TallyClient:
    """
    Tally API 客户端

    配置信息从 config.json 的 tally 部分读取。

    支持热更新：每次请求时获取最新配置值
    """

    def __init__(self):
        """初始化 Tally 客户端（不缓存配置）"""
        self.logger = logging.getLogger(__name__)

    @property
    def base_url(self) -> str:
        """获取 base_url（每次从 config 读取）"""
        return config.tally.get("base_url", "https://api.tally.so")

    @property
    def api_key(self) -> str:
        """获取 api_key（每次从 config 读取）"""
        return config.tally.get("api_key", "")

    @property
    def form_id(self) -> str:
        """获取 form_id（每次从 config 读取）"""
        return config.tally.get("form_id", "")

    @property
    def timeout(self) -> int:
        """获取 timeout（每次从 config 读取）"""
        return config.tally.get("timeout", 30)

    def _make_request(self, endpoint: str) -> Dict[str, Any]:
        """
        发送 HTTP 请求到 Tally API

        Args:
            endpoint: API 端点路径（以 / 开头）

        Returns:
            JSON 响应数据

        Raises:
            ValueError: 接口调用失败（含 HTTP 错误码，附中文说明）或缺少 api_key
            requests.RequestException: 网络请求失败
        """
        if not self.api_key:
            raise ValueError(
                "未配置 Tally API Key，请在 config.json 的 tally.api_key 中填写"
            )

        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        self.logger.debug(f"请求 Tally API: GET {url}")

        try:
            response = requests.get(
                url=url,
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            msg = self._friendly_error(status)
            self.logger.error(f"请求 Tally API 失败: {msg} (HTTP {status})")
            raise ValueError(msg) from e
        except requests.RequestException as e:
            self.logger.error(f"请求 Tally API 失败: {e}", exc_info=True)
            raise

    @staticmethod
    def _friendly_error(status: Optional[int]) -> str:
        """将 HTTP 错误码转换为可读的中文提示"""
        if status == 401:
            return "Tally API 认证失败 (401)：API Key 无效或已失效，请检查 tally.api_key"
        if status == 403:
            return "Tally API 权限不足 (403)：当前 API Key 无权访问该资源，请检查 Key 所属用户权限"
        if status == 404:
            return "Tally 表单或资源不存在 (404)：请检查 tally.form_id 是否正确"
        if status == 429:
            return "Tally API 请求过于频繁 (429)：请稍后重试"
        return f"Tally API 请求失败 (HTTP {status or '未知'})"

    @staticmethod
    def _normalize_answer(value: Any) -> Any:
        """
        归一化 Tally 答卷答案

        文本题答案是纯字符串；选择题/多选题可能是字典或列表，
        提取其中的可展示值，避免把 "{'value': 'xxx'}" 存入投稿内容。

        文件上传题答案为 {"name": "...", "url": "..."}（无 value 键），
        此时回退取 url 键，保证 API 同步路径的附件 URL 不丢失
        （Webhook 路径保留原始值，不受影响）。
        """
        if value is None:
            return None
        if isinstance(value, dict):
            v = value.get("value")
            if v is None:
                v = value.get("url")
            return v if v is not None else str(value)
        if isinstance(value, list):
            parts = []
            for item in value:
                if isinstance(item, dict):
                    v = item.get("value")
                    if v is None:
                        v = item.get("url")
                    if v is None:
                        v = str(item)
                else:
                    v = item
                if v is not None:
                    parts.append(str(v))
            return ", ".join(parts)
        return value

    def get_form_fields(self, form_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        获取表单字段定义

        API: GET /forms/{formId}/questions

        Returns:
            字段定义列表，每个字段包含 value(题目 ID), label(题目文本), type 等属性

        Example:
            [
                {"value": "EKOE2N", "label": "班级", "type": "INPUT_TEXT"},
                {"value": "JxP9Mq", "label": "姓名", "type": "INPUT_TEXT"},
                {"value": "Zq3KwL", "label": "投稿内容", "type": "TEXTAREA"}
            ]

        注意：题目 ID 为随机短 ID（不是 question_1 这类顺序编号），
        需将实际 ID 填入 config.json 的 tally.field_ids。

        Raises:
            ValueError: 接口调用失败或缺少 form_id 配置
        """
        form_id = form_id or self.form_id
        if not form_id:
            raise ValueError("未配置表单 ID，请在 config.json 的 tally.form_id 中填写")

        self.logger.info(f"获取 Tally 表单字段定义: {form_id}")

        data = self._make_request(f"/forms/{form_id}/questions")

        # /questions 端点不返回选择题选项，尝试从完整表单定义中补充
        # （GET /forms/{formId} 的 fields 中 MULTIPLE_CHOICE 等题型带 options），
        # 供栏目题生成 ABCD 对应；获取失败不影响字段列表本身
        try:
            options_by_uuid = self.get_form_field_options(form_id)
        except Exception as e:
            self.logger.info(f"获取表单选项列表失败（不影响字段定义）: {e}")
            options_by_uuid = {}

        fields = []
        for q in data.get("questions") or []:
            if not isinstance(q, dict):
                continue
            key = q.get("id")
            if not key:
                continue
            entry = {
                "value": key,
                "label": q.get("title") or key,
                "type": q.get("type") or "input",
            }
            # 选择题的选项列表（供栏目字段生成 ABCD 对应）
            options = extract_field_options(q)
            if not options and options_by_uuid:
                for f in q.get("fields") or []:
                    if isinstance(f, dict) and options_by_uuid.get(f.get("uuid")):
                        options = options_by_uuid[f["uuid"]]
                        break
            if options:
                entry["options"] = options
            fields.append(entry)

        self.logger.info(f"成功获取 {len(fields)} 个字段定义")
        return fields

    def get_form_field_options(self, form_id: Optional[str] = None) -> Dict[str, List[str]]:
        """
        获取表单各字段的选项映射（字段 uuid → 选项文本列表）

        完整表单定义（GET /forms/{formId}）中的 fields 数组里，
        MULTIPLE_CHOICE / DROPDOWN 等题型带有 options（形如 [{"id": ..., "text": "..."}]）；
        字段 uuid 与 /questions 返回的题目 fields[].uuid（blockGroupUuid）对应。

        Args:
            form_id: 表单 ID，不传则使用 config 中的 tally.form_id

        Returns:
            {字段 uuid: [选项1, 选项2, ...]}，无选项的题型不出现在结果中

        Raises:
            ValueError: 接口调用失败或缺少 form_id 配置
        """
        form_id = form_id or self.form_id
        if not form_id:
            raise ValueError("未配置表单 ID，请在 config.json 的 tally.form_id 中填写")

        data = self._make_request(f"/forms/{form_id}")
        form = data.get("form") or data

        result: Dict[str, List[str]] = {}
        for f in form.get("fields") or []:
            if not isinstance(f, dict):
                continue
            uuid = f.get("uuid")
            options = extract_field_options(f)
            if uuid and options:
                result[uuid] = options

        self.logger.info(f"成功获取 {len(result)} 个字段的选项列表")
        return result

        self.logger.info(f"成功获取 {len(fields)} 个字段定义")
        return fields

    def get_responses(self, form_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        获取答卷数据（批量同步历史答卷）

        API: GET /forms/{formId}/submissions，支持 page/limit 分页
        （limit 上限 500，本方法以 100 条/页自动翻页拉取全部答卷）

        Args:
            form_id: 表单 ID，不传则使用 config 中的 tally.form_id

        Returns:
            答卷列表（统一转换为旧 records 结构，兼容解析器），每张答卷形如：
            {
                "responseId": "resp_xxx",        // 答卷编号（去重键）
                "submissionId": "subm_xxx",
                "formId": "mXy3Z1",
                "createdAt": "2023-01-01T12:00:00.000Z",
                "fields": [{"key", "label", "type", "value"}, ...]
            }

        Raises:
            ValueError: 接口调用失败或缺少 form_id 配置
        """
        form_id = form_id or self.form_id
        if not form_id:
            raise ValueError("未配置表单 ID，请在 config.json 的 tally.form_id 中填写")

        self.logger.info(f"获取 Tally 答卷数据: {form_id}")

        records: List[Dict[str, Any]] = []
        page = 1
        limit = 100

        while True:
            data = self._make_request(
                f"/forms/{form_id}/submissions?page={page}&limit={limit}"
            )

            # 题目元信息（题目 ID -> label/type），用于给答卷的每题答案补充字段标签
            qmeta: Dict[str, Dict[str, str]] = {}
            for q in data.get("questions") or []:
                if isinstance(q, dict) and q.get("id"):
                    qmeta[q["id"]] = {
                        "label": q.get("title") or q["id"],
                        "type": q.get("type") or "input",
                    }

            items = data.get("submissions") or []
            for item in items:
                if isinstance(item, dict):
                    records.append(self._adapt_submission(item, qmeta))

            total_count = (data.get("totalNumberOfSubmissionsPerFilter") or {}).get("all")
            self.logger.debug(f"拉取第 {page} 页，本页 {len(items)} 条（共 {total_count or '?'} 条）")

            # 翻页：优先用 hasMore 标志，缺失时用「本页不足 limit 条」兜底，避免死循环
            has_more = data.get("hasMore")
            if has_more is False or len(items) < limit:
                break
            if not items:
                break
            page += 1

        self.logger.info(f"成功获取 {len(records)} 条答卷")
        return records

    @staticmethod
    def _adapt_submission(
        submission: Dict[str, Any],
        qmeta: Dict[str, Dict[str, str]],
    ) -> Dict[str, Any]:
        """
        将新版 API 的 submission 结构转换为旧 records 结构（兼容解析器）

        新版结构：
        {
            "id": "GG6z5L", "formId": "mexJoq", "isCompleted": true,
            "submittedAt": "2024-12-30T09:02:01.000Z",
            "responses": [{"id": "...", "questionId": "EKOE2N", "answer": "Filip"}]
        }
        """
        fields = []
        for r in submission.get("responses") or []:
            if not isinstance(r, dict):
                continue
            qid = r.get("questionId")
            if not qid:
                continue
            meta = qmeta.get(qid) or {}
            fields.append({
                "key": qid,
                "label": meta.get("label") or qid,
                "type": meta.get("type") or "input",
                "value": TallyClient._normalize_answer(r.get("answer")),
            })

        return {
            "responseId": submission.get("id"),
            "submissionId": submission.get("id"),
            "formId": submission.get("formId"),
            "createdAt": submission.get("submittedAt"),
            "fields": fields,
        }

    def validate_webhook_payload(self, payload: Dict[str, Any]) -> bool:
        """
        验证 Tally Webhook 请求的数据格式

        Tally Webhook 推送的数据格式示例：
        {
            "eventId": "evt_xxx",
            "createdAt": "2023-01-01T12:00:00.000Z",
            "data": {
                "responseId": "resp_xxx",
                "fields": [
                    {"key": "question_1", "label": "班级", "type": "input", "value": "高一十三班"},
                    {"key": "question_2", "label": "姓名", "type": "input", "value": "小明"},
                    {"key": "question_3", "label": "投稿内容", "type": "textarea", "value": "我喜欢小红"}
                ]
            }
        }

        Args:
            payload: Webhook 请求体

        Returns:
            数据格式是否有效
        """
        if not isinstance(payload, dict):
            self.logger.warning("Tally Webhook 数据格式错误: 不是字典类型")
            return False

        data = payload.get("data")
        if not isinstance(data, dict):
            self.logger.warning("Tally Webhook 数据格式错误: 缺少 data 字段")
            return False

        fields = data.get("fields")
        if not isinstance(fields, list) or not fields:
            self.logger.warning("Tally Webhook 数据格式错误: data.fields 为空")
            return False

        # 字段需包含 key/value（任一字段符合即可，部分字段可能无 value）
        has_answer = any(
            isinstance(f, dict) and f.get("key") and f.get("value") is not None
            for f in fields
        )
        if not has_answer:
            self.logger.warning("Tally Webhook 数据格式错误: 缺少题目答案（data.fields 中无 key/value）")
            return False

        return True


# 单例实例
tally_client = TallyClient()
