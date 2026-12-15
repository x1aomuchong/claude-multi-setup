#!/usr/bin/env bash
# claude-multi installer
# 将 Claude Code 包装为「多 API 端点 / 多模型切换」模式
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${HOME:?HOME 未设置}"
CLAUDE_MULTI_DIR="$HOME_DIR/.local/share/claude-multi"
BIN_DIR="$HOME_DIR/.local/bin"
WRAPPER="$BIN_DIR/claude"
BACKUP_BIN="$BIN_DIR/claude-real"
CONFIG_DIR="$HOME_DIR/.claude"
PROVIDERS="$CONFIG_DIR/providers.json"
SETTINGS="$CONFIG_DIR/settings.json"

SRC_CC="$SCRIPT_DIR/cc.py"
SRC_UNINSTALL="$SCRIPT_DIR/uninstall.sh"
EXAMPLE="$SCRIPT_DIR/providers.example.json"

PYTHON_BIN="${PYTHON:-python3}"

PROVIDER="${CC_PROVIDER:-}"
PROTOCOL="${CC_PROTOCOL:-}"
BASE_URL="${CC_BASE_URL:-}"
API_KEY="${CC_API_KEY:-${DEEPSEEK_API_KEY:-}}"
AUTH="${CC_AUTH:-}"
MODEL="${CC_MODEL:-}"
IMPORT_PROVIDERS=""

info() { printf '  [ok] %s\n' "$*"; }
warn() { printf '  [warn] %s\n' "$*" >&2; }
die() { printf '\n错误: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
用法: ./install.sh [选项]

选项:
  --providers FILE    导入现成的 providers.json（可含 API Key）
  --key KEY           配置 API Key（默认按 DeepSeek 端点生成配置；也可用环境变量 CC_API_KEY）
  --base-url URL      自定义端点地址（默认 https://api.deepseek.com/anthropic）
  --provider NAME     端点名称/模板名（cm templates 查看，如 deepseek、kimi、openai、glm-openai 等）
  --protocol TYPE     协议: anthropic / openai-chat / openai-responses（默认随模板或 anthropic）
  --auth TYPE         认证方式: bearer（默认）/ x-api-key / api-key / both / none
  --model SPEC        模型规格（可重复或用逗号分隔）: [key=]upstream[|显示名]
  -h, --help          显示本帮助

如果不指定 --key / --providers：
  * 若目标机器已有旧的 Claude Code 端点配置（settings.json 里的 ANTHROPIC_* 环境变量），会自动导入；
  * 否则在交互式终端里会提示输入 API Key；
  * 什么都跳过时会写入示例配置（不含密钥），之后可用 `cm add` 补充。

示例:
  ./install.sh
  ./install.sh --key sk-xxxx
  ./install.sh --providers /path/to/providers.json
  ./install.sh --provider kimi --key sk-xxxx
  ./install.sh --provider openai --key sk-xxxx
  ./install.sh --protocol openai-chat --base-url https://example.com/v1 --key sk-xxxx --model my-model
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --providers)
      [ $# -ge 2 ] || die "--providers 需要一个文件路径"
      IMPORT_PROVIDERS="$2"; shift 2 ;;
    --providers=*) IMPORT_PROVIDERS="${1#*=}"; shift ;;
    --key)
      [ $# -ge 2 ] || die "--key 需要一个值"
      API_KEY="$2"; shift 2 ;;
    --key=*) API_KEY="${1#*=}"; shift ;;
    --base-url)
      [ $# -ge 2 ] || die "--base-url 需要一个值"
      BASE_URL="$2"; shift 2 ;;
    --base-url=*) BASE_URL="${1#*=}"; shift ;;
    --provider)
      [ $# -ge 2 ] || die "--provider 需要一个值"
      PROVIDER="$2"; shift 2 ;;
    --provider=*) PROVIDER="${1#*=}"; shift ;;
    --protocol|--api)
      [ $# -ge 2 ] || die "--protocol 需要一个值"
      PROTOCOL="$2"; shift 2 ;;
    --protocol=*|--api=*) PROTOCOL="${1#*=}"; shift ;;
    --auth)
      [ $# -ge 2 ] || die "--auth 需要一个值"
      AUTH="$2"; shift 2 ;;
    --auth=*) AUTH="${1#*=}"; shift ;;
    --model)
      [ $# -ge 2 ] || die "--model 需要一个值"
      if [ -n "$MODEL" ]; then MODEL="$MODEL,$2"; else MODEL="$2"; fi
      shift 2 ;;
    --model=*)
      if [ -n "$MODEL" ]; then MODEL="$MODEL,${1#*=}"; else MODEL="${1#*=}"; fi
      shift ;;
    *) die "未知参数: $1（用 --help 查看用法）" ;;
  esac
