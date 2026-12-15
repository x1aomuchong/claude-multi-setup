# claude-multi

把 Claude Code 包装成支持**多个 API 端点 / 多种协议 / 多模型切换**的版本：

- `claude` 命令本身会被包装，启动时自动走本地路由 `127.0.0.1:17890`
- 会话内输入 `/model` 可以在 4 个预设槽位 + 当前模型之间跨端点切换
- 支持三种上游协议：
  - `anthropic`：Anthropic Messages API（原样转发）
  - `openai-chat`：OpenAI Chat Completions（`/chat/completions`）
  - `openai-responses`：OpenAI Responses API（`/responses`）
- 端点与模型集中配置在 `~/.claude/providers.json`（600 权限）
- API Key 只保存在本机 `providers.json` 中，不会出现在命令行参数或日志里
- 自动读取 `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY`

## 协议与能力

| 能力 | anthropic | openai-chat | openai-responses |
| --- | --- | --- | --- |
| 文本对话 / system prompt | 原样转发 | ✅ | ✅ |
| 流式 SSE 输出 | 原样转发 | ✅ | ✅ |
| 工具调用（tools / tool_choice / tool_result 多轮） | ✅ | ✅ | ✅ |
| 图片输入（base64 / URL） | 原样转发 | ✅ | ✅ |
| 推理内容显示为 thinking 块 | 原样转发 | ✅（`reasoning_content` / `reasoning`） | ✅（reasoning summary） |
| usage / cache token 统计 | 原样转发 | ✅ | ✅ |
| 非流式请求 | 原样转发 | ✅ | ✅ |
| `/v1/messages/count_tokens` | 转发上游 | 本地估算 | 本地估算 |

说明：

- 只支持 Anthropic Messages 协议或 OpenAI 兼容协议的端点；AWS Bedrock / Vertex 原生签名协议暂不直接支持（可通过对应的 Anthropic 兼容代理接入）。
- OpenAI 协议的 `base_url` 一般写到版本路径（如 `https://api.openai.com/v1`、`https://api.deepseek.com/v1`、`https://open.bigmodel.cn/api/paas/v4`）。若 `base_url` 只有域名，会自动补 `/v1/chat/completions` 或 `/v1/responses`。
- 不同厂商对 `stream_options`、`max_tokens` / `max_completion_tokens`、`reasoning_effort` 的兼容性不同，可通过端点配置项或 `cm add` 参数调整。

## 内置端点模板

`cm templates` 可查看全部模板（47 个），支持按协议或名称过滤：`cm templates openai-chat`。

- **Anthropic Messages**：`deepseek`、`kimi`、`glm`、`zai`、`minimax`、`minimax-cn`、`qwen`、`mimo`、`opencode-go`、`opencode-zen`、`anthropic`、`openrouter`、`volcengine`、`volcengine-coding`、`stepfun`
- **OpenAI Chat Completions**：`deepseek-openai`、`kimi-openai`、`kimi-code`、`glm-openai`、`zai-openai`、`qwen-openai`、`qwen-intl`、`qwen-coding-plan`、`tencent-tokenhub`、`tencent-tokenhub-intl`、`siliconflow`、`opencode-go-chat`、`opencode-zen-chat`、`openai-chat`、`openrouter-chat`、`gemini`、`groq`、`mistral`、`together`、`fireworks`、`deepinfra`、`cerebras`、`nebius`、`ollama`、`lmstudio`、`vllm`、`llamacpp`、`azure`
- **OpenAI Responses**：`openai`、`xai`、`opencode-go-responses`、`opencode-zen-responses`

模板的模型列表只是起点，可随时用 `cm add --model` 或直接编辑 `providers.json`。

## 前置条件

- Linux / WSL / macOS
- 已安装 Claude Code（`claude` 命令可用）
- Python 3.8+（只用标准库，无需 pip 安装依赖）

## 安装

### 方式 A：压缩包

```bash
tar xzf claude-multi-setup.tar.gz
cd claude-multi-setup
./install.sh
```

### 方式 B：单文件安装脚本

