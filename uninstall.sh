#!/usr/bin/env bash
# claude-multi uninstaller
# 停止本地路由，恢复原始 claude，移除程序与命令链接。
# 注意：会保留 ~/.claude/providers.json、~/.claude/settings.json 的备份、日志，
#      以及 shell 启动文件里的 PATH 配置块（无害）。
set -euo pipefail

HOME_DIR="${HOME:?HOME 未设置}"
CODE_DIR="$HOME_DIR/.local/share/claude-multi"
BIN_DIR="$HOME_DIR/.local/bin"
WRAPPER="$BIN_DIR/claude"
BACKUP_BIN="$BIN_DIR/claude-real"

echo "=== claude-multi 卸载程序 ==="

# 1. 停止本地路由
if [ -f "$CODE_DIR/cc.py" ]; then
  "$CODE_DIR/cc.py" router stop >/dev/null 2>&1 || true
  echo "  [ok] 已尝试停止本地路由"
fi

# 2. 移除命令行入口（只移除指向本程序的链接）
for name in claude-multi cm; do
  p="$BIN_DIR/$name"
  if [ -L "$p" ]; then
    tgt="$(readlink "$p" 2>/dev/null || true)"
    case "$tgt" in
      *claude-multi/cc.py*)
        rm -f "$p"
        echo "  [ok] 已移除命令链接: $p"
        ;;
    esac
  fi
done

# 3. 恢复原来的 claude
if [ -f "$WRAPPER" ] && grep -q "claude-multi wrapper" "$WRAPPER" 2>/dev/null; then
  rm -f "$WRAPPER"
  if [ -e "$BACKUP_BIN" ] || [ -L "$BACKUP_BIN" ]; then
    mv "$BACKUP_BIN" "$WRAPPER"
    echo "  [ok] 已恢复原始 claude: $WRAPPER"
  else
    echo "  [warn] 未找到 $BACKUP_BIN，无法自动恢复原 claude，请手动处理" >&2
  fi
else
  echo "  [skip] $WRAPPER 不是 claude-multi 包装脚本，未改动"
fi

# 4. 移除程序目录
if [ -d "$CODE_DIR" ]; then
  rm -rf "$CODE_DIR"
  echo "  [ok] 已移除程序目录: $CODE_DIR"
fi

echo ""
echo "卸载完成。已保留:"
echo "  ~/.claude/providers.json        （如不再需要请手动删除，内含 API Key）"
echo "  ~/.claude/backups/              （原 settings.json 备份）"
echo "  ~/.claude/logs/cc-router.log    （路由日志）"
echo "  ~/.claude/cc-router.token       （本地路由 token，可手动删除）"