done

if [ -n "$AUTH" ]; then
  case "$AUTH" in
    bearer|x-api-key|api-key|both|header|none) ;;
    *) die "--auth 必须是 bearer / x-api-key / api-key / both / header / none" ;;
  esac
fi
if [ -n "$PROTOCOL" ]; then
  case "$PROTOCOL" in
    anthropic|anthropic-messages|claude|openai-chat|openai-chat-completions|chat|openai|openai-responses|responses) ;;
    *) die "--protocol 必须是 anthropic / openai-chat / openai-responses" ;;
  esac
fi

echo "=== claude-multi 安装程序 ==="

# 0. 检查安装包文件与环境
for f in "$SRC_CC" "$SRC_UNINSTALL" "$EXAMPLE"; do
  [ -f "$f" ] || die "安装包缺少文件: $f"
done

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  die "找不到 python3。请先安装 Python 3（>= 3.8）后再运行本安装包。"
fi
"$PYTHON_BIN" - <<'PY' || die "需要 Python >= 3.8"
import sys
sys.exit(0 if sys.version_info >= (3, 8) else 1)
PY
info "Python: $("$PYTHON_BIN" --version 2>&1)"

if [ -n "$IMPORT_PROVIDERS" ] && [ ! -f "$IMPORT_PROVIDERS" ]; then
  die "找不到 --providers 指定的文件: $IMPORT_PROVIDERS"
fi

# 1. 寻找真实的 Claude Code 可执行文件
is_our_wrapper() {
  [ -f "$1" ] && grep -q "claude-multi wrapper" "$1" 2>/dev/null
}

REAL_CLAUDE="$("$PYTHON_BIN" - "$HOME_DIR" <<'PY'
import os, re, sys
from pathlib import Path

home = Path(sys.argv[1])
wrapper = home / ".local/bin/claude"

def is_ours(p):
    try:
        return p.is_file() and "claude-multi wrapper" in p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return False

# 已存在于 ~/.local/bin/claude 且不是我们的包装脚本：原始 claude
if wrapper.exists() and not is_ours(wrapper) and os.access(wrapper, os.X_OK):
    print(str(wrapper)); raise SystemExit(0)

# 之前安装留下的 claude-real
backup = home / ".local/bin/claude-real"
if backup.exists() and os.access(backup, os.X_OK):
    print(str(backup)); raise SystemExit(0)

# 原生安装：~/.local/share/claude/versions/<version>，取版本号最大者
vdir = home / ".local/share/claude/versions"
if vdir.is_dir():
    cands = []
    for p in vdir.iterdir():
        if p.is_file() and os.access(p, os.X_OK) and re.fullmatch(r"\d+(?:\.\d+)+", p.name):
            cands.append((tuple(int(x) for x in p.name.split(".")), str(p)))
    if cands:
        print(max(cands)[1]); raise SystemExit(0)

# PATH 中寻找（跳过 ~/.local/bin 和我们的包装脚本）
bin_real = os.path.realpath(home / ".local/bin")
for d in os.environ.get("PATH", "").split(os.pathsep):
    if not d:
        continue
    try:
        if os.path.realpath(d) == bin_real:
            continue
    except Exception:
        pass
    p = Path(d) / "claude"
    try:
        if p.exists() and os.access(p, os.X_OK) and not is_ours(p):
            print(str(p)); raise SystemExit(0)
    except OSError:
        pass

for cand in [
    home / ".npm-global/bin/claude",
    home / ".bun/bin/claude",
    Path("/usr/local/bin/claude"),
    Path("/opt/homebrew/bin/claude"),
    Path("/usr/bin/claude"),
]:
    try:
        if cand.exists() and os.access(cand, os.X_OK) and not is_ours(cand):
            print(str(cand)); raise SystemExit(0)
    except OSError:
        pass
PY
)"