```bash
bash claude-multi-install.sh
```

### 安装时配置 API Key

安装包**不包含 API Key**。安装脚本按以下优先级处理配置：

1. 目标机器已有 `~/.claude/providers.json`：保留原配置，不覆盖
2. 指定了 `--providers FILE`：导入该配置文件
3. 指定了 `--key KEY`（或环境变量 `CC_API_KEY` / `DEEPSEEK_API_KEY`）：按模板生成新配置
4. 目标机器原有 `~/.claude/settings.json` 里含旧的 `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN/API_KEY`：自动迁移为 `providers.json`，并清理旧环境变量（会先备份 settings.json）
5. 交互式终端：提示输入 API Key（默认按 DeepSeek 配置，回车可跳过）
6. 以上都没有：写入不含密钥的示例配置，之后用 `cm add` 补充

常用选项：

```bash
./install.sh                                       # 交互式
./install.sh --key sk-xxxx                         # 配置 DeepSeek
./install.sh --provider kimi --key sk-xxxx         # 用模板配置 Kimi（Anthropic 协议）
./install.sh --provider openai --key sk-xxxx       # 用模板配置 OpenAI（Responses 协议）
./install.sh --provider openai-chat --key sk-xxxx  # OpenAI Chat Completions
./install.sh --providers /path/to/providers.json   # 导入完整配置
./install.sh --protocol openai-chat --base-url https://example.com/v1 --key sk-xxxx --model my-model
./install.sh --help
```

## 安装后的使用

```bash
claude                        # 启动 Claude Code（自动走多端点路由）
# 会话内输入 /model 切换快捷槽位
claude --model deepseek:deepseek-v4-pro
cm deepseek:deepseek-v4-pro -c

cm list                       # 查看端点、协议、模型与 /model 槽位
cm pick                       # 交互式选择模型后启动
cm templates                  # 查看/筛选内置模板
cm add kimi --key sk-xxxx     # 添加端点（自动带入模板模型与协议）
cm slot fable kimi:kimi-k3.1-pro   # 设置 /model 菜单槽位
cm test kimi:kimi-k3.1-pro    # 测试端点连通性
cm router status|stop|restart # 管理本地路由进程
cm help                       # 完整帮助
```

`cm` 是 `claude-multi` 的短命令，二者等价。

> 兼容说明：旧版本曾使用 `cc` 作为命令名，会遮蔽系统 C 编译器 `/usr/bin/cc`；当前版本命令为 `claude-multi` / `cm`，安装脚本也会自动移除指向 `claude-multi/cc.py` 的旧 `~/.local/bin/cc` 链接。

### 添加端点的例子

```bash
# 使用内置模板
cm add openai --key sk-xxxx
cm add deepseek-openai --key sk-xxxx
cm add xai --key sk-xxxx
cm add siliconflow --key sk-xxxx

# 自定义 OpenAI 兼容端点
cm add myapi --protocol openai-chat \
  --base-url https://example.com/v1 --key sk-xxxx \
  --model my-model --model other-model

# 本地服务（无需 API Key）
cm add ollama --model qwen3-coder
cm add vllm --model my-local-model
cm add lmstudio --model my-local-model

# Azure OpenAI（api-key 请求头）
cm add azure --base-url https://RESOURCE.openai.azure.com/openai/v1 \
  --auth api-key --key xxxx --model my-deployment

# 高级选项
cm add myapi --protocol openai-chat --base-url https://example.com/v1 --key sk-xxxx \
  --model my-model --max-tokens-field max_completion_tokens \
  --map-effort --no-thinking --extra-json '{"top_k": 20}'
```

添加后本地路由会自动热加载，无需重启；用 `cm test <route>` 验证。

### 端点配置参考（`~/.claude/providers.json`）

```json
{
  "default": "myapi:my-model",
  "router_port": 17890,
  "providers": {
    "myapi": {
      "name": "My API",
      "protocol": "openai-chat",
      "base_url": "https://example.com/v1",
      "api_key": "sk-...",
      "auth_type": "bearer",
      "models": {
        "my-model": { "model": "actual-upstream-model", "label": "显示名" }
      }
    }
  }
}
```

