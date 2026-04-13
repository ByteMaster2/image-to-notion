#!/bin/bash
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1
rm -f config.json
echo "已清理本地 config.json"
read -p "按回车键关闭..." _