if [ -z "$REAL_CLAUDE" ]; then
  die "没有找到已安装的 Claude Code（claude 命令）。请先安装 Claude Code，然后再运行本安装包。"
fi

mkdir -p "$CLAUDE_MULTI_DIR" "$BIN_DIR" "$CONFIG_DIR" "$CONFIG_DIR/backups" "$CONFIG_DIR/logs"

if [ -e "$WRAPPER" ] && ! is_our_wrapper "$WRAPPER"; then
  # 原来的 claude（可能是指向版本二进制的符号链接）保存在 claude-real
  if { [ -e "$BACKUP_BIN" ] || [ -L "$BACKUP_BIN" ]; } && [ ! "$WRAPPER" -ef "$BACKUP_BIN" ]; then
    cp -P "$BACKUP_BIN" "$BACKUP_BIN.bak.$(date +%s)" 2>/dev/null || true
  fi
  rm -f "$BACKUP_BIN"
  mv "$WRAPPER" "$BACKUP_BIN"
  info "已保存原始 claude -> $BACKUP_BIN"
elif [ ! -e "$BACKUP_BIN" ] && [ ! -L "$BACKUP_BIN" ]; then
  ln -s "$REAL_CLAUDE" "$BACKUP_BIN"
  info "已创建 $BACKUP_BIN -> $REAL_CLAUDE"
else
  info "保留已有的 $BACKUP_BIN"
fi

if [ ! -x "$BACKUP_BIN" ]; then
  die "真实的 claude 不可执行: $BACKUP_BIN （可能是失效的符号链接）"
fi
info "Claude Code: $REAL_CLAUDE"

# 2. 安装程序文件
cp "$SRC_CC" "$CLAUDE_MULTI_DIR/cc.py.tmp"
chmod 755 "$CLAUDE_MULTI_DIR/cc.py.tmp"
mv -f "$CLAUDE_MULTI_DIR/cc.py.tmp" "$CLAUDE_MULTI_DIR/cc.py"
cp "$EXAMPLE" "$CLAUDE_MULTI_DIR/providers.example.json"
chmod 644 "$CLAUDE_MULTI_DIR/providers.example.json"

SRC_UN_REAL="$("$PYTHON_BIN" -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$SRC_UNINSTALL")"
DST_UN_REAL="$("$PYTHON_BIN" -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$CLAUDE_MULTI_DIR/uninstall.sh")"
if [ "$SRC_UN_REAL" != "$DST_UN_REAL" ]; then
  cp "$SRC_UNINSTALL" "$CLAUDE_MULTI_DIR/uninstall.sh"
  chmod 755 "$CLAUDE_MULTI_DIR/uninstall.sh"
fi
info "程序已安装到 $CLAUDE_MULTI_DIR/cc.py"

# 3. 安装包装脚本与命令行入口
TMP_WRAPPER="$WRAPPER.tmp.$$"
cat > "$TMP_WRAPPER" <<EOF
#!/usr/bin/env bash
# claude-multi wrapper -> local multi-endpoint router
exec "$CLAUDE_MULTI_DIR/cc.py" --as-claude "\$@"
EOF
chmod 755 "$TMP_WRAPPER"
mv -f "$TMP_WRAPPER" "$WRAPPER"
info "已安装包装脚本: $WRAPPER"

# 旧版本曾把命令命名为 cc，会遮蔽系统 C 编译器 /usr/bin/cc，这里清理掉
if [ -L "$BIN_DIR/cc" ]; then
  cc_tgt="$(readlink "$BIN_DIR/cc" 2>/dev/null || true)"
  case "$cc_tgt" in
    *claude-multi/cc.py*)
      rm -f "$BIN_DIR/cc"
      info "已移除旧的 $BIN_DIR/cc（避免遮蔽系统 C 编译器 cc）"
      ;;
  esac
fi

for name in claude-multi cm; do
  dest="$BIN_DIR/$name"
  if [ -L "$dest" ] || [ ! -e "$dest" ]; then
    ln -sfn "$CLAUDE_MULTI_DIR/cc.py" "$dest"
    info "已创建命令: $dest"
  else
    warn "$dest 已存在且不是我们的链接，跳过创建 $name"
  fi
done