可用字段：

- `protocol`：`anthropic`（默认）/ `openai-chat` / `openai-responses`
- `auth_type`：`bearer`（默认）/ `x-api-key` / `api-key`（Azure 风格 `api-key` 头）/ `both` / `header`（配合 `auth_header`、`auth_prefix`）/ `none`
- `headers`：额外请求头对象
- `max_tokens_field`：OpenAI Chat 中 max_tokens 字段名，默认 `max_tokens`，可改成 `max_completion_tokens`
- `stream_options`：OpenAI Chat 流式请求是否发送 `stream_options.include_usage`，默认 `true`
- `map_effort`：是否把 Claude Code 的 effort（`output_config.effort`）映射为 `reasoning_effort` / `reasoning.effort`
- `reasoning_effort`：固定发送的 reasoning effort（覆盖映射）
- `emit_thinking`：是否把上游 `reasoning_content` / reasoning summary 转成 Anthropic thinking 块，默认 `true`
- `extra_body`：合并进上游请求体的额外字段（如厂商特有参数）
- `store`：OpenAI Responses 的 `store` 字段，默认 `false`
- `timeout`：上游超时秒数，默认 900
- `models.<key>.context`：例如 `"1m"`，用于让 Claude Code 以 1M 上下文模式处理该模型

### 模型路由别名

路由格式为 `<provider>:<model-key>`，例如：

- `deepseek:deepseek-flash`
- `deepseek:deepseek-v4-pro`
- `kimi:kimi-k3.1-pro`
- `openai:gpt-6-astra`

在会话内 `/model` 菜单中，槽位顺序为：`Default`（opus 槽位）、`opus`、`fable`、`sonnet`、`haiku`。用 `cm list` 查看实际映射。

## 安装内容

- `~/.local/share/claude-multi/cc.py`：主程序 + 本地路由 + 协议转换
- `~/.local/bin/claude`：包装脚本（调用 `cc.py --as-claude`）
- `~/.local/bin/claude-real`：原始 Claude Code 二进制的符号链接/备份
- `~/.local/bin/claude-multi`、`~/.local/bin/cm`：管理命令
- `~/.claude/providers.json`：端点配置（600 权限）
- `~/.claude/settings.json`：移除旧的端点环境变量（保留其它设置；修改前备份到 `~/.claude/backups/`）
- `~/.claude/cc-router.token`：本地路由认证 token（600 权限）
- `~/.claude/logs/cc-router.log`：路由日志（只记录模型/路由/协议/耗时，不记录对话内容和密钥）
- 如 `~/.local/bin` 不在 PATH 中，会向 `~/.bashrc` / `~/.zshrc` / `~/.profile` 添加一个 PATH 配置块

## 测试

协议转换的本地 mock 测试（无需联网、无需 API Key）：

```bash
python3 tests/test_protocols.py
```

## 卸载

```bash
bash ~/.local/share/claude-multi/uninstall.sh
```

卸载会停止本地路由、移除命令链接和程序、把 `claude-real` 恢复为 `claude`；配置、备份和日志会保留，需要时可手动删除。

## 从源码构建发布产物

```bash
./build.sh
# 生成:
#   dist/claude-multi-setup.tar.gz
#   dist/claude-multi-install.sh
```

## 排查

- 路由状态：`cm router status`，日志：`~/.claude/logs/cc-router.log`（含 `proto=openai-chat` 等协议标记）
- 绕过包装直接运行原始 Claude Code：`CC_BYPASS=1 claude ...` 或 `~/.local/bin/claude-real`
- 找不到真实 claude 时可指定：`CC_CLAUDE_BIN=/path/to/claude claude ...`
- 端口冲突：修改 `providers.json` 中的 `router_port`，或设置环境变量 `CC_ROUTER_PORT`
- 修改 `providers.json` 后路由会自动热加载，无需重启；升级 `cc.py` 后执行 `cm router restart`
