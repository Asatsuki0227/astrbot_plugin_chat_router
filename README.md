# astrbot_plugin_chat_router

仓库：https://github.com/Asatsuki0227/astrbot_plugin_chat_router

按平台、私聊/群聊、发送者、群号分流 AstrBot 会话，自动切换人格与提供商/模型。

- 规则按顺序匹配，第一条命中的生效；
- 未命中的会话保持 AstrBot 原有配置；
- 人格和模型按会话生效，私聊和群聊各自独立；
- 默认不带任何规则，具体人格 ID、用户 ID、群号、提供商 ID 都由使用者在插件配置里填写。

## 文件说明

```
astrbot_plugin_chat_router/
├── main.py               # 插件入口：on_waiting_llm_request 分流 + on_llm_request 兜底
├── router.py             # 纯规则匹配逻辑，不依赖 AstrBot
├── _conf_schema.json     # WebUI 配置表单
├── metadata.yaml
├── personas/
│   └── README.md         # 本地人格文件目录说明（人格文件不进仓库）
└── tests/
    └── test_chat_router.py  # stub 模拟 AstrBot 的单元测试
```

## 安装

1. 把整个 `astrbot_plugin_chat_router` 文件夹复制到 AstrBot 的 `data/plugins/` 下：

   ```
   <AstrBot 根目录>/data/plugins/astrbot_plugin_chat_router/
   ```

   如果是 Docker，把文件夹放进挂载出来的 `data/plugins` 目录。

2. 重启 AstrBot，或在 WebUI → 插件页面重载插件。
3. 打开插件配置，确认 `enabled=true`，然后在 `routes` 里添加自己的分流规则。

## 配置字段

`routes` 是一个可重复的规则列表，按顺序匹配，第一条命中的生效：

| 字段 | 说明 |
| --- | --- |
| `name` | 规则名，只用于展示和日志 |
| `platforms` | 平台实例 ID 或适配器名，如 `my-qq`、`aiocqhttp`，逗号分隔；空=不限 |
| `chat_type` | `any` / `private` / `group` |
| `user_ids` | 发送者 ID，逗号或空格分隔；空=不限 |
| `group_ids` | 群号，仅在群聊生效；空=不限 |
| `admin_only` | 是否只允许 AstrBot 管理员触发 |
| `persona_id` | 切换到的 AstrBot 人格 ID；空=不改 |
| `provider_id` | 切换到的 AstrBot 提供商 ID；空=不改 |
| `model` | 可选模型名；填了会覆盖提供商默认模型，只填 model 则覆盖当前提供商模型 |

### 示例：私聊使用独立人设

先在 AstrBot 人格页面创建一个人格，记下人格 ID，然后加一条规则：

| 字段 | 值 |
| --- | --- |
| `name` | 私聊人格 |
| `platforms` | 留空 |
| `chat_type` | `private` |
| `user_ids` | 留空（全部私聊）或填指定用户 ID |
| `persona_id` | 你创建的人格 ID |
| `provider_id` / `model` | 留空，或按需填写 |

### 示例：指定群聊使用独立模型

| 字段 | 值 |
| --- | --- |
| `name` | 群聊独立模型 |
| `chat_type` | `group` |
| `group_ids` | 目标群号 |
| `persona_id` | 可选 |
| `provider_id` | AstrBot 提供商 ID |
| `model` | 可选，模型名 |

## 本地人格文件（不进仓库）

`personas/` 目录用于放本地提示词文件，文件名对应人格 ID：

```
personas/<人格ID>.md
```

开启 `auto_create_persona` 后，规则里的人格 ID 不存在时会读取对应文件并调用 `persona_manager.create_persona()` 创建人格；已存在的人格不会被覆盖。

`.gitignore` 已忽略 `personas/*.md` 和 `personas/*.txt`，个人人设文件留在本机即可。也可以直接在 AstrBot WebUI 里创建人格，两种方式二选一。

## 实现原理

1. `@filter.on_waiting_llm_request()` 在 AstrBot 选择提供商、构建人格之前触发。
2. 插件根据事件构造 `RouteEvent`（平台 ID/名称、私聊/群聊、发送者、群号、是否管理员），用 `router.match_route()` 找到规则。
3. 设置 `event.set_extra("selected_provider", ...)` 和 `event.set_extra("selected_model", ...)`，AstrBot 4.x 原生支持这两个 extra。
4. 调用 `conversation_manager.update_conversation(..., persona_id=...)` 写入当前对话的人格；AstrBot 4.25 ~ 4.28 还会额外写入该会话的 `session_service_config.persona_id`，因为这些版本里它的优先级高于对话人格。4.30+ 的 session overrides 由 `update_conversation` 自己处理。
5. `@filter.on_llm_request()` 做兜底：如果最终 `req.system_prompt` 里没有目标人格的提示词，就替换或补入目标人格提示词。

## 说明

- 人格和模型按会话生效：私聊 UMO 和群聊 UMO 不同，互不影响。切换后人格会保存在该会话里。
- 记忆隔离由 AstrBot 按 UMO 管理。
- 兼容目标：AstrBot 4.25+（开发时对照了 4.25.2、4.28.0 与当前 master 的相关接口）。

## 测试

在插件目录下运行：

```
python -m unittest discover -s tests -p "test_chat_router.py" -v
```

测试用 stub 模拟 AstrBot，覆盖规则匹配、平台/群号匹配、管理员限制、提供商/模型切换、未知提供商跳过、人格自动创建和提示词兜底注入。
