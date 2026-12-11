#!/bin/sh
# mediar 运行时离线安装（macOS / Linux，开发文档 R-8 形态 2）。在解开的安装包目录里运行：
#   sh install.sh [--home <目录>] [--no-path]
# 装到 MEDIAR_HOME（默认 ~/.mediar）：自带的 Python、mediar 自己的代码，和包里带的其他组件；
# 写 <MEDIAR_HOME>/bin/mediar；不加 --no-path 时在 ~/.zprofile（macOS）或 ~/.profile 里加一段把它放进 PATH。
# 不要管理员权限，不写系统目录。卸载：<MEDIAR_HOME>/bin/mediar-uninstall.sh
set -eu
here=$(cd "$(dirname "$0")" && pwd)
home="${MEDIAR_HOME:-$HOME/.mediar}"
addpath=1
while [ $# -gt 0 ]; do
  case "$1" in
    --home) [ $# -ge 2 ] || { echo "--home 后面要跟目录" >&2; exit 2; }; home=$2; shift 2 ;;
    --no-path) addpath=0; shift ;;
    *) echo "不认识的参数：$1（用法：sh install.sh [--home 目录] [--no-path]）" >&2; exit 2 ;;
  esac
done
mkdir -p "$home"
home=$(cd "$home" && pwd)
boot_archive=$(sed -n 's/^boot_archive=//p' "$here/bundle.env")
boot_python=$(sed -n 's/^boot_python=//p' "$here/bundle.env")
[ -n "$boot_archive" ] && [ -f "$here/components/$boot_archive" ] || { echo "安装包不完整：缺 components/$boot_archive" >&2; exit 2; }
tmp=$(mktemp -d "${TMPDIR:-/tmp}/mediar-install.XXXXXX")
trap 'rm -rf "$tmp"' EXIT INT TERM
echo "正在准备安装…"
tar -xzf "$here/components/$boot_archive" -C "$tmp"
"$tmp/$boot_python" -X utf8 -I "$here/bootstrap.py" --bundle "$here" --home "$home"
if [ "$addpath" = 1 ]; then
  case "$(uname -s)" in Darwin) rc="$HOME/.zprofile" ;; *) rc="$HOME/.profile" ;; esac
  if ! grep -q '# >>> mediar >>>' "$rc" 2>/dev/null; then
    printf '\n# >>> mediar >>>\nexport PATH="%s/bin:$PATH"\n# <<< mediar <<<\n' "$home" >> "$rc"
    echo "已把 ${home}/bin 加进 PATH（写在 ${rc}；新开的终端生效）"
  fi
fi
"$home/bin/mediar" doctor >/dev/null 2>&1 && echo "体检通过：运行 mediar doctor 看详情" || echo "装好了，但体检有提醒：运行 $home/bin/mediar doctor 看详情"
