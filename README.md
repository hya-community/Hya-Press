# Hya-Press 校园墙同步服务 v1.0.3
基于ic-horizon-os的campus-wall-sync
将 表单平台API 表单收到的投稿自动存入数据库，支持人工/AI 审核。

支持的表单平台：**tduck / 问卷星 (wjx) / Tally**（三选一启用）。

## 版本更新信息

### v1.0.3

- **新增 HyaPress 本地目录功能**：在系统文档目录（`~/Documents`）下自动创建
  `HyaPress` 文件夹（可通过 `hyapress.base_dir` 自定义），目录结构如下：

  ```markdown
  HyaPress
  ├── OutPut
  │   └── 2026-W41        # 导出的投稿 .md（以周为区分的日期）
  └── Saved
      └── 2026-W41        # 附件归档（以周为区分的日期）
  ```

- **新增附件归档**：附件下载成功后，自动按「班级+姓名+栏目+投稿时间」重命名，
  整理到 `HyaPress/Saved/<周>/`（原名文件仍保留在 `data/uploads/` 供后台预览，
  同名文件自动追加序号，归档路径写入附件元信息 `saved_path`）
- **新增投稿导出**：`POST /api/hyapress/export` 将投稿导出为 `.md` 到
  `HyaPress/OutPut/<周>/`，每条投稿一个区块，区块之间以分隔符与换行区分：

  ```markdown
  ***班级*** *姓名* **栏目**
   正文
  ---
  ```

- **栏目使用 A/B/C/D 区分**：栏目值为字母（A-D）时直接使用；为栏目名称时按
  `hyapress.categories`（字母→栏目名映射，可在 config.json 修改）反向查找为字母；
  未映射的栏目保留原值，空栏目显示为 `?`
- **新增动态字段更新**：`POST /api/config/fields/sync` 一键拉取平台最新字段定义，
  自动重新匹配并保存字段映射（无建议的角色保留原值），表单题目变化后无需手动逐项修改，
  管理后台「表单字段同步」卡片新增「一键同步」按钮；
  同步到栏目字段后自动更新栏目字母映射（A/B/C/D）：
  ① 优先取表单接口返回的栏目题选项顺序（Tally 会额外请求完整表单定义获取选项）；
  ② 表单接口不含选项时，按已入库投稿的栏目值首次出现顺序推断；
  映射写入 `hyapress.categories` 并实时反映在管理后台「栏目字母映射」中，
  供导出与附件归档使用
- **新增 HyaPress 信息接口**：`GET /api/hyapress/info` 返回目录路径、当前周文件夹、
  文件计数与栏目字母映射；管理后台配置页新增「HyaPress 导出」卡片
- **投稿界面附件查看增强**：投稿详情中每个附件显示文件名；图片附件直接预览
  （点击可放大查看），压缩包附件可在线预览内容清单（仅限 zip / tar 系，
  新接口 `GET /api/posts/attachment/archive-list`），其他类型提供下载链接
- **投稿界面批量操作**：投稿列表支持勾选后批量同步到 Halo、批量拒绝、批量删除
  （新接口 `POST /api/posts/batch-reject` / `POST /api/posts/batch-delete`，
  批量删除同样会清理本地附件文件）
- **修复附件下载被 SSRF 防护误拒**：代理工具（Clash 等）的 fake-ip DNS 会把公网域名
  解析到 `198.18.0.0/15` 保留网段，新版 Python 将其判定为内网地址，导致附件下载被拒。
  新增配置 `attachment.private_ip_passthrough`（内网网段白名单，CIDR 列表），
  默认放行 `198.18.0.0/15`；真实内网网段（192.168/10/172.16 等）仍会被拦截
- 配置热更新支持扩展：`hyapress.enabled` / `hyapress.base_dir`

### v1.0.2

- **新增 Tally 表单平台支持**：API 定时同步 + Webhook 推送 + 字段定义接口（`/api/tally/fields`），
  管理后台新增 Tally 配置卡片，配置全程 GUI 化
- **修复 Tally 同步 401 报错**：Tally API 升级后旧接口 `/responses` 已失效，
  迁移到新版 `/submissions` 接口（分页拉取 + 答案归一化），文件上传题答案保留 URL
- **新增投稿栏目同步**：表单「投稿栏目」题可映射为 category 角色，
  标题自动加前缀（`【表白墙】班级-姓名投稿`），栏目存入独立数据库列并加入 tags
