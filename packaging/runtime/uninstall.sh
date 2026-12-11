#!/bin/sh
# 卸载 mediar 运行时（运行时安装包装的）。默认留下登录、设置和记录，只删程序（runtime、extensions、bin）：
#   sh mediar-uninstall.sh [--purge]
# --purge 把整个 MEDIAR_HOME 删掉（登录、租约、设置、记录都没了）。工作区（默认 ~/Mediar）里的作品不动。
set -eu
home=$(cd "$(dirname "$0")/.." && pwd)
purge=0
[ "${1:-}" = "--purge" ] && purge=1
[ -f "$home/install.json" ] || { echo "$home 不像运行时安装包装的（没有 install.json），不动它" >&2; exit 2; }
for rc in "$HOME/.zprofile" "$HOME/.profile"; do
  if [ -f "$rc" ] && grep -q '# >>> mediar >>>' "$rc"; then
    sed '/# >>> mediar >>>/,/# <<< mediar <<</d' "$rc" > "$rc.mediar-tmp" && cat "$rc.mediar-tmp" > "$rc" && rm -f "$rc.mediar-tmp"
    echo "已从 $rc 去掉 mediar 的 PATH"
  fi
done
if [ "$purge" = 1 ]; then
  rm -rf "$home"
  echo "已删除 $home"
else
  rm -rf "$home/runtime" "$home/extensions" "$home/install.json"
  rm -rf "$home/bin"
  echo "已删除 mediar 程序（${home}/runtime、${home}/extensions、${home}/bin）；登录和设置还在 ${home}，彻底删加 --purge"
fi
