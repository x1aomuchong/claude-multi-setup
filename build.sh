#!/usr/bin/env bash
# 构建发布产物到 dist/：
#   dist/claude-multi-setup.tar.gz   目录包
#   dist/claude-multi-install.sh     单文件安装脚本（内嵌全部文件）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
DIST="$ROOT/dist"

if ! command -v python3 >/dev/null 2>&1; then
  echo "错误: 需要 python3" >&2
  exit 1
fi

rm -rf "$DIST"
mkdir -p "$DIST"

# 1. 目录压缩包
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/claude-multi-build.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/claude-multi-setup"
for f in install.sh uninstall.sh cc.py providers.example.json README.md; do
  cp "$ROOT/$f" "$STAGE/claude-multi-setup/$f"
done
chmod 755 "$STAGE/claude-multi-setup/install.sh" \
          "$STAGE/claude-multi-setup/uninstall.sh" \
          "$STAGE/claude-multi-setup/cc.py"
chmod 644 "$STAGE/claude-multi-setup/README.md" \
          "$STAGE/claude-multi-setup/providers.example.json"
tar -czf "$DIST/claude-multi-setup.tar.gz" -C "$STAGE" claude-multi-setup

# 2. 单文件安装脚本
python3 - "$ROOT" "$DIST/claude-multi-install.sh" <<'PY'
import base64
import pathlib
import sys
import textwrap

root = pathlib.Path(sys.argv[1])
out = pathlib.Path(sys.argv[2])
files = ["install.sh", "uninstall.sh", "cc.py", "providers.example.json"]

entries = []
for name in files:
    b64 = base64.b64encode((root / name).read_bytes()).decode("ascii")
    wrapped = "\n".join(textwrap.wrap(b64, 100))
    entries.append(f"    {name!r}: \"\"\"\n{wrapped}\n\"\"\",")
files_literal = "{\n" + "\n".join(entries) + "\n}"

template = '''#!/usr/bin/env bash
# claude-multi 单文件安装脚本（内嵌 cc.py / install.sh / uninstall.sh / providers.example.json，不含 API Key）
set -euo pipefail
if ! command -v python3 >/dev/null 2>&1; then
  echo "错误: 需要 python3（>= 3.8）才能运行本安装脚本" >&2
  exit 1
fi
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/claude-multi-install.XXXXXX")"
cleanup() { rm -rf "$TMP_DIR"; }
trap cleanup EXIT

python3 - "$TMP_DIR" <<'__CLAUDE_MULTI_PAYLOAD__'
import base64
import pathlib
import sys

target = pathlib.Path(sys.argv[1])
files = __FILES_LITERAL__

for name, b64 in files.items():
    (target / name).write_bytes(base64.b64decode(b64))
__CLAUDE_MULTI_PAYLOAD__

chmod +x "$TMP_DIR/install.sh" "$TMP_DIR/uninstall.sh" "$TMP_DIR/cc.py"
bash "$TMP_DIR/install.sh" "$@"
'''
out.write_text(template.replace("__FILES_LITERAL__", files_literal), encoding="utf-8")
out.chmod(0o755)
PY

echo "构建完成:"
ls -la "$DIST"