- **新增附件下载**：表单附件题可映射为 attachment 角色，投稿中的附件 URL
  自动下载到本地 `data/uploads/`（含 SSRF 防护与大小限制），数据库以 JSON 保存元信息，
  管理后台投稿详情可直接预览图片（`/uploads/` 路由）
- **字段同步新增两个角色**：投稿栏目（栏目/分类/板块/类别）、附件（附件/图片/照片/文件/上传），
  自动匹配并写入 GUI 配置，解析器动态读取立即生效
- **新增删除投稿功能**：管理后台投稿列表与详情弹窗可删除投稿
  （数据库记录 + 本地附件文件一并清理，已同步到 Halo 的文章不受影响）
- 配置热更新支持扩展：`attachment.*`（enabled/save_dir/max_size_mb/timeout）
- 数据库自动迁移新增 `category` / `attachments` 列，旧数据无需手动处理

## 工作流程

```
┌─────────────────────────────────────────────────────────────────┐
│                        投稿处理流程                              │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  表单平台提交 (tduck / 问卷星 / Tally)                            │
│      ↓                                                          │
│  Webhook 触发 / 定时同步                                         │
│      ↓                                                          │
│  解析表单数据 (questionnaire_parser.py / wjx_parser.py /         │
│               tally_parser.py)                                  │
│      ↓                                                          │
│  敏感词过滤 (content_filter.py)                                  │
│      ↓                                                          │
│  存入数据库 (状态: pending)                                      │
│      ↓                                                          │
│  [可选] 同步到 Halo 博客 (需启用 halo.enabled)                   │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```


## 协作分工

```
┌─────────────────────────────────────────────────────────────┐
│                        项目成员                              │
├─────────────────────────┬───────────────────────────────────┤
│      开发组（学生）       │            运维组                 │
│  只改 src/hooks/ 目录    │     只管部署和基础设施              │
│  • 表单解析逻辑           │     • Docker/1Panel               │
│  • 敏感词过滤            │     • 服务器维护                    │
│  • AI审核配置           │     • CI/CD 流水线                  │
│  • 业务流程调整          │     • 监控告警                     │
└─────────────────────────┴───────────────────────────────────┘
```


## 快速开始

### 1. 本地开发（Windows/Mac/Linux）

```bash
# 方式一：Windows 双击运行
run_local.bat

# 方式二：Linux 运行（需先赋予执行权限）
chmod +x run_local.sh
./run_local.sh

# 方式三：命令行
pip install -r requirements.txt
python -m src.app
```
启动服务后，打开浏览器访问 `http://localhost:5000/admin` 开发后台管理界面。

### 2. 配置服务

复制配置文件并填写配置：

```bash
cp config.json.example config.json
```

编辑 `config.json`：

```json
{
    "app": {
        "debug": false,
        "host": "0.0.0.0",
        "port": 5000
    },
    "database": {
        "path": "data/campus_wall.db"
    },
    "halo": {
        "enabled": false,
        "api_url": "https://你的Halo博客地址",
        "api_token": "你的API Token"
    },
    "tduck": {
        "enabled": true,
        "api_key": "你的tduck API Key",
        "base_url": "https://x.tduckcloud.com",
        "field_ids": {
            "class": "inputxxx",
            "name": "inputyyy",
            "content": "textareazzz",
            "category": "",        // 投稿栏目题目 ID（可选）
            "attachment": ""       // 附件上传题目 ID（可选）
        },
        "sync": {
            "enabled": true,
            "interval_minutes": 5
        }
    },
    "wjx": {
        "enabled": false,
        "api_key": "你的问卷星开放平台 ApiKey",
        "activity": "问卷ID",
        "field_ids": {
            "class": "q1",
            "name": "q2",
            "content": "q3",
            "category": "",        // 投稿栏目题目编号（可选）
            "attachment": ""       // 附件上传题目编号（可选）
        },
        "sync": {
            "enabled": true,
            "interval_minutes": 5
        }
    },
    "tally": {
        "enabled": false,
        "api_key": "你的 Tally API Key",
        "form_id": "表单ID",
        "field_ids": {
            "class": "班级题目ID（访问 /api/tally/fields 查看）",
            "name": "姓名题目ID",
            "content": "投稿内容题目ID",
            "category": "",        // 投稿栏目题目 ID（可选）
            "attachment": ""       // 附件上传题目 ID（可选）
        },
        "sync": {
            "enabled": true,
            "interval_minutes": 5
        }
    },
    "content_filter": {
        "replace_mode": true
    },
    "attachment": {
        "enabled": false,          // 启用附件下载到本地
        "save_dir": "data/uploads",// 保存目录（相对路径基于项目根）
        "max_size_mb": 20,         // 单个附件大小上限（MB）
        "timeout": 15,             // 下载超时（秒）
        "private_ip_passthrough": ["198.18.0.0/15"]  // SSRF 白名单网段（代理 fake-ip DNS 场景）
    },
    "hyapress": {
        "enabled": true,           // 启用 HyaPress 归档与导出
        "base_dir": "",            // HyaPress 根目录，留空 = 文档目录/HyaPress
        "categories": {            // 栏目字母映射（字母→栏目名）
            "A": "表白墙",
            "B": "失物招领",
            "C": "社团活动",
            "D": "其他"
        }
    }
}
```