# 4. 交互式询问 API Key（仅当没有任何可导入配置时）
if [ -z "$IMPORT_PROVIDERS" ] && [ ! -e "$PROVIDERS" ] && [ -z "$API_KEY" ] && [ -t 0 ]; then
  NEED_PROMPT="$("$PYTHON_BIN" - "$SETTINGS" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    env = d.get("env") if isinstance(d, dict) else None
    env = env if isinstance(env, dict) else {}
    ok = bool(env.get("ANTHROPIC_BASE_URL") and (env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")))
    print("0" if ok else "1")
except Exception:
    print("1")
PY
)"
  if [ "$NEED_PROMPT" = "1" ]; then
    printf "\n未检测到可自动导入的 API 配置。\n请输入 API Key（默认按 DeepSeek 端点配置；直接回车跳过，稍后可运行 cm add 配置）: "
    if ! read -r -s API_KEY; then
      API_KEY=""
    fi
    printf '\n'
  fi
fi

# 5. 生成 / 迁移 / 保留配置文件
export INSTALL_SETTINGS="$SETTINGS"
export INSTALL_PROVIDERS="$PROVIDERS"
export INSTALL_EXAMPLE="$EXAMPLE"
export INSTALL_IMPORT_PROVIDERS="$IMPORT_PROVIDERS"
export INSTALL_KEY="$API_KEY"
export INSTALL_BASE_URL="$BASE_URL"
export INSTALL_PROVIDER="$PROVIDER"
export INSTALL_PROTOCOL="$PROTOCOL"
export INSTALL_AUTH="$AUTH"
export INSTALL_MODEL="$MODEL"
export INSTALL_CC_PATH="$CLAUDE_MULTI_DIR/cc.py"

"$PYTHON_BIN" - <<'PY'
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

settings_p = Path(os.environ["INSTALL_SETTINGS"])
providers_p = Path(os.environ["INSTALL_PROVIDERS"])
example_p = Path(os.environ["INSTALL_EXAMPLE"])
import_p = os.environ.get("INSTALL_IMPORT_PROVIDERS", "").strip()
key = os.environ.get("INSTALL_KEY", "").strip()
base_url_arg = os.environ.get("INSTALL_BASE_URL", "").strip()
provider_arg = os.environ.get("INSTALL_PROVIDER", "").strip()
protocol_arg = os.environ.get("INSTALL_PROTOCOL", "").strip().lower()
auth_arg = os.environ.get("INSTALL_AUTH", "").strip().lower()
model_arg = os.environ.get("INSTALL_MODEL", "").strip()
cc_path = os.environ.get("INSTALL_CC_PATH", "")

templates = {}
if cc_path and Path(cc_path).exists():
    try:
        spec = importlib.util.spec_from_file_location("cc_mod", cc_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        templates = getattr(mod, "TEMPLATES", {}) or {}
    except Exception as e:
        print(f"  [warn] 读取内置模板失败: {e}")

PROTOCOL_ALIASES = {
    "anthropic": "anthropic",
    "anthropic-messages": "anthropic",
    "claude": "anthropic",
    "openai": "openai-chat",
    "openai-chat": "openai-chat",
    "openai-chat-completions": "openai-chat",
    "chat": "openai-chat",
    "openai-responses": "openai-responses",
    "responses": "openai-responses",
}

def norm_protocol(value, default="anthropic"):
    if not value:
        return default
    key = str(value).strip().lower()
    if key not in PROTOCOL_ALIASES:
        raise SystemExit(f"未知 protocol: {value!r}")
    return PROTOCOL_ALIASES[key]

def copy_template_extras(prov, tpl):
    if not isinstance(tpl, dict):
        return prov
    for opt in (
        "headers", "timeout", "max_tokens_field", "stream_options", "extra_body",
        "emit_thinking", "map_effort", "reasoning_effort", "store",
        "auth_header", "auth_prefix",
    ):
        if opt in tpl:
            prov[opt] = tpl[opt]
    return prov

def write_private(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

def backup_settings():
    if not settings_p.exists():
        return None
    bdir = settings_p.parent / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = bdir / f"settings.json.pre-multi-{stamp}.bak"
    n = 1
    while dst.exists():
        dst = bdir / f"settings.json.pre-multi-{stamp}-{n}.bak"
        n += 1
    shutil.copy2(settings_p, dst)
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass
    return dst

def strip_provider_env():
    if not settings_p.exists():
        return
    try:
        d = json.loads(settings_p.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"  [warn] 读取 {settings_p} 失败，跳过清理旧环境变量: {e}")
        return
    if not isinstance(d, dict):
        return
    env = d.get("env")
    if not isinstance(env, dict):
        return
    removed = []
    for k in list(env.keys()):
        if k.startswith("ANTHROPIC_") or k in (
            "CLAUDE_CODE_SUBAGENT_MODEL",
            "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX",
            "CLAUDE_CODE_USE_FOUNDRY",
        ):
            env.pop(k, None)
            removed.append(k)
    if not removed:
        return
    bak = backup_settings()
    d["env"] = env
    write_private(settings_p, json.dumps(d, ensure_ascii=False, indent=2) + "\n")
    print(f"  已备份原 settings.json -> {bak}")
    print(f"  已从 settings.json 移除旧端点变量: {', '.join(sorted(removed))}")

def validate_providers(raw):
    if not isinstance(raw, dict):
        raise ValueError("顶层必须是 JSON 对象")
    provs = raw.get("providers")
    if not isinstance(provs, dict) or not provs:
        raise ValueError("缺少非空的 providers")
    for pid, p in provs.items():
        if not isinstance(p, dict):
            raise ValueError(f"provider {pid!r} 不是对象")
        if not p.get("base_url"):
            raise ValueError(f"provider {pid!r} 缺少 base_url")
        if not isinstance(p.get("models"), dict) or not p["models"]:
            raise ValueError(f"provider {pid!r} 缺少 models")
    return True

def detect_pid(base_url: str) -> str:
    host = (urlsplit(base_url).hostname or "").lower()
    mapping = [
        ("deepseek", "deepseek"),
        ("moonshot", "kimi"),
        ("kimi", "kimi"),
        ("bigmodel", "glm"),
        ("zhipu", "glm"),
        ("z.ai", "zai"),
        ("minimax", "minimax"),
        ("dashscope", "qwen"),
        ("aliyuncs", "qwen"),
        ("xiaomimimo", "mimo"),
        ("opencode", "opencode"),
        ("openrouter", "openrouter"),
        ("anthropic.com", "anthropic"),
    ]
    for needle, pid in mapping:
        if needle in host:
            return pid
    label = (host.split(".")[0] if host else "provider") or "provider"
    label = re.sub(r"[^A-Za-z0-9._-]", "-", label)
    if not re.match(r"[A-Za-z0-9]", label):
        label = "p-" + label
    return label

def sanitize_pid(pid: str) -> str:
    pid = re.sub(r"[^A-Za-z0-9._-]", "-", pid.strip())
    if not pid or not re.match(r"[A-Za-z0-9]", pid):
        pid = "p-" + (pid or "provider")
    return pid

def split_context_suffix(name: str):
    name = str(name).strip()
    m = re.search(r"\[([0-9]+(?:\.[0-9]+)?m)\]$", name)
    if m:
        return name[:m.start()], m.group(1)
    return name, None

def parse_model_spec(spec: str, desc: str = ""):
    label = None
    s = spec.strip()
    if "|" in s:
        s, label = s.split("|", 1)
    if "=" in s:
        k, up = s.split("=", 1)
        k, up = k.strip(), up.strip()
    else:
        k = up = s.strip()
    up_base, ctx = split_context_suffix(up)
    k_base, _ = split_context_suffix(k)
    key = k_base or up_base
    if not key or not up_base:
        raise ValueError(f"无效的模型规格: {spec!r}")
    entry = {
        "model": up_base,
        "label": label.strip() if label and label.strip() else key,
        "description": desc,
    }
    if ctx:
        entry["context"] = ctx
    return key, entry

def models_from_template(tpl):
    out = {}
    for item in tpl.get("models", []):
        if isinstance(item, str):
            k, up, label = item, item, item
        elif len(item) >= 3:
            k, up, label = item
        else:
            k, up = item[0], item[1]
            label = item[1]
        out[k] = {"model": up, "label": label, "description": tpl.get("name", "")}
    return out

def build_fresh_config(pid, base_url, api_key, auth_type, model_specs, display_name,
                       protocol="anthropic", tpl=None):
    models = {}
    for spec in model_specs:
        k, entry = parse_model_spec(spec, display_name)
        models[k] = entry
    if not models:
        raise ValueError("没有可用模型")
    keys = list(models.keys())
    first = keys[0]
    second = keys[1] if len(keys) > 1 else first
    prov = {
        "name": display_name,
        "protocol": protocol,
        "base_url": base_url,
        "api_key": api_key,
        "auth_type": auth_type,
        "models": models,
    }
    copy_template_extras(prov, tpl)
    return {
        "default": f"{pid}:{first}",
        "router_port": 17890,
        "providers": {pid: prov},
        "slots": {
            "opus": f"{pid}:{first}",
            "fable": f"{pid}:{second}",
            "sonnet": f"{pid}:{first}",
            "haiku": f"{pid}:{first}",
        },
        "subagent": f"{pid}:{first}",
    }

# ---- 情况 1：已有 providers.json，保留 ----
if providers_p.exists():
    try:
        raw = json.loads(providers_p.read_text(encoding="utf-8"))
        validate_providers(raw)
    except Exception as e:
        print(f"  [error] 已有配置文件 {providers_p} 无效: {e}")
        print("          请修复或自行备份/删除后重新运行安装包。")
        sys.exit(1)
    print(f"  保留已有配置: {providers_p}")
    strip_provider_env()
    sys.exit(0)

# ---- 情况 2：--providers FILE 导入 ----
if import_p:
    src = Path(import_p).expanduser()
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
        validate_providers(raw)
    except Exception as e:
        print(f"  [error] 导入的配置文件无效 {src}: {e}")
        sys.exit(1)
    write_private(providers_p, json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
    print(f"  已导入配置 {src} -> {providers_p}")
    strip_provider_env()
    sys.exit(0)

# ---- 情况 3：提供了 --key / 环境变量 ----
if key:
    pid = sanitize_pid(provider_arg) if provider_arg else ""
    base_url = base_url_arg
    tpl = None
    if not base_url:
        if pid and pid in templates:
            tpl = templates[pid]
            base_url = tpl["base_url"]
        elif not pid:
            base_url = "https://api.deepseek.com/anthropic"
        else:
            base_url = templates.get(pid, {}).get("base_url") or "https://api.deepseek.com/anthropic"
    if not pid:
        pid = detect_pid(base_url)
    if pid in templates:
        tpl = templates[pid]
    auth_type = auth_arg or (tpl.get("auth_type") if tpl else ("x-api-key" if "api.anthropic.com" in base_url else "bearer"))
    display_name = (tpl.get("name") if tpl else None) or pid
    protocol = norm_protocol(
        protocol_arg or (tpl.get("protocol") if tpl else None),
        "anthropic",
    )

    if model_arg:
        model_specs = [s.strip() for s in re.split(r"[,\n]", model_arg) if s.strip()]
    elif tpl:
        models = models_from_template(tpl)
        if not models:
            print("  [error] 该模板没有预置模型，请用 --model 指定（例如 --model your-model-id）")
            sys.exit(1)
        keys = list(models.keys())
        first = keys[0]
        second = keys[1] if len(keys) > 1 else first
        prov = {
            "name": display_name,
            "protocol": protocol,
            "base_url": base_url,
            "api_key": key,
            "auth_type": auth_type,
            "models": models,
        }
        copy_template_extras(prov, tpl)
        raw = {
            "default": f"{pid}:{first}",
            "router_port": 17890,
            "providers": {pid: prov},
            "slots": {
                "opus": f"{pid}:{first}",
                "fable": f"{pid}:{second}",
                "sonnet": f"{pid}:{first}",
                "haiku": f"{pid}:{first}",
            },
            "subagent": f"{pid}:{first}",
        }
        write_private(providers_p, json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
        print(f"  已生成配置: {providers_p}  (端点 {pid}, 协议 {protocol}, 模型 {len(models)} 个, 密钥已写入)")
        strip_provider_env()
        sys.exit(0)
    else:
        print("  [error] 自定义端点没有内置模板，请用 --model 指定模型（例如 --model my-model）")
        sys.exit(1)

    raw = build_fresh_config(pid, base_url, key, auth_type, model_specs, display_name, protocol, tpl)
    write_private(providers_p, json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
    print(f"  已生成配置: {providers_p}  (端点 {pid}, 协议 {protocol}, 模型 {len(model_specs)} 个, 密钥已写入)")
    strip_provider_env()
    sys.exit(0)

# ---- 情况 4：尝试从旧 settings.json 的 ANTHROPIC_* 环境变量迁移 ----
old_env = None
old_auth = None
if settings_p.exists():
    try:
        settings_data = json.loads(settings_p.read_text(encoding="utf-8"))
        env = settings_data.get("env") if isinstance(settings_data, dict) else None
        if isinstance(env, dict):
            bu = env.get("ANTHROPIC_BASE_URL")
            tok = env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")
            if bu and tok and str(bu).startswith(("http://", "https://")):
                old_env = env
                old_auth = "bearer" if env.get("ANTHROPIC_AUTH_TOKEN") else "x-api-key"
    except Exception:
        pass

if old_env is not None:
    base_url = str(old_env["ANTHROPIC_BASE_URL"]).strip()
    token = str(old_env.get("ANTHROPIC_AUTH_TOKEN") or old_env.get("ANTHROPIC_API_KEY")).strip()
    pid = detect_pid(base_url)
    tpl = templates.get(pid)
    display_name = (tpl.get("name") if tpl else None) or pid
    models = {}

    def ensure_model(spec):
        if not spec:
            return None
        base, ctx = split_context_suffix(spec)
        base = base.strip()
        if not base:
            return None
        key_m = base
        if key_m not in models:
            entry = {
                "model": base,
                "label": base + (f" ({ctx.upper()})" if ctx else ""),
                "description": f"从原 Claude Code 配置导入 ({urlsplit(base_url).hostname or pid})",
            }
            if ctx:
                entry["context"] = ctx
            models[key_m] = entry
        elif ctx and "context" not in models[key_m]:
            models[key_m]["context"] = ctx
            if f"({ctx.upper()})" not in models[key_m]["label"]:
                models[key_m]["label"] += f" ({ctx.upper()})"
        return key_m

    main_spec = (
        old_env.get("ANTHROPIC_MODEL")
        or old_env.get("ANTHROPIC_DEFAULT_SONNET_MODEL")
        or old_env.get("ANTHROPIC_DEFAULT_OPUS_MODEL")
        or old_env.get("ANTHROPIC_DEFAULT_HAIKU_MODEL")
    )
    if not main_spec:
        print("  [error] 旧 settings.json 中没有 ANTHROPIC_MODEL，无法确定默认模型")
        sys.exit(1)
    main_key = ensure_model(main_spec)

    def slot_key(env_name, fallback_spec):
        v = old_env.get(env_name) or fallback_spec
        return ensure_model(v) or main_key

    opus_k = slot_key("ANTHROPIC_DEFAULT_OPUS_MODEL", main_spec)
    fable_k = slot_key("ANTHROPIC_DEFAULT_FABLE_MODEL", main_spec)
    sonnet_k = slot_key("ANTHROPIC_DEFAULT_SONNET_MODEL", main_spec)
    haiku_k = slot_key("ANTHROPIC_DEFAULT_HAIKU_MODEL", main_spec)
    sub_k = slot_key(
        "CLAUDE_CODE_SUBAGENT_MODEL",
        old_env.get("ANTHROPIC_DEFAULT_HAIKU_MODEL") or main_spec,
    )
    if not models:
        models[main_key] = {"model": main_key, "label": main_key, "description": "导入的模型"}

    raw = {
        "default": f"{pid}:{main_key}",
        "router_port": 17890,
        "providers": {
            pid: {
                "name": display_name,
                "protocol": "anthropic",
                "base_url": base_url,
                "api_key": token,
                "auth_type": old_auth,
                "models": models,
            }
        },
        "slots": {
            "opus": f"{pid}:{opus_k}",
            "fable": f"{pid}:{fable_k}",
            "sonnet": f"{pid}:{sonnet_k}",
            "haiku": f"{pid}:{haiku_k}",
        },
        "subagent": f"{pid}:{sub_k}",
    }
    write_private(providers_p, json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
    print(f"  已从旧 settings.json 迁移端点配置 -> {providers_p}")
    print(f"  端点: {pid} — {base_url}，模型: {', '.join(models.keys())}")
    strip_provider_env()
    sys.exit(0)

# ---- 情况 5：没有任何配置，写入不含密钥的示例配置 ----
try:
    example_raw = json.loads(example_p.read_text(encoding="utf-8"))
    validate_providers(example_raw)
except Exception as e:
    print(f"  [error] 示例配置无效: {e}")
    sys.exit(1)
write_private(providers_p, json.dumps(example_raw, ensure_ascii=False, indent=2) + "\n")
print(f"  已写入示例配置: {providers_p}（不含 API Key）")
strip_provider_env()
PY

# 6. 验证安装
echo ""
echo "=== 验证安装 ==="
"$WRAPPER" --version || warn "claude --version 执行失败，请检查 $BACKUP_BIN"
"$CLAUDE_MULTI_DIR/cc.py" list || die "配置加载失败，请检查 $PROVIDERS"

if "$CLAUDE_MULTI_DIR/cc.py" router restart >/dev/null 2>&1; then
  info "本地路由已启动: 127.0.0.1:$("$CLAUDE_MULTI_DIR/cc.py" router status 2>/dev/null | sed -n 's/.*端口=\([0-9]*\).*/\1/p' | head -1)"
else
  warn "本地路由启动失败，可用 cm router status / 查看 ~/.claude/logs/cc-router.log 排查"
fi

# 7. 检查 PATH；如需要，把 ~/.local/bin 写入 shell 启动文件
add_path_block() {
  local marker="# >>> claude-multi PATH >>>"
  local files=()
  local f
  for f in "$HOME_DIR/.bashrc" "$HOME_DIR/.zshrc" "$HOME_DIR/.profile"; do
    if [ -f "$f" ]; then
      files+=("$f")
    fi
  done
  if [ "${#files[@]}" -eq 0 ]; then
    touch "$HOME_DIR/.profile"
    chmod 644 "$HOME_DIR/.profile"
    files=("$HOME_DIR/.profile")
  fi
  for f in "${files[@]}"; do
    if ! grep -qF "$marker" "$f" 2>/dev/null; then
      {
        printf '\n%s\n' "$marker"
        printf '%s\n' 'case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac'
        printf '%s\n' '# <<< claude-multi PATH <<<'
      } >> "$f"
      info "已向 $f 添加 ~/.local/bin 到 PATH"
    fi
  done
}

NEED_PATH_FIX=0
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) NEED_PATH_FIX=1 ;;
esac
FIRST_CLAUDE="$(type -P claude 2>/dev/null || true)"
if [ -n "$FIRST_CLAUDE" ] && [ "$FIRST_CLAUDE" != "$WRAPPER" ]; then
  NEED_PATH_FIX=1
fi
if [ "$NEED_PATH_FIX" = "1" ]; then
  add_path_block
  warn "请重新打开终端（或执行: export PATH=\"\$HOME/.local/bin:\$PATH\"）以确保直接运行 claude 时使用新包装脚本"
fi

# 8. 汇总
HAS_KEY="$("$PYTHON_BIN" - "$PROVIDERS" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    print("1" if any((p.get("api_key") or "") for p in d.get("providers", {}).values()) else "0")
except Exception:
    print("0")
PY
)"

echo ""
echo "=== 安装完成 ==="
echo "  Claude Code 包装: $WRAPPER"
echo "  命令行工具:       $BIN_DIR/claude-multi  (短命令: cm)"
echo "  配置文件:         $PROVIDERS"
echo "  路由日志:         $CONFIG_DIR/logs/cc-router.log"
echo ""
if [ "$HAS_KEY" != "1" ]; then
  warn "当前配置还没有 API Key。补齐方式（任选其一）:"
  echo "    1) 重新运行: ./install.sh --key sk-xxxx"
  echo "    2) 或在终端执行: cm add deepseek --key sk-xxxx"
fi
cat <<'EOF'
常用命令:
  claude                          启动 Claude Code（默认走多端点路由）
  会话内输入 /model                在预设模型/端点之间切换
  cm list                         查看端点、模型与 /model 槽位
  cm add <name> --key KEY         添加端点（cm templates 查看内置模板）
  cm slot <槽位> <route>          设置 /model 快捷槽位
  cm test [route]                 测试端点连通性
  cm pick                         交互式选择模型后启动
  claude --model <route>          启动时指定路由
  cm router status|stop|restart   管理本地路由进程
  卸载:                            bash ~/.local/share/claude-multi/uninstall.sh
EOF
