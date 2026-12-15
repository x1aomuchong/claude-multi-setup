# claude-multi 安装包

把 Claude Code 包装成支持「多个 Anthropic Messages 兼容 API 端点 / 多模型切换」的版本：

- `claude` 命令本身会被包装，启动时自动走本地路由 `127.0.0.1:17890`
- 会话内输入 `/model` 可以在 4 个预设槽位 + 当前模型之间跨端点切换
- 端点与模型集中配置在 `~/.claude/providers.json`（600 权限）
- API Key 只保存在本机 `providers.json` 中，不会出现在命令行参数或日志里
- 自动读取 `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY`

> 仅支持 Anthropic Messages 协议兼容的端点（DeepSeek、Kimi、智谱 GLM、MiniMax、Qwen、MiMo、OpenCode、Anthropic、OpenRouter 等）。OpenAI-only 端点需要额外的协议转换层。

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
./install.sh --provider kimi --key sk-xxxx         # 用内置模板配置 Kimi
./install.sh --providers /path/to/providers.json   # 导入完整配置
./install.sh --base-url https://example.com/anthropic --key sk-xxxx --model my-model
./install.sh --help
```

内置模板：`cm templates` 可查看（deepseek、kimi、glm、zai、minimax、qwen、mimo、opencode-go、opencode-zen、anthropic、openrouter）。

## 安装后的使用

```bash
claude                        # 启动 Claude Code（自动走多端点路由）
# 会话内输入 /model 切换快捷槽位
claude --model deepseek:deepseek-v4-pro
cm deepseek:deepseek-v4-pro -c

cm list                       # 查看端点、模型与 /model 槽位
cm pick                       # 交互式选择模型后启动
cm add kimi --key sk-xxxx     # 添加端点（自动带入模板模型）
cm slot fable kimi:kimi-k3.1-pro   # 设置 /model 菜单槽位
cm test kimi:kimi-k3.1-pro    # 测试端点连通性
cm router status|stop|restart # 管理本地路由进程
cm help                       # 完整帮助
```

`cm` 是 `claude-multi` 的短命令，二者等价。

> 兼容说明：旧版本曾使用 `cc` 作为命令名，会遮蔽系统 C 编译器 `/usr/bin/cc`；当前版本命令为 `claude-multi` / `cm`，安装脚本也会自动移除指向 `claude-multi/cc.py` 的旧 `~/.local/bin/cc` 链接。

### 模型路由别名

路由格式为 `<provider>:<model-key>`，例如：

- `deepseek:deepseek-flash`
- `deepseek:deepseek-v4-pro`
- `kimi:kimi-k3.1-pro`

在会话内 `/model` 菜单中，槽位顺序为：`Default`（opus 槽位）、`opus`、`fable`、`sonnet`、`haiku`。用 `cm list` 查看实际映射。

## 安装内容

- `~/.local/share/claude-multi/cc.py`：主程序 + 本地路由
- `~/.local/bin/claude`：包装脚本（调用 `cc.py --as-claude`）
- `~/.local/bin/claude-real`：原始 Claude Code 二进制的符号链接/备份
- `~/.local/bin/claude-multi`、`~/.local/bin/cm`：管理命令
- `~/.claude/providers.json`：端点配置（600 权限）
- `~/.claude/settings.json`：移除旧的端点环境变量（保留其它设置；修改前备份到 `~/.claude/backups/`）
- `~/.claude/cc-router.token`：本地路由认证 token（600 权限）
- `~/.claude/logs/cc-router.log`：路由日志（只记录模型/路由/耗时，不记录对话内容和密钥）
- 如 `~/.local/bin` 不在 PATH 中，会向 `~/.bashrc` / `~/.zshrc` / `~/.profile` 添加一个 PATH 配置块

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

- 路由状态：`cm router status`，日志：`~/.claude/logs/cc-router.log`
- 绕过包装直接运行原始 Claude Code：`CC_BYPASS=1 claude ...` 或 `~/.local/bin/claude-real`
- 找不到真实 claude 时可指定：`CC_CLAUDE_BIN=/path/to/claude claude ...`
- 端口冲突：修改 `providers.json` 中的 `router_port`，或设置环境变量 `CC_ROUTER_PORT`
- 修改 `providers.json` 后路由会自动热加载，无需重启；升级 `cc.py` 后执行 `cm router restart`