### 3. 启动服务

```bash
python -m src.app
```

服务启动后访问：
- 健康检查: http://localhost:5000/health
- 投稿列表: http://localhost:5000/api/posts
- 查看字段定义: http://localhost:5000/api/tduck/fields
- 查看问卷题目: http://localhost:5000/api/wjx/fields
- 查看 Tally 字段: http://localhost:5000/api/tally/fields


## 配置说明

### Halo 同步开关

```json
{
    "halo": {
        "enabled": false,    // 设为 true 启用同步到 Halo
        "api_url": "...",
        "api_token": "..."
    }
}
```

| 值 | 行为 |
|----|------|
| `false` | 只存数据库，不同步到 Halo |
| `true` | 存数据库 + 同步到 Halo |

### tduck 定时同步

```json
{
    "tduck": {
        "sync": {
            "enabled": true,           // 启用定时同步
            "interval_minutes": 5      // 每 5 分钟同步一次
        }
    }
}
```

### 问卷星定时同步

```json
{
    "wjx": {
        "enabled": true,               // 必须先启用问卷星平台
        "sync": {
            "enabled": true,           // 启用定时同步
            "interval_minutes": 5      // 每 5 分钟同步一次
        }
    }
}
```

### Tally 定时同步

```json
{
    "tally": {
        "enabled": true,               // 必须先启用 Tally 平台
        "sync": {
            "enabled": true,           // 启用定时同步
            "interval_minutes": 5      // 每 5 分钟同步一次
        }
    }
}
```

注意：tduck 默认启用（向后兼容），问卷星 / Tally 默认禁用，需要显式设置 `wjx.enabled = true` 或 `tally.enabled = true`。三个平台严格互斥，启用一个会自动禁用另外两个。

### 敏感词过滤模式

```json
{
    "content_filter": {
        "replace_mode": true    // true: 替换为***后通过, false: 直接拒绝
    }
}
```

### 投稿栏目与附件

表单中的「投稿栏目」和「附件上传」题为可选角色，在管理后台「字段同步」卡片中映射保存后生效：

- **投稿栏目**：标题自动加前缀（`【表白墙】高一十三班-小明的投稿`），栏目单独存入 `category` 列，并加入 tags
- **附件**：启用 `attachment.enabled` 后，附件 URL 会下载到本地 `data/uploads/` 目录（含 SSRF 防护与大小限制），
  数据库以 JSON 列表保存元信息，管理后台投稿详情经 `/uploads/` 路由预览图片
- 未配置栏目/附件角色或值为空时自动跳过，不影响正常投稿

### HyaPress 归档与导出

服务会在文档目录（`~/Documents`，可用 `hyapress.base_dir` 自定义）下自动创建 `HyaPress` 文件夹：

- **附件归档（Saved）**：附件下载成功后，自动按「班级+姓名+栏目+投稿时间」重命名
  （如 `高一十三班小明A20260307_141502.jpg`），整理到 `Saved/<周>/`，
  周文件夹以 ISO 周编号命名（如 `2026-W41`），同名文件自动追加序号
- **投稿导出（OutPut）**：调用 `POST /api/hyapress/export` 导出投稿为 `.md`，
  投稿按归属周分组，每周一个文件；导出格式（每条投稿一个区块，区块之间以分隔符与换行区分）：

  ```markdown
  ***班级*** *姓名* **栏目**
   正文
  ---
  ```

- **栏目 ABCD 区分**：栏目值为 A-D 字母时直接使用；为栏目名称时按 `hyapress.categories`
  映射为字母；未映射的栏目保留原值，空栏目显示为 `?`
- 导出与归档可通过 `hyapress.enabled = false` 关闭；管理后台配置页提供「HyaPress 导出」卡片

### 动态字段更新

表单平台增删/修改题目后，无需手动逐项修改映射：

```bash
# 拉取当前平台最新字段，自动重新匹配并保存字段映射（立即生效）
curl -X POST http://localhost:5000/api/config/fields/sync

# 指定平台
curl -X POST http://localhost:5000/api/config/fields/sync \
     -H "Content-Type: application/json" \
     -d '{"platform": "tally"}'
```

- 某角色没有匹配建议时保留原值，不会误清空手动配置
- 管理后台「表单字段同步」卡片提供「一键同步」按钮

### 配置热更新

修改配置后无需重启服务，调用 API 即可生效：

```bash
# 1. 修改 config.json
vim config.json

# 2. 热更新配置
curl -X POST http://localhost:5000/api/config/reload
```

**支持热更新的配置：**
- `tduck.api_key` - tduck API 密钥
- `wjx.api_key` - 问卷星开放平台 ApiKey
- `tally.api_key` - Tally API Key
- `halo.api_token` - Halo API Token
- `tduck.field_ids.*` - tduck 表单字段映射（含 category/attachment）
- `wjx.field_ids.*` - 问卷星题目映射（含 category/attachment）
- `tally.field_ids.*` - Tally 字段映射（含 category/attachment）
- `review.*` - 审核配置
- `content_filter.*` - 内容过滤配置
- `attachment.*` - 附件下载配置（enabled/save_dir/max_size_mb/timeout）
- `hyapress.enabled` / `hyapress.base_dir` - HyaPress 归档与导出配置

**不支持热更新（需重启）：**
- `database.path` - 数据库路径
- `app.host` / `app.port` - 服务地址和端口


## API 接口

### 投稿管理

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/posts` | GET | 获取投稿列表（支持分页、状态筛选） |
| `/api/posts/<id>` | GET | 获取单条投稿详情 |
| `/api/posts/<id>/reject` | POST | 拒绝投稿 |
| `/api/posts/<id>/delete` | POST | 删除投稿（含本地附件清理） |
| `/api/posts/batch-reject` | POST | 批量拒绝投稿 |
| `/api/posts/batch-delete` | POST | 批量删除投稿（含本地附件清理） |
| `/api/posts/attachment/archive-list` | GET | 压缩包附件内容预览（zip / tar 系） |
| `/api/posts/sync-to-halo` | POST | 同步到 Halo（需启用 halo.enabled） |
| `/api/posts/create` | POST | 手动创建投稿（测试用） |

### tduck 相关

| 接口 | 方法 | 说明 |
|------|------|------|
| `/webhook/tduck` | POST | 接收 tduck Webhook |
| `/api/tduck/sync` | POST | 手动同步 tduck 历史数据 |
| `/api/tduck/fields` | GET | 获取表单字段定义 |

### 问卷星相关

| 接口 | 方法 | 说明 |
|------|------|------|
| `/webhook/wjx` | POST | 接收问卷星数据推送 |
| `/api/wjx/sync` | POST | 手动同步问卷星历史答卷 |
| `/api/wjx/fields` | GET | 获取问卷题目定义 |

### Tally 相关

| 接口 | 方法 | 说明 |
|------|------|------|
| `/webhook/tally` | POST | 接收 Tally Webhook 推送 |
| `/api/tally/sync` | POST | 手动同步 Tally 历史答卷 |
| `/api/tally/fields` | GET | 获取 Tally 表单字段定义 |

### HyaPress 相关

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/hyapress/export` | POST | 导出投稿为 .md 到 `HyaPress/OutPut/<周>/` |
| `/api/hyapress/info` | GET | 获取 HyaPress 目录信息（路径/周文件夹/计数/栏目字母映射） |

### 定时任务

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/scheduler/status` | GET | 查看定时任务状态 |
| `/api/scheduler/run` | POST | 手动触发一次同步 |

### 配置管理

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/config/reload` | POST | 热更新配置（无需重启） |
| `/api/config/info` | GET | 查看当前配置 |
| `/api/config/fields` | GET | 获取字段定义与映射建议（含栏目选项与 ABCD 对应） |
| `/api/config/fields/sync` | POST | 动态字段更新：拉取最新字段，自动更新映射与栏目 ABCD 对应 |

### 测试接口

| 接口 | 方法 | 说明 |
|------|------|------|
| `/health` | GET | 健康检查 |
| `/test/halo` | GET | 测试 Halo 连接 |
| `/test/halo/categories` | GET | 获取 Halo 分类列表 |
| `/test/halo/tags` | GET | 获取 Halo 标签列表 |
| `/test/tduck` | GET | 测试 tduck API 连接 |
| `/test/wjx` | GET | 测试问卷星开放平台 API 连接 |
| `/test/tally` | GET | 测试 Tally API 连接 |


## 投稿状态

| 状态 | 说明 |
|------|------|
| `pending` | 待同步 |
| `synced` | 已同步到 Halo |
| `rejected` | 已拒绝 |


## 同步到 Halo

> **注意**：需先在 `config.json` 中设置 `halo.enabled = true`

### 方式一：每条投稿创建一篇新文章

```bash
POST /api/posts/sync-to-halo
Content-Type: application/json

{
    "mode": "new"
}
```

### 方式二：合并多条投稿到一篇文章

```bash
POST /api/posts/sync-to-halo
Content-Type: application/json

{
    "mode": "append"
}
```

### 指定投稿 ID 同步

```bash
POST /api/posts/sync-to-halo
Content-Type: application/json

{
    "post_ids": [1, 2, 3],
    "mode": "new"
}
```


## tduck 表单配置

### 1. 获取 API Key

在 tduck 后台 → 对应表单 → 发布 → 数据推送 中获取 API Key。

### 2. 获取字段 ID

启动服务后访问：
```
GET http://localhost:5000/api/tduck/fields
```

返回示例：
```json
{
    "status": "success",
    "fields": [
        {"value": "input1779702655117", "label": "班级", "type": "INPUT"},
        {"value": "input1779702656732", "label": "姓名", "type": "INPUT"},
        {"value": "textarea1779702658038", "label": "投稿内容", "type": "TEXTAREA"}
    ]
}
```

将字段 ID 填入 `config.json`：
```json
{
    "tduck": {
        "field_ids": {
            "class": "input1779702655117",
            "name": "input1779702656732",
            "content": "textarea1779702658038"
        }
    }
}
```


## 问卷星表单配置

> **注意**：问卷星开放平台（OpenAPI）需要相应权限（ApiKey 通常需企业版或联系客服开通）。
> 数据推送（Webhook）不需要 API 权限，在问卷设置中配置推送地址即可。

### 1. 获取问卷 ID

问卷 ID（`activity`）在问卷星编辑页或发布链接的 URL 中，例如：
```
https://www.wjx.cn/vm/5657754.aspx   →  activity = "5657754"
```

### 2. 获取题目编号

启动服务后访问：
```
GET http://localhost:5000/api/wjx/fields
```

返回问卷的题目列表，问卷星推送数据的题目标识为 `q1, q2, ...`（按题目顺序编号）。
也可以直接用测试接口确认 API 连通：
```
GET http://localhost:5000/test/wjx
```

### 3. 配置字段映射

将题目编号填入 `config.json`：
```json
{
    "wjx": {
        "activity": "5657754",
        "field_ids": {
            "class": "q1",      // 班级题目
            "name": "q2",       // 姓名题目
            "content": "q3"     // 投稿内容题目
        }
    }
}
```

### 4. 配置数据推送（Webhook，无需 API 权限）

在问卷星后台 → 问卷设置 → 数据推送中，配置推送地址：
```
http://your-server:5000/webhook/wjx
```
Method: POST，Content-Type: application/json。

推送数据示例：
```json
{
    "activity": "5657754",
    "joinid": "101812480275",
    "submittime": "2026-03-14 00:14:05",
    "q1": "高一十三班",
    "q2": "小明",
    "q3": "我喜欢小红"
}
```

### 5. 手动同步历史答卷

如需首次迁移或补同步历史答卷（需要 OpenAPI 权限）：
```bash
curl -X POST http://localhost:5000/api/wjx/sync
```

去重规则：按答卷编号（`joinid`）去重；答卷编号缺失时按（问卷 ID + 提交时间 + 内容）组合去重。


## Tally 表单配置

### 1. 获取 API Key

在 Tally 后台 → Settings → API 中生成 API Key（需要 Pro 版或相应权限）。

### 2. 获取表单 ID

表单 ID 在表单链接的 URL 中，例如：
```
https://tally.so/r/mXy3Z1   →   form_id = "mXy3Z1"
```

### 3. 配置字段映射

> **注意**：Tally API 升级后题目 ID 为**随机短 ID**（如 `EKOE2N`），
> 不再是 `question_1, question_2, ...` 这类顺序编号，且每份表单各不相同。

启动服务后访问 `GET http://localhost:5000/api/tally/fields` 查看实际题目 ID，然后填入 `config.json`：
```json
{
    "tally": {
        "form_id": "mXy3Z1",
        "field_ids": {
            "class": "EKOE2N",    // 班级题目 ID
            "name": "JxP9Mq",     // 姓名题目 ID
            "content": "Zq3KwL"   // 投稿内容题目 ID
        }
    }
}
```

也可以在管理后台「字段映射」卡片中为 Tally 自动匹配并保存映射（无需手改 config.json）。

### 4. 配置 Webhook 推送（无需 API 权限）

在 Tally 表单 → Settings → Integrations → Webhooks 中配置推送地址：
```
http://your-server:5000/webhook/tally
```
Method: POST，Content-Type: application/json。

推送数据示例：
```json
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
```

### 5. 手动同步历史答卷

如需首次迁移或补同步历史答卷（需要 API Key 权限）：
```bash
curl -X POST http://localhost:5000/api/tally/sync
```

去重规则：按答卷编号（`tally_response_id`）去重；答卷编号缺失时按（表单 ID + 提交时间 + 内容）组合去重。


## 开发指南

### 修改业务逻辑

所有业务代码都在 `src/hooks/` 目录下：

| 文件 | 功能 | 修改时机 |
|------|------|----------|
| `questionnaire_parser.py` | 解析 tduck 表单数据 | 表单字段有变化时 |
| `wjx_parser.py` | 解析问卷星数据 | 问卷题目有变化时 |
| `tally_parser.py` | 解析 Tally 数据 | Tally 表单题目有变化时 |
| `content_filter.py` | 敏感词过滤 | 需要调整审核规则时 |

### 添加敏感词

修改 `src/hooks/content_filter.py`：

```python
SENSITIVE_WORDS = [
    "敏感词1",
    "敏感词2",
]
```


## 部署指南（运维组）

### 使用 Docker Compose

```bash
# 1. 克隆项目
git clone <仓库地址>
cd campus-wall-sync

# 2. 配置生产环境
cp config.json.example config.json
# 编辑 config.json 填写生产配置

# 3. 启动服务
docker-compose up -d

# 4. 查看日志
docker-compose logs -f
```

### 数据持久化

数据库文件存储在 `data/campus_wall.db`，已通过 Docker Volume 持久化。


## 数据库结构

### posts 表

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| title | VARCHAR(255) | 投稿标题 |
| content | TEXT | 投稿内容 |
| category | VARCHAR(50) | 投稿栏目（如 表白墙/失物招领） |
| attachments | JSON | 附件列表 [{name, path, url, size}] |
| class_name | VARCHAR(50) | 班级 |
| user_name | VARCHAR(50) | 姓名 |
| wx_nickname | VARCHAR(100) | 微信昵称 |
| source | VARCHAR(20) | 来源平台（tduck/wjx/tally） |
| status | VARCHAR(20) | 状态 |
| tduck_id | INTEGER | tduck 记录 ID |
| wjx_activity | VARCHAR(50) | 问卷星问卷 ID |
| wjx_joinid | VARCHAR(50) | 问卷星答卷编号（去重键） |
| tally_form_id | VARCHAR(50) | Tally 表单 ID |
| tally_response_id | VARCHAR(100) | Tally 答卷编号（去重键） |
| halo_post_id | VARCHAR(50) | Halo 文章 ID |
| raw_data | JSON | 原始数据 |
| created_at | DATETIME | 创建时间 |


## License

MIT License
